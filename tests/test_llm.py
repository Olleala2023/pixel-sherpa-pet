"""Llm: check, _price_cost, ask — только с фейками, без сети."""
import json
from types import SimpleNamespace

import pytest
from pydantic_ai.messages import (ModelMessagesTypeAdapter, ModelRequest, ModelResponse, TextPart,
                                  UserPromptPart)

from brain import llm as llm_mod
from brain.config import Config
from brain.llm import Llm, NoApiKey

PRICES = {"data": [{"id": "a/b", "pricing": {"prompt": "0.000001", "completion": "0.000002"}}]}


def fake_http_get(prices=PRICES, key_code=200, models_exc=None):
    calls = []

    def _get(url, *, headers=None, proxy=None, timeout=10.0):
        calls.append({"url": url, "headers": headers or {}, "proxy": proxy})
        if url == llm_mod.PRICES_URL:
            if models_exc:
                raise models_exc
            return 200, json.dumps(prices).encode()
        if url == llm_mod.KEY_URL:
            return key_code, b"{}"
        raise AssertionError(url)

    _get.calls = calls
    return _get


@pytest.fixture
def llm():
    return Llm(Config(model="a/b"))


def test_price_cost(llm, monkeypatch):
    monkeypatch.setattr(llm_mod, "http_get", fake_http_get())
    assert llm._price_cost(1000, 500) == pytest.approx(0.002)


def test_price_cost_unknown_model(monkeypatch):
    monkeypatch.setattr(llm_mod, "http_get", fake_http_get())
    assert Llm(Config(model="zzz"))._price_cost(1, 1) is None


def test_price_cost_no_network(llm, monkeypatch):
    monkeypatch.setattr(llm_mod, "http_get", fake_http_get(models_exc=OSError("net")))
    assert llm._price_cost(1, 1) is None


def test_check_all_ok(llm, monkeypatch):
    monkeypatch.setattr(llm_mod, "http_get", fake_http_get())
    assert llm.check("a/b", "key") == {"model_ok": True, "key_ok": True}


def test_check_unknown_model_no_key(llm, monkeypatch):
    f = fake_http_get()
    monkeypatch.setattr(llm_mod, "http_get", f)
    assert llm.check("x/y", None) == {"model_ok": False, "key_ok": None}
    assert llm_mod.KEY_URL not in [c["url"] for c in f.calls]


@pytest.mark.parametrize("code,expected", [(401, False), (403, False), (500, None), (429, None)])
def test_check_key_codes(llm, monkeypatch, code, expected):
    monkeypatch.setattr(llm_mod, "http_get", fake_http_get(key_code=code))
    assert llm.check("a/b", "key")["key_ok"] is expected


def test_check_offline(llm, monkeypatch):
    def boom(*a, **k):
        raise OSError("offline")

    monkeypatch.setattr(llm_mod, "http_get", boom)
    assert llm.check("a/b", "key") == {"model_ok": None, "key_ok": None}


def test_check_sends_bearer(llm, monkeypatch):
    f = fake_http_get()
    monkeypatch.setattr(llm_mod, "http_get", f)
    llm.check("a/b", "sekret")
    key_calls = [c for c in f.calls if c["url"] == llm_mod.KEY_URL]
    assert key_calls and key_calls[0]["headers"].get("Authorization") == "Bearer sekret"


def test_check_passes_proxy(llm, monkeypatch):
    f = fake_http_get()
    monkeypatch.setattr(llm_mod, "http_get", f)
    proxy = "socks5h://u:p@127.0.0.1:1080"
    llm.check("a/b", "key", proxy=proxy)
    assert {c["proxy"] for c in f.calls} == {proxy}


# ---------- ask с фейковым агентом ----------

class FakeResult:
    def __init__(self, cost):
        self.usage = SimpleNamespace(input_tokens=100, output_tokens=40)
        self.response = SimpleNamespace(model_name="a/b-served")
        self.output = "готово"
        pd = {"cost": cost} if cost is not None else None
        self._msgs = [ModelRequest(parts=[UserPromptPart(content="в")]),
                      ModelResponse(parts=[TextPart(content="готово")], provider_details=pd)]

    def new_messages(self):
        return self._msgs

    def new_messages_json(self):
        return ModelMessagesTypeAdapter.dump_json(self._msgs)


class FakeAgent:
    def __init__(self, cost):
        self.cost, self.calls = cost, []

    async def run(self, question, message_history=None, deps=None, event_stream_handler=None,
            usage_limits=None):
        self.calls.append((question, message_history))
        self.deps, self.handler = deps, event_stream_handler
        return FakeResult(self.cost)


async def test_ask_uses_cost_from_response(llm, monkeypatch):
    agent = FakeAgent(0.0123)
    monkeypatch.setattr(llm, "_get_agent", lambda: agent)
    a = await llm.ask("вопрос", [])
    assert (a.text, a.model, a.tokens_in, a.tokens_out, a.cost_usd) == ("готово", "a/b-served", 100, 40, 0.0123)
    assert agent.calls == [("вопрос", None)]
    json.loads(a.messages_json)


async def test_ask_falls_back_to_price(llm, monkeypatch):
    monkeypatch.setattr(llm, "_get_agent", lambda: FakeAgent(None))
    monkeypatch.setattr(llm_mod, "http_get", fake_http_get())
    a = await llm.ask("в", [])
    assert a.cost_usd == pytest.approx(100 * 1e-6 + 40 * 2e-6)


async def test_ask_cost_none_when_no_price(llm, monkeypatch):
    monkeypatch.setattr(llm, "_get_agent", lambda: FakeAgent(None))
    monkeypatch.setattr(llm_mod, "http_get", fake_http_get(models_exc=OSError()))
    assert (await llm.ask("в", [])).cost_usd is None


async def test_ask_history_roundtrip(llm, monkeypatch):
    agent = FakeAgent(0.01)
    monkeypatch.setattr(llm, "_get_agent", lambda: agent)
    first = await llm.ask("один", [])
    await llm.ask("два", [first.messages_json])
    hist = agent.calls[1][1]
    assert len(hist) == 2 and isinstance(hist[1], ModelResponse)


async def test_ask_no_key(llm):
    with pytest.raises(NoApiKey):  # keystore подменён autouse-фикстурой, ключа нет
        await llm.ask("в", [])


def test_reset_drops_agent(llm):
    llm._agent = object()
    llm.reset()
    assert llm._agent is None


# ---------- интернет: поиск OpenRouter и чтение страницы ----------

def test_web_tools_follow_config(cfg):
    from brain.llm import WEB_MAX_USES, web_tools

    fetch, caps = web_tools(cfg)  # по умолчанию включено: parallel, fast
    assert [t.name for t in fetch] == ["web_fetch"] and len(caps) == 1
    search = caps[0].tool
    st = search.provider_settings["openrouter"]
    assert search.max_uses == WEB_MAX_USES and st["engine"] == "parallel" and st["mode"] == "fast"
    cfg.web_search = False
    assert web_tools(cfg) == ([], [])
    cfg.web_search, cfg.tools = True, False
    assert web_tools(cfg) == ([], [])


def test_web_searches_counted_from_provider_details():
    from pydantic_ai.messages import ModelRequest, TextPart, UserPromptPart

    from brain.llm import web_searches

    msgs = [
        ModelRequest(parts=[UserPromptPart(content="q")]),
        ModelResponse(parts=[TextPart(content="a")],
                      provider_details={"cost": 0.001, "server_tool_use": {"web_search_requests": 1}}),
        ModelResponse(parts=[TextPart(content="b")], provider_details={"cost": 0.001}),
        ModelResponse(parts=[TextPart(content="c")], provider_details={"server_tool_use": {"web_search_requests": 2}}),
    ]
    assert web_searches(msgs) == 3


def test_config_web_defaults(paths):
    from brain.config import load_config

    c = load_config(paths.config)
    assert (c.web_search, c.web_engine, c.web_mode) == (True, "parallel", "fast")
    assert 'web_engine = "parallel"' in paths.config.read_text(encoding="utf-8")
