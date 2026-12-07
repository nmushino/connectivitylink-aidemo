"""Difficulty-aware LLM router (OpenAI-compatible).

Sits behind the Connectivity Link (Kuadrant) Gateway. The Gateway handles
auth + token rate limiting; this service decides *which* model answers:

    easy prompt  -> open model (e.g. Qwen on vLLM)   cheap
    hard prompt  -> frontier model                    capable

Run without any API key and it falls back to MOCK backends, so the whole flow
can be demoed on a laptop.
"""
from __future__ import annotations

import json
import os
import time
from collections import deque
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from anthropic_wif import (DEFAULT_BASE, WifTokenProvider, from_messages_response,
                           to_messages_request)
from classifier import classify

# ---- configuration ---------------------------------------------------------
THRESHOLD = int(os.getenv("DIFFICULTY_THRESHOLD", "40"))
TIMEOUT = float(os.getenv("BACKEND_TIMEOUT", "120"))

BACKENDS = {
    "frontier": {
        "base_url": os.getenv("FRONTIER_BASE_URL", ""),
        "api_key": os.getenv("FRONTIER_API_KEY", ""),
        "model": os.getenv("FRONTIER_MODEL", "frontier-model"),
        # USD per 1M tokens. Defaults = Claude Sonnet 5.5 list price (official pricing page, checked 2026-12-07)
        "price_in": float(os.getenv("FRONTIER_PRICE_IN", "2.0")),
        "price_out": float(os.getenv("FRONTIER_PRICE_OUT", "10.0")),
    },
    "open": {
        "base_url": os.getenv("OPEN_BASE_URL", ""),
        "api_key": os.getenv("OPEN_API_KEY", ""),
        "model": os.getenv("OPEN_MODEL", "qwen3"),
        # Self-hosted: amortised GPU cost per 1M tokens (example values)
        "price_in": float(os.getenv("OPEN_PRICE_IN", "0.2")),
        "price_out": float(os.getenv("OPEN_PRICE_OUT", "0.6")),
    },
}
# Frontier models the caller can pick (header `x-frontier-model`). USD per 1M tokens, from the official
# pricing page (checked 2026-12-07). Haiku 5.5 is the "prompts up to 100k tokens" tier; the demo never exceeds it.
_sonnet_id = os.getenv("FRONTIER_MODEL", "")
FRONTIER_MODELS = {
    "haiku": {"id": os.getenv("FRONTIER_MODEL_HAIKU", "claude-haiku-5-5"), "label": "Haiku 5.5",
              "price_in": float(os.getenv("HAIKU_PRICE_IN", "0.10")), "price_out": float(os.getenv("HAIKU_PRICE_OUT", "0.50"))},
    "sonnet": {"id": _sonnet_id if _sonnet_id not in ("", "frontier-model") else "claude-sonnet-5-5", "label": "Sonnet 5.5",
               "price_in": float(os.getenv("FRONTIER_PRICE_IN", "2.0")), "price_out": float(os.getenv("FRONTIER_PRICE_OUT", "10.0"))},
    "opus": {"id": os.getenv("FRONTIER_MODEL_OPUS", "claude-opus-5-5"), "label": "Opus 5.5",
             "price_in": float(os.getenv("OPUS_PRICE_IN", "4.0")), "price_out": float(os.getenv("OPUS_PRICE_OUT", "20.0"))},
}
DEFAULT_FRONTIER = os.getenv("FRONTIER_DEFAULT", "sonnet")
if DEFAULT_FRONTIER not in FRONTIER_MODELS:
    DEFAULT_FRONTIER = "sonnet"
BACKENDS["frontier"]["model"] = FRONTIER_MODELS[DEFAULT_FRONTIER]["id"]
# Extra fields merged into every request to the OPEN backend. Qwen3 "thinks" by default, which on CPU burns
# hundreds of tokens (and seconds) before answering; Ollama's OpenAI endpoint turns that off with
# reasoning_effort="none". Set OPEN_EXTRA_BODY='{}' for backends that reject unknown fields, or
# '{"reasoning_effort":"medium"}' to bring thinking back.
try:
    OPEN_EXTRA_BODY = json.loads(os.getenv("OPEN_EXTRA_BODY", '{"reasoning_effort": "none"}') or "{}")
except json.JSONDecodeError:
    OPEN_EXTRA_BODY = {}
# Speed: on CPU the open model's latency is ~proportional to the answer length (~45 tok/s). Without a hint a
# Qwen3-1.7B answer to "Kubernetesとは？" is ~1000 tokens (23 s); with this hint ~160 tokens (3.6 s).
# Only added when the caller sent no system message. Set OPEN_SYSTEM_PROMPT="" to disable.
OPEN_SYSTEM_PROMPT = os.getenv("OPEN_SYSTEM_PROMPT",
                               "日本語で簡潔に答えてください。目安は300字以内、箇条書きは多くても5つまで。")
OPEN_MAX_TOKENS = int(os.getenv("OPEN_MAX_TOKENS", "700"))   # safety cap if the caller sets none; 0 = off
# Claude spend cap (shared by everyone, rolling window). When it is used up, hard questions are answered by
# the open model instead of failing with 429: the router owns this fallback, because the Gateway rejects a
# request (429) before the router ever sees it. In-memory: resets on restart, per replica. 0 = unlimited.
FRONTIER_BUDGET = int(os.getenv("FRONTIER_BUDGET_TOKENS", "20000"))
BUDGET_WINDOW = int(os.getenv("FRONTIER_BUDGET_WINDOW", "3600"))
_spend: deque = deque()   # (monotonic time, tokens) of successful frontier calls


def _budget_used() -> int:
    cutoff = time.monotonic() - BUDGET_WINDOW
    while _spend and _spend[0][0] < cutoff:
        _spend.popleft()
    return sum(t for _, t in _spend)


def _budget_exhausted() -> bool:
    return bool(FRONTIER_BUDGET) and _budget_used() >= FRONTIER_BUDGET


FORCE_MOCK = os.getenv("MOCK", "") == "1"
ANTHROPIC_VERSION = os.getenv("ANTHROPIC_VERSION", "2023-06-01")

# Claude via Workload Identity Federation (no static key). Falls back to FRONTIER_API_KEY.
WIF = WifTokenProvider(BACKENDS["frontier"]["base_url"] or DEFAULT_BASE)
if WIF.configured and not BACKENDS["frontier"]["base_url"]:
    BACKENDS["frontier"]["base_url"] = DEFAULT_BASE


def _anthropic_style(tier: str) -> bool:
    return tier == "frontier" and (
        WIF.configured or "anthropic.com" in BACKENDS["frontier"]["base_url"]
        or os.getenv("FRONTIER_API_STYLE") == "anthropic")

app = FastAPI(title="difficulty-router")

STATS = {
    "requests": 0,
    "by_tier": {"frontier": 0, "open": 0},
    "tokens": {"frontier": 0, "open": 0},
    "cost_usd": 0.0,
    "baseline_cost_usd": 0.0,  # what it would have cost if everything went to frontier
    "fallbacks": 0,
    "by_model": {},
}


def _is_mock(tier: str) -> bool:
    return FORCE_MOCK or not BACKENDS[tier]["base_url"]


def _cost(tier: str, usage: dict, fm: str = DEFAULT_FRONTIER) -> float:
    b = FRONTIER_MODELS[fm] if tier == "frontier" else BACKENDS[tier]
    return (usage.get("prompt_tokens", 0) * b["price_in"]
            + usage.get("completion_tokens", 0) * b["price_out"]) / 1_000_000


def _mock_completion(tier: str, messages: list[dict], model_id: str) -> dict:
    last = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
    text = last if isinstance(last, str) else str(last)
    label = "フロンティアモデル" if tier == "frontier" else "オープンモデル(Qwen)"
    reply = f"[mock/{label}] 「{text[:60]}」への回答です。"
    p = max(1, sum(len(str(m.get('content', ''))) for m in messages) // 3)
    c = max(1, len(reply) // 2) + (180 if tier == "frontier" else 40)
    return {
        "id": f"mock-{tier}-{int(time.time()*1000)}",
        "object": "chat.completion",
        "model": model_id,
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": reply}}],
        "usage": {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c},
    }


async def _call_anthropic(body: dict, model_id: str) -> dict:
    b = BACKENDS["frontier"]
    base = b["base_url"].rstrip("/").removesuffix("/v1")
    req = to_messages_request(body, model_id)
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        for attempt in (0, 1):
            headers = {"content-type": "application/json", "anthropic-version": ANTHROPIC_VERSION}
            if WIF.configured:
                headers["authorization"] = f"Bearer {await WIF.token(force=attempt == 1)}"
            else:
                headers["x-api-key"] = b["api_key"]
            r = await client.post(f"{base}/v1/messages", json=req, headers=headers)
            if r.status_code == 401 and WIF.configured and attempt == 0:
                continue  # token may have been revoked/rotated: exchange again once
            r.raise_for_status()
            return from_messages_response(r.json())
    raise RuntimeError("unreachable")


def _model_id(tier: str, fm: str) -> str:
    return FRONTIER_MODELS[fm]["id"] if tier == "frontier" else BACKENDS[tier]["model"]


async def _call(tier: str, body: dict, fm: str = DEFAULT_FRONTIER) -> dict:
    model_id = _model_id(tier, fm)
    if _is_mock(tier):
        return _mock_completion(tier, body.get("messages", []), model_id)
    if _anthropic_style(tier):
        return await _call_anthropic(body, model_id)
    b = BACKENDS[tier]
    payload = {**body, **(OPEN_EXTRA_BODY if tier == "open" else {}), "model": model_id, "stream": False}
    if tier == "open":
        msgs = list(payload.get("messages", []))
        if OPEN_SYSTEM_PROMPT and not any(m.get("role") == "system" for m in msgs):
            msgs.insert(0, {"role": "system", "content": OPEN_SYSTEM_PROMPT})
        payload["messages"] = msgs
        if OPEN_MAX_TOKENS and not (body.get("max_tokens") or body.get("max_completion_tokens")):
            payload["max_tokens"] = OPEN_MAX_TOKENS
    headers = {"content-type": "application/json"}
    if b["api_key"]:
        headers["authorization"] = f"Bearer {b['api_key']}"
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        r = await client.post(f"{b['base_url'].rstrip('/')}/chat/completions",
                              json=payload, headers=headers)
        r.raise_for_status()
        return r.json()


# ---- API -------------------------------------------------------------------
@app.get("/healthz")
async def healthz():
    return {"ok": True, "mock": {t: _is_mock(t) for t in BACKENDS},
            "frontier_auth": "wif" if WIF.configured else ("api-key" if BACKENDS["frontier"]["api_key"] else "none")}


@app.get("/stats")
async def stats():
    saved = STATS["baseline_cost_usd"] - STATS["cost_usd"]
    used = _budget_used()
    resets = int(_spend[0][0] + BUDGET_WINDOW - time.monotonic()) if _spend else 0
    return {**STATS, "saved_usd": saved, "threshold": THRESHOLD, "default_frontier": DEFAULT_FRONTIER,
            "frontier_budget": {"limit": FRONTIER_BUDGET, "used": used, "window_seconds": BUDGET_WINDOW,
                                "exhausted": _budget_exhausted(), "resets_in_seconds": max(resets, 0)},
            "frontier_models": {k: {"id": v["id"], "label": v["label"], "price_in": v["price_in"],
                                    "price_out": v["price_out"]} for k, v in FRONTIER_MODELS.items()},
            "mock": {t: _is_mock(t) for t in BACKENDS}}


@app.post("/v1/chat/completions")        # API clients: API key (AuthPolicy)
@app.post("/ui-api/chat/completions")     # chat UI: anonymous + shared token budget (see k8s/policies.yaml)
async def chat(request: Request):
    body = await request.json()
    messages = body.get("messages", [])
    last_user = next((m.get("content", "") for m in reversed(messages)
                      if m.get("role") == "user"), "")
    text = last_user if isinstance(last_user, str) else str(last_user)

    verdict = classify(text, THRESHOLD)
    tier, reasons = verdict.tier, list(verdict.reasons)

    forced = request.headers.get("x-force-model", "").lower()
    if forced in BACKENDS:
        tier = forced
        reasons.insert(0, f"手動指定: {forced}")

    budget_fallback = False
    if tier == "frontier" and _budget_exhausted():
        tier, budget_fallback = "open", True
        reasons.append(f"Claudeの予算({FRONTIER_BUDGET}トークン/{BUDGET_WINDOW // 60}分)を使い切り → open にフォールバック")

    fm = request.headers.get("x-frontier-model", "").lower() or DEFAULT_FRONTIER
    if fm not in FRONTIER_MODELS:
        fm = DEFAULT_FRONTIER

    started = time.perf_counter()
    fallback = False
    try:
        result = await _call(tier, body, fm)
    except (httpx.HTTPError, OSError, KeyError) as e:
        other = "open" if tier == "frontier" else "frontier"
        if other == "frontier" and _budget_exhausted():
            return JSONResponse({"error": f"open backend failed and the Claude budget is used up: {e}"}, status_code=503)
        reasons.append(f"{tier} が失敗({type(e).__name__}) → {other} にフォールバック")
        tier, fallback = other, True
        try:
            result = await _call(tier, body, fm)
        except (httpx.HTTPError, OSError, KeyError) as e2:
            return JSONResponse({"error": f"all backends failed: {e2}"}, status_code=502)
    latency_ms = int((time.perf_counter() - started) * 1000)

    usage = result.get("usage") or {}
    if tier == "frontier":
        _spend.append((time.monotonic(), int(usage.get("total_tokens", 0))))
    cost = _cost(tier, usage, fm)
    baseline = _cost("frontier", usage, fm)   # as if everything went to the chosen frontier model
    model_id = _model_id(tier, fm)

    STATS["requests"] += 1
    STATS["by_tier"][tier] += 1
    STATS["tokens"][tier] += usage.get("total_tokens", 0)
    STATS["cost_usd"] += cost
    STATS["baseline_cost_usd"] += baseline
    STATS["fallbacks"] += int(fallback)
    STATS["by_model"][model_id] = STATS["by_model"].get(model_id, 0) + 1

    result["x_router"] = {
        "tier": tier, "model": model_id, "frontier_choice": fm,
        "mock": _is_mock(tier), "score": verdict.score, "threshold": THRESHOLD,
        "reasons": reasons, "cost_usd": cost, "baseline_cost_usd": baseline,
        "latency_ms": latency_ms, "fallback": fallback, "budget_fallback": budget_fallback,
    }
    # Headers let the Gateway (and its metrics/access logs) see the decision.
    headers = {
        "x-routed-tier": tier,
        "x-routed-model": model_id,
        "x-difficulty-score": str(verdict.score),
    }
    return JSONResponse(result, headers=headers)


# Chat UI (static) - mounted last so API routes win.
_UI = Path(os.getenv("UI_DIR", Path(__file__).resolve().parent.parent / "ui"))
if _UI.is_dir():
    app.mount("/", StaticFiles(directory=_UI, html=True), name="ui")
