from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Literal, Protocol

from tg_summary_bot.llm import LLMClient
from tg_summary_bot.casino import CASINO_OBJECT_RE
from tg_summary_bot.periods import parse_period
from tg_summary_bot.chat_search import is_chat_search_request


Action = Literal[
    "question", "summary", "search", "wiki", "image", "meme", "video", "transcribe", "profile_show", "casino", "casino_bot", "none"
]
ALLOWED_ACTIONS: frozenset[str] = frozenset(
    {"question", "summary", "search", "wiki", "image", "meme", "video", "transcribe", "profile_show", "casino", "casino_bot", "none"}
)
MAX_ROUTER_INPUT_CHARS = 2000
MAX_QUERY_CHARS = 500
MAX_PERIOD_CHARS = 32
MAX_PERIOD = timedelta(days=365)
ROUTER_TIMEOUT_SECONDS = 90
MEME_REQUEST_RE = re.compile(r"\b(?:мем\w*|meme\w*)\b", re.IGNORECASE)
JOKE_REQUEST_RE = re.compile(r"\b(?:пошути\w*|шутк\w*|рассмеши\w*)\b", re.IGNORECASE)
PROFILE_REQUEST_RE = re.compile(r"\b(?:профил\w*|паспорт\w*)\b", re.IGNORECASE)
PROFILE_TARGET_RE = re.compile(
    r"\b(?:профил\w*|паспорт\w*)\s+(?:участника\s+)?(?P<target>.+)$",
    re.IGNORECASE,
)
PROFILE_SELF_RE = re.compile(r"^(?:мой|моя|мое|моё|свой|своя|свое|своё)\b", re.IGNORECASE)
CASINO_VERB_RE = re.compile(
    r"\b(?:крути\w*|крутан\w*|крутануть\w*|прокрути\w*|запусти\w*|сыграй\w*)\b",
    re.IGNORECASE,
)
CASINO_SELF_RE = re.compile(r"\b(?:себе|сам|сама|свой|своя|своё|свое)\b", re.IGNORECASE)

ROUTER_SYSTEM_PROMPT = """Ты маршрутизатор действий Telegram-бота. Верни только один JSON object без Markdown и текста.
    Схема: {"action":"question|summary|search|wiki|image|meme|video|transcribe|profile_show|casino|casino_bot|none","period":string|null,"query":string|null}.
Для явного поиска сообщения в чате выбирай search, query — только искомые слова, без служебных слов.
«найди сообщение где я говорил про покупку видеокарты» -> {"action":"search","period":null,"query":"покупка видеокарты"}.
Выбирай summary для просьб о саммари, wiki для поиска в Wikipedia, image для OCR/описания картинки,
meme для мема из картинки, video для анализа видео, transcribe для расшифровки replied voice/audio,
profile_show для просмотра профиля участника; имя участника верни в query, а для профиля автора оставь query=null.
Обычные вопросы и сомнения: question. Не добавляй ключи действий вне схемы.
«Что думаешь?», «Придумай подпись», «А теперь от лица кота» — это question:
пользователь просит текстовый ответ, а не повторное распознавание или создание картинки.
«Что думаешь об этом видео?» и «Распознай это видео, а потом скажи, что думаешь» — question:
если нужно, ассистент сначала распознает материал. «Просто распознай видео» — video,
«Распознай текст на фото» — image, «Сделай мем из фото» — meme.
 Выбирай profile_show только при явной просьбе показать профиль или паспорт участника. Вопросы о тебе,
твоём имени, модели или возможностях всегда означают question.
Выбирай meme только если пользователь явно просит мем или meme. Просьба «пошути», «расскажи шутку» или
«рассмеши» всегда означает question, даже если сообщение является reply на картинку.
Примеры: просьба «саммари за 6 часов» -> {"action":"summary","period":"6h","query":null};
«найди в википедии Ada Lovelace» -> {"action":"wiki","period":null,"query":"Ada Lovelace"};
 «распознай это YouTube видео https://youtu.be/example» -> {"action":"video","period":null,"query":null};
 «прокрути казино», «крутань слот» или «крутануть казик» -> {"action":"casino","period":null,"query":null};
 «крутани казик на 50 очков» или «крутани казик на все бабки» -> {"action":"casino","period":null,"query":null}.
 Для casino и casino_bot всегда оставляй period=null и query=null: ставку разбирает код из исходного запроса.
 «просто расскажи шутку» -> {"action":"question","period":null,"query":null}."""


@dataclass(frozen=True)
class IntentRoute:
    action: Action
    period: str | None = None
    query: str | None = None
    valid: bool = True
    reason: str = "ok"


class IntentRouterProtocol(Protocol):
    async def route(self, text: str) -> IntentRoute: ...

    async def unload(self) -> None: ...


def fallback_route(reason: str) -> IntentRoute:
    return IntentRoute(action="none", valid=False, reason=reason)


def is_joke_request(text: str) -> bool:
    return bool(JOKE_REQUEST_RE.search(text))


def is_casino_request(text: str) -> bool:
    return bool(CASINO_VERB_RE.search(text) and CASINO_OBJECT_RE.search(text))


def infer_profile_query(text: str) -> str | None:
    match = PROFILE_TARGET_RE.search(text)
    if not match:
        return None
    target = match.group("target").strip(" \t\r\n,;:!?.-—–")
    if not target or PROFILE_SELF_RE.match(target):
        return None
    return target[:MAX_QUERY_CHARS]


def parse_route_response(response: str) -> IntentRoute:
    """Accept exactly one JSON object matching the narrow router contract."""
    try:
        value = json.loads(response)
    except (TypeError, ValueError, json.JSONDecodeError):
        return fallback_route("invalid_json")
    if not isinstance(value, dict):
        return fallback_route("not_object")

    action = value.get("action")
    period = value.get("period")
    query = value.get("query")
    if not isinstance(action, str) or action not in ALLOWED_ACTIONS:
        return fallback_route("invalid_action")
    if period is not None and not isinstance(period, str):
        return fallback_route("invalid_period_type")
    if query is not None and not isinstance(query, str):
        return fallback_route("invalid_query_type")
    if period is not None and len(period) > MAX_PERIOD_CHARS:
        return fallback_route("period_too_long")
    if query is not None and len(query) > MAX_QUERY_CHARS:
        return fallback_route("query_too_long")
    if period is not None:
        try:
            if parse_period(period) > MAX_PERIOD:
                return fallback_route("period_too_long_range")
        except (ValueError, TypeError, OverflowError):
            return fallback_route("invalid_period")
    if action == "wiki" and not (query and query.strip()):
        return fallback_route("missing_wiki_query")
    if action in {"casino", "casino_bot"} and (period is not None or query is not None):
        return fallback_route("invalid_casino_fields")
    return IntentRoute(action=action, period=period, query=query)


class IntentRouter:
    def __init__(self, client: LLMClient) -> None:
        self.client = client

    async def route(self, text: str) -> IntentRoute:
        if is_chat_search_request(text):
            # Explicit message search remains available even when the model is offline.
            return IntentRoute(action="search")
        try:
            async with asyncio.timeout(ROUTER_TIMEOUT_SECONDS):
                response = await self.client.complete(
                    system=ROUTER_SYSTEM_PROMPT,
                    user=text[:MAX_ROUTER_INPUT_CHARS],
                    response_format="json",
                )
        except TimeoutError:
            return fallback_route("timeout")
        except Exception:  # noqa: BLE001
            return fallback_route("model_error")
        route = parse_route_response(response)
        if route.action == "search" and not is_chat_search_request(text):
            return fallback_route("search_not_explicit")
        if route.action == "meme" and not MEME_REQUEST_RE.search(text):
            return fallback_route("meme_not_explicit")
        if route.action == "profile_show" and not PROFILE_REQUEST_RE.search(text):
            return fallback_route("profile_not_explicit")
        if route.action in {"casino", "casino_bot"} and not is_casino_request(text):
            return fallback_route("casino_not_explicit")
        if route.action in {"casino", "casino_bot"}:
            # Wallet selection is lexical policy, never a model decision.
            route = replace(route, action="casino_bot" if CASINO_SELF_RE.search(text) else "casino")
        if route.action == "profile_show" and not (route.query and route.query.strip()):
            inferred_query = infer_profile_query(text)
            if inferred_query:
                route = replace(route, query=inferred_query)
        return route

    async def unload(self) -> None:
        await self.client.unload()
