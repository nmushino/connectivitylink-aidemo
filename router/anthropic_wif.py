"""Claude API access via Workload Identity Federation (WIF) + Messages API adapter.

Flow (see https://platform.claude.com/docs/en/manage-claude/wif-providers/kubernetes):
  1. The pod gets a projected ServiceAccount token (aud = https://api.anthropic.com).
  2. We POST it to /v1/oauth/token (jwt-bearer grant) and get a short-lived access token.
  3. The access token is sent as `Authorization: Bearer ...` to /v1/messages.

No static API key is stored in the cluster. An empty env var counts as unset.
"""
from __future__ import annotations

import asyncio
import os
import time

import httpx

JWT_BEARER = "urn:ietf:params:oauth:grant-type:jwt-bearer"
DEFAULT_BASE = "https://api.anthropic.com"
REFRESH_MARGIN = 60  # seconds before expiry to refresh


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


class WifTokenProvider:
    def __init__(self, base_url: str = DEFAULT_BASE, client: httpx.AsyncClient | None = None):
        self.base_url = base_url.rstrip("/").removesuffix("/v1")
        self.rule_id = _env("ANTHROPIC_FEDERATION_RULE_ID")
        self.org_id = _env("ANTHROPIC_ORGANIZATION_ID")
        self.sa_id = _env("ANTHROPIC_SERVICE_ACCOUNT_ID")
        self.workspace_id = _env("ANTHROPIC_WORKSPACE_ID")
        self.token_file = _env("ANTHROPIC_IDENTITY_TOKEN_FILE")
        self.token_literal = _env("ANTHROPIC_IDENTITY_TOKEN")
        self._client = client
        self._lock = asyncio.Lock()
        self._access: str | None = None
        self._expires_at = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.rule_id and self.org_id and (self.token_file or self.token_literal))

    def _identity_token(self) -> str:
        # Re-read on every exchange: projected tokens rotate on disk.
        if self.token_file:
            with open(self.token_file, encoding="utf-8") as f:
                return f.read().strip()
        return self.token_literal

    async def _exchange(self) -> None:
        body = {
            "grant_type": JWT_BEARER,
            "assertion": self._identity_token(),
            "federation_rule_id": self.rule_id,
            "organization_id": self.org_id,
        }
        if self.sa_id:
            body["service_account_id"] = self.sa_id
        if self.workspace_id:
            body["workspace_id"] = self.workspace_id
        client = self._client or httpx.AsyncClient(timeout=30)
        try:
            r = await client.post(f"{self.base_url}/v1/oauth/token", json=body)
        finally:
            if self._client is None:
                await client.aclose()
        if r.status_code != 200:
            # Deny reasons are only visible in the Console's authentication history.
            raise httpx.HTTPStatusError(
                f"WIF token exchange failed: HTTP {r.status_code}", request=r.request, response=r)
        j = r.json()
        self._access = j["access_token"]
        self._expires_at = time.monotonic() + int(j.get("expires_in", 600))

    async def token(self, force: bool = False) -> str:
        async with self._lock:
            if force or not self._access or time.monotonic() >= self._expires_at - REFRESH_MARGIN:
                await self._exchange()
            return self._access  # type: ignore[return-value]


# ---- OpenAI chat.completions <-> Anthropic Messages ------------------------
def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return str(content)


def to_messages_request(body: dict, model: str) -> dict:
    system = "\n\n".join(_text(m.get("content", "")) for m in body.get("messages", [])
                         if m.get("role") == "system")
    msgs = [{"role": m["role"], "content": _text(m.get("content", ""))}
            for m in body.get("messages", []) if m.get("role") in ("user", "assistant")]
    req: dict = {"model": model, "messages": msgs,
                 "max_tokens": int(body.get("max_tokens") or body.get("max_completion_tokens") or 1024)}
    if system:
        req["system"] = system
    if "temperature" in body:
        req["temperature"] = body["temperature"]
    return req


def from_messages_response(j: dict) -> dict:
    text = "".join(b.get("text", "") for b in j.get("content", []) if b.get("type") == "text")
    u = j.get("usage", {})
    p, c = u.get("input_tokens", 0), u.get("output_tokens", 0)
    stop = {"end_turn": "stop", "max_tokens": "length", "stop_sequence": "stop"}.get(
        j.get("stop_reason"), j.get("stop_reason") or "stop")
    return {
        "id": j.get("id", ""), "object": "chat.completion", "model": j.get("model", ""),
        "choices": [{"index": 0, "finish_reason": stop,
                     "message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c},
    }
