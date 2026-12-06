from __future__ import annotations

import asyncio
import re
from collections import Counter
from difflib import SequenceMatcher

from tg_summary_bot.llm import LLMClient
from tg_summary_bot.observability import trace, update_span_metadata


TRANSCRIPT_FORMAT_PROMPT_VERSION = "v6-readable-light-edit"


TRANSCRIPT_FORMAT_SYSTEM_PROMPT = """
Ты аккуратно форматируешь расшифровку голосового сообщения или аудиодорожки.
Сохраняй все существенные мысли, детали, имена, числа и порядок изложения.
Не добавляй новые факты, выводы, заголовки от себя и краткое содержание.
Раздели текст на небольшие смысловые абзацы пустой строкой, расставь пунктуацию
и заглавные буквы. Удали бессмысленные звуки и слова-паразиты вроде «эээ», «эм»,
«ну», «типа» только там, где они не несут смысла, и явные повторы распознавания.
Не сокращай содержание, не пересказывай и не превращай речь в конспект.
Сохраняй разговорный стиль, если он не мешает чтению.

Если весь текст на русском, верни только отредактированную расшифровку без заголовков.
Не добавляй секцию «Перевод на русский» для русского текста. Запрещено переводить русский на русский.
Если сомневаешься, русский ли текст, считай его русским и не добавляй перевод.
Если есть польский, английский или другой нерусский язык, верни:
**Оригинал**
<аккуратно отформатированный исходный текст на оригинальном языке>

**Перевод на русский**
<точный перевод нерусских фрагментов на русский>

Если текст смешанный, в оригинале сохрани все языки, а в переводе переведи только нерусские фрагменты; русские фрагменты не дублируй.
Верни только готовую расшифровку без комментариев.
""".strip()


TRANSCRIPT_TRANSLATE_SYSTEM_PROMPT = """
Ты переводишь расшифровку аудио на русский язык.
Не сокращай, не пересказывай и не добавляй новые факты.
Сохрани оригинальный текст и дай точный русский перевод.
Верни строго такой формат:

**Оригинал**
<исходная расшифровка>

**Перевод на русский**
<точный перевод на русский>
""".strip()


class TranscriptFormatter:
    def __init__(self, llm: LLMClient, *, model_name: str, max_chars: int) -> None:
        self.llm = llm
        self.model_name = model_name
        self.max_chars = max_chars

    @property
    def cache_key(self) -> str:
        return f"transcript_format={TRANSCRIPT_FORMAT_PROMPT_VERSION}:{self.model_name}"

    @trace(name="transcript.format")
    async def format(self, transcript: str) -> str:
        text = transcript.strip()
        if not text:
            return ""
        if len(text) > self.max_chars:
            raise RuntimeError(
                f"Transcript is too long to format: {len(text)} chars. "
                f"Limit: {self.max_chars} chars."
            )
        update_span_metadata(
            {
                "model": self.model_name,
                "transcript_chars": len(text),
                "max_chars": self.max_chars,
            }
        )

        user = f"""
Сделай расшифровку читаемой: смысловые абзацы, пунктуация, без лишних слов-паразитов.
Не сокращай содержание, сохрани все мысли и детали.
Если расшифровка уже на русском, не добавляй заголовки и не добавляй перевод.
Если расшифровка содержит польский или другой нерусский язык, добавь перевод на русский по правилам системной инструкции.

Расшифровка:
{text}
""".strip()
        formatted = await self.llm.complete(system=TRANSCRIPT_FORMAT_SYSTEM_PROMPT, user=user)
        formatted = remove_unneeded_russian_translation(text, formatted)
        if looks_non_russian(text) and not has_russian_translation(formatted):
            formatted = await self.translate_to_russian(text)
        sections = split_translation_sections(formatted)
        if sections is not None:
            original, translation = sections
            safe_original = await safe_formatted_transcript_async(text, original)
            if safe_original != original:
                # Never attach a translation to an original that failed validation:
                # the model may have shortened both sections together.
                return text
            if translation:
                return f"**Оригинал**\n{original}\n\n**Перевод на русский**\n{translation}"
            return original
        return await safe_formatted_transcript_async(text, formatted)

    @trace(name="transcript.translate", type="llm")
    async def translate_to_russian(self, transcript: str) -> str:
        text = transcript.strip()
        if not text:
            return ""
        if len(text) > self.max_chars:
            raise RuntimeError(
                f"Transcript is too long to translate: {len(text)} chars. "
                f"Limit: {self.max_chars} chars."
            )
        update_span_metadata(
            {
                "model": self.model_name,
                "transcript_chars": len(text),
                "max_chars": self.max_chars,
            }
        )

        user = f"""
Переведи расшифровку на русский. Не сокращай и не пересказывай текст.

Расшифровка:
{text}
""".strip()
        return await self.llm.complete(system=TRANSCRIPT_TRANSLATE_SYSTEM_PROMPT, user=user)

    async def unload(self) -> None:
        await self.llm.unload()


COMPARISON_FILLERS = {
    "э", "ээ", "эээ", "ээээ", "эм", "м", "мм", "ммм", "ну", "типа",
    "um", "uh", "erm", "hmm", "mmm", "yyy",
}


def comparison_words(text: str) -> list[str]:
    """Remove permitted fillers before a linear-time content comparison."""
    return [word for word in re.findall(r"\w+", text.casefold())
            if word not in COMPARISON_FILLERS]


def without_consecutive_repeats(words: list[str]) -> list[str]:
    deduplicated: list[str] = []
    for word in words:
        if not deduplicated or word != deduplicated[-1]:
            deduplicated.append(word)
    return deduplicated


def has_sufficient_sequence_overlap(original: list[str], result: list[str]) -> bool:
    if not original or not result:
        return False
    matches = sum(block.size for block in SequenceMatcher(
        None, original, result, autojunk=False,
    ).get_matching_blocks())
    return matches >= len(original) * 0.6 and matches >= len(result) * 0.6


def has_safe_deduplicated_overlap(original: list[str], result: list[str]) -> bool:
    if not original or not result:
        return False
    # This fallback is only for deletion-only stutter cleanup. Per-token counts
    # block both new words and repeated insertions of words already present.
    original_counts = Counter(original)
    result_counts = Counter(result)
    if any(result_counts[word] > original_counts[word] for word in result_counts):
        return False
    # After consecutive deduplication every remaining token must still be there
    # in exactly the same order: no truncation, substitution, or reordering.
    return (without_consecutive_repeats(original)
            == without_consecutive_repeats(result))


def is_safe_formatted_transcript(source: str, formatted: str) -> bool:
    """Accept light edits while preserving token order and the source tail."""
    candidate = formatted.strip()
    if not candidate:
        return False
    original_words = comparison_words(source)
    result_words = comparison_words(candidate)
    return (has_sufficient_sequence_overlap(original_words, result_words)
            or has_safe_deduplicated_overlap(original_words, result_words))


def safe_formatted_transcript(source: str, formatted: str) -> str:
    """Reject obvious truncation or unrelated output, not ordinary light edits."""
    candidate = formatted.strip()
    return candidate if is_safe_formatted_transcript(source, candidate) else source


async def safe_formatted_transcript_async(source: str, formatted: str) -> str:
    # SequenceMatcher preserves word order but can be expensive on repetitive
    # tokens. Keep that CPU work out of the bot event loop and shared GPU waiters.
    return await asyncio.to_thread(safe_formatted_transcript, source, formatted)


def normalized_heading(line: str) -> str:
    heading = line.strip()
    heading = re.sub(r"^#{1,6}(?:\s+|$)", "", heading)
    heading = re.sub(r"\s+#+\s*$", "", heading)
    heading = heading.replace("**", "").replace("__", "").replace("*", "").replace("_", "")
    return re.sub(r"\s+", " ", heading.strip().rstrip(":").strip()).casefold()


def find_heading(text: str, title: str) -> re.Match[str] | None:
    for match in re.finditer(r"(?m)^[^\n]*$", text):
        if normalized_heading(match.group(0)) == title:
            return match
    return None


def split_translation_sections(text: str) -> tuple[str, str] | None:
    header = find_heading(text, "перевод на русский")
    if header is None:
        return None
    original = text[:header.start()].strip()
    original_header = find_heading(original, "оригинал")
    if original_header is not None and not original[:original_header.start()].strip():
        original = original[original_header.end():].strip()
    return original, text[header.end():].strip()


def has_russian_translation(text: str) -> bool:
    return find_heading(text, "перевод на русский") is not None


def remove_unneeded_russian_translation(source: str, formatted: str) -> str:
    if not looks_mostly_russian(source):
        return formatted
    sections = split_translation_sections(formatted)
    if sections is None:
        return formatted
    original, _ = sections
    return original or source.strip()


def looks_non_russian(text: str) -> bool:
    latin, cyrillic = count_script_letters(text)
    return latin >= 12 and latin > cyrillic * 2


def looks_mostly_russian(text: str) -> bool:
    latin, cyrillic = count_script_letters(text)
    return cyrillic >= 12 and cyrillic >= latin * 2


def count_script_letters(text: str) -> tuple[int, int]:
    latin = 0
    cyrillic = 0
    polish_extra = set("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")
    for char in text:
        lower = char.lower()
        if "a" <= lower <= "z" or char in polish_extra:
            latin += 1
        elif "а" <= lower <= "я" or lower == "ё":
            cyrillic += 1
    return latin, cyrillic
