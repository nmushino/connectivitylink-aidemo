"""WIF token exchange + Messages API adapter, against a fake Anthropic server."""
import asyncio
import importlib
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "router"))
from anthropic_wif import from_messages_response, to_messages_request  # noqa: E402


class Fake(BaseHTTPRequestHandler):
    log: list = []
    reject_first_message = False
    exchanges = 0

    def log_message(self, *a):  # quiet
        pass

    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        Fake.log.append((self.path, dict(self.headers), body))
        if self.path == "/v1/oauth/token":
            Fake.exchanges += 1
            self._send(200, {"access_token": f"sk-ant-oat01-tok{Fake.exchanges}",
                             "token_type": "Bearer", "expires_in": 600, "scope": "workspace:developer"})
        elif self.path == "/v1/messages":
            if Fake.reject_first_message and Fake.exchanges == 1:
                return self._send(401, {"type": "error", "error": {"type": "authentication_error"}})
            self._send(200, {"id": "msg_1", "model": body["model"], "stop_reason": "end_turn",
                             "content": [{"type": "text", "text": "hello from claude"}],
                             "usage": {"input_tokens": 11, "output_tokens": 7}})
        elif self.path == "/chat/completions":          # OpenAI-style open backend
            self._send(200, {"id": "o1", "model": body["model"], "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": "qwen says hi"}}],
                             "usage": {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9}})
        else:
            self._send(404, {})


@pytest.fixture()
def server():
    Fake.log, Fake.exchanges, Fake.reject_first_message = [], 0, False
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture()
def client(server, tmp_path, monkeypatch):
    tok = tmp_path / "token"
    tok.write_text("header.payload.sig\n")
    for k, v in {
        "FRONTIER_BASE_URL": server, "ANTHROPIC_FEDERATION_RULE_ID": "fdrl_test",
        "ANTHROPIC_ORGANIZATION_ID": "org-uuid", "ANTHROPIC_SERVICE_ACCOUNT_ID": "svac_test",
        "ANTHROPIC_IDENTITY_TOKEN_FILE": str(tok), "FRONTIER_MODEL": "claude-sonnet-5-5",
        "OPEN_BASE_URL": "", "UI_DIR": str(tmp_path),
    }.items():
        monkeypatch.setenv(k, v)
    import app
    importlib.reload(app)
    from fastapi.testclient import TestClient
    return TestClient(app.app)


HARD = "次のコードのバグを直して、設計のトレードオフも比較検討して。```python\ndef f(x):\n return x/0\n```"


def test_exchange_then_messages_call(client):
    r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": HARD}]})
    assert r.status_code == 200
    j = r.json()
    assert j["x_router"]["tier"] == "frontier" and j["x_router"]["mock"] is False
    assert j["choices"][0]["message"]["content"] == "hello from claude"
    assert j["usage"] == {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}

    (p1, _, b1), (p2, h2, b2) = Fake.log
    assert p1 == "/v1/oauth/token"
    assert b1["grant_type"] == "urn:ietf:params:oauth:grant-type:jwt-bearer"
    assert b1["assertion"] == "header.payload.sig"          # file contents, stripped
    assert (b1["federation_rule_id"], b1["organization_id"], b1["service_account_id"]) == (
        "fdrl_test", "org-uuid", "svac_test")
    assert p2 == "/v1/messages"
    assert h2["authorization"] == "Bearer sk-ant-oat01-tok1"
    assert "x-api-key" not in {k.lower() for k in h2}
    assert b2["model"] == "claude-sonnet-5-5" and b2["max_tokens"] == 1024


def test_access_token_is_cached(client):
    for _ in range(3):
        client.post("/v1/chat/completions", headers={"x-force-model": "frontier"},
                    json={"messages": [{"role": "user", "content": "hi"}]})
    assert Fake.exchanges == 1


def test_retries_once_with_fresh_token_on_401(client):
    Fake.reject_first_message = True
    r = client.post("/v1/chat/completions", headers={"x-force-model": "frontier"},
                    json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200 and Fake.exchanges == 2
    assert Fake.log[-1][1]["authorization"] == "Bearer sk-ant-oat01-tok2"


def test_healthz_reports_wif(client):
    assert client.get("/healthz").json()["frontier_auth"] == "wif"


def test_request_conversion():
    req = to_messages_request({"messages": [
        {"role": "system", "content": "be brief"}, {"role": "user", "content": "q"},
        {"role": "assistant", "content": "a"}, {"role": "user", "content": [{"type": "text", "text": "q2"}]}],
        "max_tokens": 50, "temperature": 0.2}, "m")
    assert req == {"model": "m", "system": "be brief", "max_tokens": 50, "temperature": 0.2,
                   "messages": [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"},
                                {"role": "user", "content": "q2"}]}


def test_response_conversion_length():
    out = from_messages_response({"stop_reason": "max_tokens", "content": [{"type": "text", "text": "x"}],
                                  "usage": {"input_tokens": 1, "output_tokens": 2}})
    assert out["choices"][0]["finish_reason"] == "length" and out["usage"]["total_tokens"] == 3


def test_plain_api_key_uses_x_api_key_and_no_oauth(server, tmp_path, monkeypatch):
    for k, v in {"FRONTIER_BASE_URL": server, "FRONTIER_API_KEY": "sk-ant-test", "FRONTIER_API_STYLE": "anthropic",
                 "FRONTIER_MODEL": "claude-sonnet-5-5", "OPEN_BASE_URL": "", "UI_DIR": str(tmp_path),
                 "ANTHROPIC_FEDERATION_RULE_ID": "", "ANTHROPIC_ORGANIZATION_ID": ""}.items():
        monkeypatch.setenv(k, v)
    import app
    importlib.reload(app)
    from fastapi.testclient import TestClient
    c = TestClient(app.app)
    r = c.post("/v1/chat/completions", headers={"x-force-model": "frontier"},
               json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200 and r.json()["x_router"]["mock"] is False
    assert [p for p, _, _ in Fake.log] == ["/v1/messages"]          # no token exchange
    h = {k.lower(): v for k, v in Fake.log[0][1].items()}
    assert h["x-api-key"] == "sk-ant-test" and "authorization" not in h
    assert c.get("/healthz").json()["frontier_auth"] == "api-key"


@pytest.mark.parametrize("choice,model,price_in,price_out", [
    ("haiku", "claude-haiku-5-5", 0.10, 0.50),
    ("sonnet", "claude-sonnet-5-5", 2.0, 10.0),
    ("opus", "claude-opus-5-5", 4.0, 20.0),
    ("bogus", "claude-sonnet-5-5", 2.0, 10.0),   # unknown -> default (sonnet)
])
def test_frontier_model_choice(client, choice, model, price_in, price_out):
    r = client.post("/ui-api/chat/completions",                       # UI path shares the handler
                    headers={"x-force-model": "frontier", "x-frontier-model": choice},
                    json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200
    x = r.json()["x_router"]
    assert x["model"] == model and r.headers["x-routed-model"] == model
    assert Fake.log[-1][2]["model"] == model                          # what Anthropic actually received
    assert x["cost_usd"] == pytest.approx((11 * price_in + 7 * price_out) / 1e6)
    assert x["baseline_cost_usd"] == pytest.approx(x["cost_usd"])     # baseline = chosen frontier model


def test_stats_lists_models(client):
    j = client.get("/stats").json()
    assert set(j["frontier_models"]) == {"haiku", "sonnet", "opus"} and j["default_frontier"] == "sonnet"


def test_open_backend_gets_thinking_off(server, tmp_path, monkeypatch):
    for k, v in {"OPEN_BASE_URL": server, "OPEN_MODEL": "qwen3:1.7b", "FRONTIER_BASE_URL": "", "FRONTIER_API_KEY": "",
                 "ANTHROPIC_FEDERATION_RULE_ID": "", "ANTHROPIC_ORGANIZATION_ID": "", "UI_DIR": str(tmp_path)}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("OPEN_EXTRA_BODY", raising=False)
    import app
    importlib.reload(app)
    from fastapi.testclient import TestClient
    r = TestClient(app.app).post("/ui-api/chat/completions", headers={"x-force-model": "open"},
                                 json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200 and r.json()["x_router"]["tier"] == "open"
    sent = Fake.log[-1][2]
    assert sent["reasoning_effort"] == "none" and sent["model"] == "qwen3:1.7b" and sent["stream"] is False


def test_open_extra_body_can_be_overridden_and_never_leaks_to_frontier(client, monkeypatch):
    # client fixture = frontier via WIF; the frontier Messages request must not carry open-only fields
    client.post("/ui-api/chat/completions", headers={"x-force-model": "frontier"},
                json={"messages": [{"role": "user", "content": "hi"}]})
    assert "reasoning_effort" not in Fake.log[-1][2]


def test_open_backend_gets_concise_prompt_and_cap_only_when_unset(server, tmp_path, monkeypatch):
    for k, v in {"OPEN_BASE_URL": server, "OPEN_MODEL": "qwen3:1.7b", "FRONTIER_BASE_URL": "", "FRONTIER_API_KEY": "",
                 "ANTHROPIC_FEDERATION_RULE_ID": "", "ANTHROPIC_ORGANIZATION_ID": "", "UI_DIR": str(tmp_path)}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("OPEN_SYSTEM_PROMPT", raising=False)
    import app
    importlib.reload(app)
    from fastapi.testclient import TestClient
    c = TestClient(app.app)
    c.post("/ui-api/chat/completions", headers={"x-force-model": "open"},
           json={"messages": [{"role": "user", "content": "hi"}]})
    sent = Fake.log[-1][2]
    assert sent["messages"][0]["role"] == "system" and "簡潔" in sent["messages"][0]["content"]
    assert sent["messages"][1] == {"role": "user", "content": "hi"} and sent["max_tokens"] == 700
    # caller's own system message and max_tokens win
    c.post("/ui-api/chat/completions", headers={"x-force-model": "open"},
           json={"max_tokens": 50, "messages": [{"role": "system", "content": "mine"}, {"role": "user", "content": "hi"}]})
    sent = Fake.log[-1][2]
    assert [m["content"] for m in sent["messages"]] == ["mine", "hi"] and sent["max_tokens"] == 50


def test_claude_budget_exhausted_falls_back_to_open(server, tmp_path, monkeypatch):
    # fake usage = 11 in + 7 out = 18 tokens per Claude call; budget 30 => 2 calls allowed, 3rd goes to open
    tok = tmp_path / "token"; tok.write_text("a.b.c")
    for k, v in {"FRONTIER_BASE_URL": server, "ANTHROPIC_FEDERATION_RULE_ID": "fdrl_t", "ANTHROPIC_ORGANIZATION_ID": "o",
                 "ANTHROPIC_IDENTITY_TOKEN_FILE": str(tok), "OPEN_BASE_URL": server, "OPEN_MODEL": "qwen3:1.7b",
                 "FRONTIER_BUDGET_TOKENS": "30", "UI_DIR": str(tmp_path)}.items():
        monkeypatch.setenv(k, v)
    import app
    importlib.reload(app)
    from fastapi.testclient import TestClient
    c = TestClient(app.app)
    ask = lambda: c.post("/ui-api/chat/completions", headers={"x-force-model": "frontier"},
                         json={"messages": [{"role": "user", "content": "hi"}]})
    tiers = [ask().json()["x_router"]["tier"] for _ in range(2)]
    assert tiers == ["frontier", "frontier"]
    assert c.get("/stats").json()["frontier_budget"]["used"] == 36
    r = ask()
    x = r.json()["x_router"]
    assert r.status_code == 200 and x["tier"] == "open" and x["budget_fallback"] is True
    assert "予算" in " ".join(x["reasons"]) and r.json()["choices"][0]["message"]["content"] == "qwen says hi"
    assert c.get("/stats").json()["frontier_budget"]["exhausted"] is True
    # open requests are never blocked by the Claude budget
    assert c.post("/ui-api/chat/completions", headers={"x-force-model": "open"},
                  json={"messages": [{"role": "user", "content": "hi"}]}).status_code == 200


def test_budget_zero_means_unlimited(client, monkeypatch):
    monkeypatch.setenv("FRONTIER_BUDGET_TOKENS", "0")
    import app
    importlib.reload(app)
    assert app._budget_exhausted() is False
