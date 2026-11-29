"""Нейронка: агент Pydantic AI, модель через OpenRouter. Ключ — из keystore (Windows или переменная окружения)."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx
from pydantic_ai import Agent
from pydantic_ai.capabilities import NativeTool
from pydantic_ai.common_tools.web_fetch import web_fetch_tool
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    ModelMessagesTypeAdapter,
    ModelResponse,
    NativeToolCallPart,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ToolCallPart,
)
from pydantic_ai.models.openrouter import OpenRouterModel, OpenRouterModelSettings
from pydantic_ai.native_tools import OpenRouterWebSearchToolSettings, WebSearchTool
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_ai.usage import UsageLimits

from . import keystore, tools
from .config import Config

log = logging.getLogger("brain.llm")
PRICES_URL = "https://openrouter.ai/api/v1/models"
KEY_URL = "https://openrouter.ai/api/v1/key"
# Предел шагов на один вопрос: инструменты (поиск и т.п.) не должны зациклиться и съесть дневной лимит.
MAX_REQUESTS = 6     # обращений к модели
MAX_TOOL_CALLS = 8   # вызовов инструментов
# Веб-поиск OpenRouter (серверный инструмент openrouter:web_search): платный, поэтому узко.
WEB_MAX_USES = 1         # поисков за одно обращение к модели (на вопрос их бывает 1–2)
WEB_MAX_RESULTS = 3      # ссылок за поиск (до 10 входят в цену)
WEB_MAX_CHARS = 1500     # текста с каждой найденной страницы — меньше токенов
PAGE_MAX_CHARS = 8000    # «прочитай страницу по ссылке» — не больше


def http_get(url: str, *, headers: dict | None = None, proxy: str | None = None,
             timeout: float = 10.0) -> tuple[int, bytes]:
    """Синхронный GET к OpenRouter. proxy — socks5h/http URL или None (напрямую).
    Вынесено, чтобы тесты могли подменить без сети."""
    try:
        with httpx.Client(proxy=proxy, timeout=timeout) as client:
            r = client.get(url, headers=headers or {})
            return r.status_code, r.content
    except ImportError as e:
        # httpx без socksio: SOCKS не заведётся
        if proxy and "socks" in str(e).lower():
            raise RuntimeError(
                'Для SOCKS-прокси установите пакет: pip install "httpx[socks]"'
            ) from e
        raise


def web_tools(cfg: Config) -> tuple[list, list]:
    """(обычные инструменты, возможности агента) для интернета: чтение страницы и поиск OpenRouter."""
    if not (cfg.tools and cfg.web_search):
        return [], []
    search = WebSearchTool(max_uses=WEB_MAX_USES, provider_settings={"openrouter": OpenRouterWebSearchToolSettings(
        engine=cfg.web_engine, mode=cfg.web_mode, max_results=WEB_MAX_RESULTS, max_characters=WEB_MAX_CHARS)})
    return [web_fetch_tool(max_content_length=PAGE_MAX_CHARS)], [NativeTool(search)]


def web_searches(messages) -> int:
    """Сколько поисков OpenRouter сделал за ответ: server_tool_use.web_search_requests в ответах модели."""
    n = 0
    for m in messages:
        if isinstance(m, ModelResponse) and m.provider_details:
            n += int((m.provider_details.get("server_tool_use") or {}).get("web_search_requests") or 0)
    return n


class NoApiKey(Exception):
    pass


@dataclass
class Answer:
    text: str
    model: str
    tokens_in: int
    tokens_out: int
    cost_usd: float | None
    llm_ms: int
    messages_json: str
    actions: list[dict] = field(default_factory=list)  # что сделать псу: напоминания (tools.set_reminder)
    tools: list[str] = field(default_factory=list)  # какие инструменты звала нейронка, по порядку


class Llm:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._agent: Agent | None = None
        self._http: httpx.AsyncClient | None = None  # свой клиент, если задан прокси
        self._prices: dict[str, tuple[float, float]] | None = None

    def _get_agent(self) -> Agent:
        if self._agent is None:
            key, _src = keystore.get_key(self.cfg.provider)
            if not key:
                raise NoApiKey()
            proxy = keystore.get_proxy()
            http_client = None
            if proxy:
                # свой AsyncClient: трафик к OpenRouter через SOCKS/HTTP; web_fetch прокси не трогает
                self._http = httpx.AsyncClient(proxy=proxy)
                http_client = self._http
            model = OpenRouterModel(
                self.cfg.model,
                provider=OpenRouterProvider(api_key=key, http_client=http_client),
            )
            settings = OpenRouterModelSettings(
                openrouter_usage={"include": True},
                openrouter_reasoning={"enabled": False},  # справке рассуждения не нужны: дешевле и предсказуемее
                max_tokens=self.cfg.max_answer_tokens,
            )
            # instructions (а не system_prompt): подставляются в каждый запуск, даже с message_history.
            # Подсказка о возможностях — отдельно от «характера», чтобы свой характер её не стирал.
            instructions = self.cfg.system_prompt
            if self.cfg.tools:
                instructions = f"{instructions}\n\n{tools.TOOLS_HINT}"
            web, caps = web_tools(self.cfg)
            if web:
                instructions = f"{instructions}\n{tools.WEB_HINT}"
            self._agent = Agent(model, model_settings=settings, instructions=instructions, deps_type=tools.Deps,
                                tools=[*tools.TOOLS, *web] if self.cfg.tools else (), capabilities=caps)
        return self._agent

    def reset(self) -> None:
        """Сменились провайдер, модель, ключ или прокси — агент соберётся заново при следующем вопросе."""
        self._agent = None
        old, self._http = self._http, None
        if old is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            try:
                asyncio.run(old.aclose())
            except Exception:  # noqa: BLE001
                pass
        else:
            loop.create_task(old.aclose())

    def _load_prices(self, proxy: str | None = None) -> dict[str, tuple[float, float]]:
        if self._prices is None:
            if proxy is None:
                proxy = keystore.get_proxy()
            code, body = http_get(PRICES_URL, proxy=proxy)
            if code != 200:
                raise RuntimeError(f"прайс OpenRouter: HTTP {code}")
            data = json.loads(body)["data"]
            self._prices = {m["id"]: (float(m["pricing"]["prompt"]), float(m["pricing"]["completion"])) for m in data}
        return self._prices

    def check(self, model: str, key: str | None, proxy: str | None = None) -> dict:
        """Бесплатная проверка без вопроса к модели: есть ли такая модель в OpenRouter и принят ли ключ.
        proxy — URL для этой проверки (уже разрешённый сервером); None = без прокси.
        Значения: True / False / None (не проверил — нет связи)."""
        out = {"model_ok": None, "key_ok": None}
        try:
            self._prices = None
            out["model_ok"] = model in self._load_prices(proxy=proxy)
        except Exception as e:  # noqa: BLE001
            log.warning("не проверил модель: %s", type(e).__name__)
        if key:
            try:
                code, _body = http_get(KEY_URL, headers={"Authorization": f"Bearer {key}"}, proxy=proxy)
                if code in (401, 403):
                    out["key_ok"] = False
                    log.warning("проверка ключа: HTTP %s", code)
                elif 200 <= code < 300:
                    out["key_ok"] = True
                else:
                    out["key_ok"] = None
                    log.warning("проверка ключа: HTTP %s", code)
            except Exception as e:  # noqa: BLE001
                log.warning("не проверил ключ: %s", type(e).__name__)
        return out

    def _price_cost(self, tokens_in: int, tokens_out: int) -> float | None:
        """Запасной расчёт стоимости по прайсу OpenRouter, если cost не пришёл в ответе."""
        try:
            p = self._load_prices().get(self.cfg.model)
            return None if p is None else tokens_in * p[0] + tokens_out * p[1]
        except Exception as e:  # noqa: BLE001
            log.warning("не получил прайс OpenRouter: %s", e)
            return None

    async def ask(self, question: str, history_jsons: list[str],
                  on_delta: Callable[[str], None] | None = None,
                  on_tool: Callable[[str], None] | None = None) -> Answer:
        """Вопрос нейронке. on_delta — получает куски текста ответа по мере генерации (для живого вывода),
        on_tool — имя инструмента, который нейронка сейчас зовёт (пёс пишет «ищу файлы…»)."""
        agent = self._get_agent()
        history = []
        for j in history_jsons:
            history.extend(ModelMessagesTypeAdapter.validate_json(j))
        deps = tools.Deps()

        async def stream(_ctx, events) -> None:
            async for ev in events:
                if isinstance(ev, PartStartEvent) and isinstance(ev.part, TextPart) and ev.part.content:
                    if on_delta:
                        on_delta(ev.part.content)
                elif isinstance(ev, PartDeltaEvent) and isinstance(ev.delta, TextPartDelta) and ev.delta.content_delta:
                    if on_delta:
                        on_delta(ev.delta.content_delta)
                elif isinstance(ev, PartStartEvent) and isinstance(ev.part, NativeToolCallPart) and on_tool:
                    on_tool(ev.part.tool_name)  # поиск OpenRouter идёт на сервере — видно только начало
                elif isinstance(ev, FunctionToolCallEvent) and on_tool:
                    on_tool(ev.part.tool_name)

        t0 = time.perf_counter()
        limits = UsageLimits(request_limit=MAX_REQUESTS, tool_calls_limit=MAX_TOOL_CALLS)
        result = await agent.run(question, message_history=history or None, deps=deps, usage_limits=limits,
                                 event_stream_handler=stream if (on_delta or on_tool) else None)
        llm_ms = int((time.perf_counter() - t0) * 1000)
        usage = result.usage  # в pydantic-ai 2.x — свойство (проверено на 2.68.0 в brain/spike.py)
        tin, tout = int(usage.input_tokens or 0), int(usage.output_tokens or 0)
        new = result.new_messages()
        costs = [m.provider_details.get("cost") for m in new if isinstance(m, ModelResponse) and m.provider_details]
        called = [p.tool_name for m in new if isinstance(m, ModelResponse) for p in m.parts
                  if isinstance(p, (ToolCallPart, NativeToolCallPart))]
        # поиск OpenRouter идёт на его сервере: в сообщениях его нет, есть только счётчик в provider_details
        called += ["web_search"] * web_searches(new)
        costs = [float(c) for c in costs if c is not None]
        cost = sum(costs) if costs else self._price_cost(tin, tout)
        return Answer(
            text=str(result.output),
            model=result.response.model_name or self.cfg.model,
            tokens_in=tin,
            tokens_out=tout,
            cost_usd=cost,
            llm_ms=llm_ms,
            messages_json=result.new_messages_json().decode("utf-8"),
            actions=deps.actions,
            tools=called,
        )
