"""Нейронка: агент Pydantic AI, модель через OpenRouter. Ключ — из keystore (Windows или переменная окружения)."""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field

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
        self._prices: dict[str, tuple[float, float]] | None = None

    def _get_agent(self) -> Agent:
        if self._agent is None:
            key, _src = keystore.get_key(self.cfg.provider)
            if not key:
                raise NoApiKey()
            model = OpenRouterModel(self.cfg.model, provider=OpenRouterProvider(api_key=key))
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
        """Сменились провайдер, модель или ключ — агент соберётся заново при следующем вопросе."""
        self._agent = None

    def _load_prices(self) -> dict[str, tuple[float, float]]:
        if self._prices is None:
            with urllib.request.urlopen(PRICES_URL, timeout=10) as r:
                data = json.load(r)["data"]
            self._prices = {m["id"]: (float(m["pricing"]["prompt"]), float(m["pricing"]["completion"])) for m in data}
        return self._prices

    def check(self, model: str, key: str | None) -> dict:
        """Бесплатная проверка без вопроса к модели: есть ли такая модель в OpenRouter и принят ли ключ.
        Значения: True / False / None (не проверил — нет связи)."""
        out = {"model_ok": None, "key_ok": None}
        try:
            self._prices = None
            out["model_ok"] = model in self._load_prices()
        except Exception as e:  # noqa: BLE001
            log.warning("не проверил модель: %s", type(e).__name__)
        if key:
            req = urllib.request.Request(KEY_URL, headers={"Authorization": f"Bearer {key}"})
            try:
                with urllib.request.urlopen(req, timeout=10):
                    out["key_ok"] = True
            except urllib.error.HTTPError as e:
                out["key_ok"] = False if e.code in (401, 403) else None
                log.warning("проверка ключа: HTTP %s", e.code)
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
