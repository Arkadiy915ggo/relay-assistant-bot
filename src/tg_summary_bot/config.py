from __future__ import annotations

import os
import math
import json
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv


DEFAULT_WIKI_USER_AGENT = "telegram-summary-bot/0.1 (https://github.com/Arkadiy915ggo/relay-assistant-bot)"
DEFAULT_JOKE_MAX_SOURCE_AGE = timedelta(hours=48)


def _csv_ints(value: str) -> set[int]:
    result: set[int] = set()
    for item in value.split(","):
        item = item.strip()
        if item:
            result.add(int(item))
    return result


def _tts_int(name: str, default: int) -> int:
    # Optional TTS misconfiguration is diagnosed by the synthesizer, not fatal to text startup.
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return 0


def _csv_strings(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _bool(value: str, *, default: bool = False) -> bool:
    normalized = value.strip().lower()
    if not normalized:
        return default
    return normalized in {"1", "true", "yes", "on"}


def _duration(value: str, *, name: str) -> timedelta:
    raw = value.strip().lower()
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if len(raw) < 2 or raw[-1] not in units:
        raise RuntimeError(f"{name} must be a positive duration such as 24h")
    try:
        amount = int(raw[:-1])
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a positive duration such as 24h") from exc
    if amount <= 0:
        raise RuntimeError(f"{name} must be positive")
    return timedelta(seconds=amount * units[raw[-1]])


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    allowed_chat_ids: set[int]
    joke_awards_disabled_chat_ids: set[int]
    casino_disabled_chat_ids: set[int]
    llm_provider: str
    openai_api_key: str
    openai_base_url: str
    openai_model: str
    ollama_base_url: str
    ollama_model: str
    ollama_timeout_seconds: int
    ollama_keep_alive: str
    ollama_unload_after_task: bool
    ollama_num_ctx: int
    ollama_num_predict: int
    question_model: str
    intent_router_model: str
    compare_models: list[str]
    database_path: Path
    log_file: Path
    response_log_file: Path
    telegram_download_limit_mb: int
    transcribe_voice: bool
    whisper_model: str
    whisper_device: str
    whisper_compute_type: str
    whisper_language: str
    max_voice_seconds: int
    voice_download_dir: Path
    transcription_format_enabled: bool
    transcription_format_provider: str
    transcription_format_model: str
    transcription_format_num_ctx: int
    transcription_format_num_predict: int
    max_transcription_format_chars: int
    image_recognition_model: str
    image_recognition_num_ctx: int
    max_image_size_mb: int
    image_download_dir: Path
    meme_enabled: bool
    meme_model: str
    meme_output_dir: Path
    meme_font_path: Path | None
    meme_max_image_size_mb: int
    meme_num_predict: int
    video_recognition_model: str
    video_recognition_num_ctx: int
    video_recognition_num_predict: int
    max_video_size_mb: int
    max_video_seconds: int
    video_download_dir: Path
    video_frame_dir: Path
    video_frame_count: int
    video_frame_max_width: int
    video_transcribe_audio: bool
    max_message_chars: int
    max_transcription_chars: int
    max_summary_input_chars: int
    chunk_chars: int
    default_summary_period: str
    memory_enabled: bool
    memory_recent_period: str
    memory_chunk_chars: int
    memory_max_blocks: int
    memory_search_limit: int
    wiki_search_enabled: bool
    wiki_language: str
    wiki_timeout_seconds: int
    wiki_max_results: int
    wiki_user_agent: str
    autonomous_jokes_enabled: bool
    autonomous_jokes_shadow_mode: bool
    autonomous_jokes_block_messages: int
    autonomous_jokes_partial_min_messages: int
    autonomous_jokes_max_block_age: timedelta
    autonomous_jokes_initial_lookback: timedelta
    autonomous_jokes_startup_grace_seconds: int
    autonomous_jokes_poll_seconds: int
    autonomous_jokes_lease_seconds: int
    autonomous_joke_judge_model: str
    autonomous_joke_announce: bool
    bot_auto_casino_enabled: bool
    bot_auto_casino_chance: float
    tts_enabled: bool = False
    tts_provider: str = "cosyvoice3"
    tts_default_voice: str = "anubarak"
    tts_local_voices_dir: Path = Path("voices/local")
    tts_output_dir: Path = Path("data/tts")
    tts_python_path: Path = Path(".venv-cosyvoice3/bin/python")
    tts_cosyvoice_upstream_dir: Path = Path("tts/cosyvoice3/upstream")
    tts_model_dir: Path = Path("tts/cosyvoice3/models/Fun-CosyVoice3-0.5B-2512")
    tts_max_text_chars: int = 2000
    tts_max_audio_seconds: int = 180
    tts_timeout_seconds: int = 180
    tts_encoding_timeout_seconds: int = 60
    tts_upload_timeout_seconds: int = 60
    profile_model: str = ""
    profile_batch_chars: int = 2000
    profile_batch_messages: int = 8
    profile_num_predict: int = 256
    profile_timeout_seconds: int = 60
    profile_refresh_interval_seconds: int = 120
    autonomous_joke_announcement_max_age: timedelta = timedelta(hours=24)
    autonomous_joke_announce_backlog: bool = False
    autonomous_joke_announcement_min_interval: timedelta = timedelta(hours=12)
    autonomous_jokes_run_interval: timedelta = timedelta(hours=6)
    autonomous_jokes_max_jobs_per_run: int = 4
    autonomous_jokes_session_max_calls: int = 8
    autonomous_jokes_session_max_seconds: int = 120
    autonomous_jokes_max_validation_failures: int = 3
    joke_max_source_age: timedelta = DEFAULT_JOKE_MAX_SOURCE_AGE
    whisper_local_files_only: bool = True
    tracing_enabled: bool = False
    tracing_backend: str = "opik"
    tracing_project_name: str = "telegram-summary-bot"
    tracing_capture_content: bool = False
    tracing_api_key: str = field(default="", repr=False)
    tracing_workspace: str = ""
    tracing_endpoint: str = ""
    work_reports_enabled: bool = False
    work_report_chat_ids: set[int] = field(default_factory=set)
    work_report_chat_start_message_ids: dict[int, int] = field(default_factory=dict)
    work_report_min_messages: int = 200
    work_report_chat_min_messages: dict[int, int] = field(default_factory=dict)
    work_report_hour: int = 18
    work_report_timezone: str = "UTC"
    work_report_output_dir: Path = Path("data/work_reports")
    work_report_provider: str = "ollama"
    work_report_model: str = ""
    work_report_chunk_chars: int = 18000
    work_report_max_messages: int = 5000
    work_report_messages_per_document: int = 500
    work_report_timeout_seconds: int = 1800
    work_report_max_output_tokens: int = 32768
    opencode_go_api_key: str = field(default="", repr=False)
    opencode_go_base_url: str = "https://opencode.ai/inference/go/openai/v1"
    opencode_go_model: str = "glm-5.3-flash"
    work_tasks_enabled: bool = False
    work_task_chat_ids: set[int] = field(default_factory=set)
    work_task_output_dir: Path = Path("data/work_tasks")
    profanity_chat_ids: set[int] = field(default_factory=set)
    informal_reply_chat_ids: set[int] = field(default_factory=set)

    @property
    def resolved_llm_provider(self) -> str:
        if self.llm_provider != "auto":
            return self.llm_provider
        return "openai" if self.openai_api_key else "ollama"


def load_settings() -> Settings:
    load_dotenv()

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required")

    provider = os.getenv("LLM_PROVIDER", "auto").strip().lower()
    if provider not in {"auto", "openai", "ollama"}:
        raise RuntimeError("LLM_PROVIDER must be one of: auto, openai, ollama")
    transcription_format_provider = os.getenv("TRANSCRIPTION_FORMAT_PROVIDER", "ollama").strip().lower()
    if transcription_format_provider not in {"openai", "ollama"}:
        raise RuntimeError("TRANSCRIPTION_FORMAT_PROVIDER must be one of: openai, ollama")

    block_messages = int(os.getenv("AUTONOMOUS_JOKES_BLOCK_MESSAGES", "50"))
    partial_min = int(os.getenv("AUTONOMOUS_JOKES_PARTIAL_MIN_MESSAGES", "5"))
    lease_seconds = int(os.getenv("AUTONOMOUS_JOKES_LEASE_SECONDS", "900"))
    if block_messages <= 0 or not 1 <= partial_min <= block_messages:
        raise RuntimeError("autonomous joke block settings are invalid")
    if lease_seconds <= 180:
        raise RuntimeError("AUTONOMOUS_JOKES_LEASE_SECONDS must exceed selector timeout plus 60 seconds")
    startup_grace_seconds = int(os.getenv("AUTONOMOUS_JOKES_STARTUP_GRACE_SECONDS", "60"))
    poll_seconds = int(os.getenv("AUTONOMOUS_JOKES_POLL_SECONDS", "30"))
    if startup_grace_seconds <= 0 or poll_seconds <= 0:
        raise RuntimeError("autonomous joke startup grace and poll interval must be positive")
    joke_limits = {
        name: int(os.getenv(name, str(default))) for name, default in (
            ("AUTONOMOUS_JOKES_MAX_JOBS_PER_RUN", 4),
            ("AUTONOMOUS_JOKES_SESSION_MAX_CALLS", 8),
            ("AUTONOMOUS_JOKES_SESSION_MAX_SECONDS", 120),
            ("AUTONOMOUS_JOKES_MAX_VALIDATION_FAILURES", 3),
        )
    }
    for name, value in joke_limits.items():
        if value <= 0:
            raise RuntimeError(f"{name} must be positive")
    chance = float(os.getenv("BOT_AUTO_CASINO_CHANCE", "0.25"))
    if not math.isfinite(chance) or not 0 <= chance <= 1:
        raise RuntimeError("BOT_AUTO_CASINO_CHANCE must be a finite number from 0 through 1")

    report_provider = os.getenv("WORK_REPORT_PROVIDER", "ollama").strip().lower()
    if report_provider not in {"openai", "ollama", "opencode_go"}:
        raise RuntimeError("WORK_REPORT_PROVIDER must be openai, ollama, or opencode_go")
    report_limits = {name: int(os.getenv(name, str(default))) for name, default in (
        ("WORK_REPORT_MIN_MESSAGES", 200), ("WORK_REPORT_CHUNK_CHARS", 18000),
        ("WORK_REPORT_MAX_MESSAGES", 5000), ("WORK_REPORT_TIMEOUT_SECONDS", 1800),
        ("WORK_REPORT_MAX_OUTPUT_TOKENS", 32768),
        ("WORK_REPORT_MESSAGES_PER_DOCUMENT", 500),
    )}
    if any(value <= 0 for value in report_limits.values()):
        raise RuntimeError("WORK_REPORT limits must be positive")
    if report_limits["WORK_REPORT_CHUNK_CHARS"] < 1000:
        raise RuntimeError("WORK_REPORT_CHUNK_CHARS must be at least 1000")
    report_hour = int(os.getenv("WORK_REPORT_HOUR", "18"))
    if not 0 <= report_hour <= 23:
        raise RuntimeError("WORK_REPORT_HOUR must be between 0 and 23")
    report_timezone = os.getenv("WORK_REPORT_TIMEZONE", "UTC").strip()
    ZoneInfo(report_timezone)
    try:
        overrides = json.loads(os.getenv("WORK_REPORT_CHAT_MIN_MESSAGES", "{}"))
        if not isinstance(overrides, dict) or any(type(v) is not int for v in overrides.values()):
            raise ValueError("expected an object with integer thresholds")
        report_overrides = {int(k): v for k, v in overrides.items()}
    except (ValueError, TypeError) as exc:
        raise RuntimeError("WORK_REPORT_CHAT_MIN_MESSAGES must be a JSON chat-id/threshold object") from exc
    if any(not 1 <= value <= report_limits["WORK_REPORT_MAX_MESSAGES"] for value in
           [report_limits["WORK_REPORT_MIN_MESSAGES"], *report_overrides.values()]):
        raise RuntimeError("Work report thresholds must be between 1 and WORK_REPORT_MAX_MESSAGES")
    try:
        starts = json.loads(os.getenv("WORK_REPORT_CHAT_START_MESSAGE_IDS", "{}"))
        if not isinstance(starts, dict) or any(
            type(value) is not int or not 1 <= value <= 9223372036854775807
            for value in starts.values()
        ):
            raise ValueError("expected positive SQLite integer message IDs")
        report_starts = {int(chat_id): value for chat_id, value in starts.items()}
    except (ValueError, TypeError) as exc:
        raise RuntimeError("WORK_REPORT_CHAT_START_MESSAGE_IDS must be a JSON chat-id/positive-message-id object") from exc

    return Settings(
        work_reports_enabled=_bool(os.getenv("WORK_REPORTS_ENABLED", "false")),
        work_tasks_enabled=_bool(os.getenv("WORK_TASKS_ENABLED", "false")),
        work_task_chat_ids=_csv_ints(os.getenv("WORK_TASK_CHAT_IDS", "")),
        work_task_output_dir=Path(os.getenv("WORK_TASK_OUTPUT_DIR", "data/work_tasks")),
        work_report_chat_ids=_csv_ints(os.getenv("WORK_REPORT_CHAT_IDS", "")),
        work_report_chat_start_message_ids=report_starts,
        work_report_min_messages=report_limits["WORK_REPORT_MIN_MESSAGES"],
        work_report_chat_min_messages=report_overrides,
        work_report_hour=report_hour,
        work_report_timezone=report_timezone,
        work_report_output_dir=Path(os.getenv("WORK_REPORT_OUTPUT_DIR", "data/work_reports")),
        work_report_provider=report_provider,
        work_report_model=os.getenv("WORK_REPORT_MODEL", "").strip(),
        work_report_chunk_chars=report_limits["WORK_REPORT_CHUNK_CHARS"],
        work_report_max_messages=report_limits["WORK_REPORT_MAX_MESSAGES"],
        work_report_messages_per_document=report_limits["WORK_REPORT_MESSAGES_PER_DOCUMENT"],
        work_report_timeout_seconds=report_limits["WORK_REPORT_TIMEOUT_SECONDS"],
        work_report_max_output_tokens=report_limits["WORK_REPORT_MAX_OUTPUT_TOKENS"],
        opencode_go_api_key=os.getenv("OPENCODE_GO_API_KEY", "").strip(),
        opencode_go_base_url=os.getenv("OPENCODE_GO_BASE_URL", "https://opencode.ai/inference/go/openai/v1").strip().rstrip("/"),
        opencode_go_model=os.getenv("OPENCODE_GO_MODEL", "glm-5.3-flash").strip(),
        telegram_bot_token=token,
        allowed_chat_ids=_csv_ints(os.getenv("ALLOWED_CHAT_IDS", "")),
        profanity_chat_ids=_csv_ints(os.getenv("PROFANITY_CHAT_IDS", "")),
        joke_awards_disabled_chat_ids=_csv_ints(os.getenv("JOKE_AWARDS_DISABLED_CHAT_IDS", "")),
        casino_disabled_chat_ids=_csv_ints(os.getenv("CASINO_DISABLED_CHAT_IDS", "")),
        llm_provider=provider,
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_base_url=os.getenv("OPENAI_BASE_URL", "").strip().rstrip("/"),
        openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip(),
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").strip().rstrip("/"),
        ollama_model=os.getenv("OLLAMA_MODEL", "llama3.1:8b").strip(),
        ollama_timeout_seconds=int(os.getenv("OLLAMA_TIMEOUT_SECONDS", "1800")),
        ollama_keep_alive=os.getenv("OLLAMA_KEEP_ALIVE", "30m").strip(),
        ollama_unload_after_task=_bool(os.getenv("OLLAMA_UNLOAD_AFTER_TASK", "true")),
        ollama_num_ctx=int(os.getenv("OLLAMA_NUM_CTX", "32768")),
        ollama_num_predict=int(os.getenv("OLLAMA_NUM_PREDICT", "800")),
        question_model=os.getenv("QUESTION_MODEL", "").strip(),
        informal_reply_chat_ids=_csv_ints(os.getenv("INFORMAL_REPLY_CHAT_IDS", "")),
        intent_router_model=os.getenv("INTENT_ROUTER_MODEL", "").strip(),
        compare_models=_csv_strings(os.getenv("COMPARE_MODELS", "")),
        database_path=Path(os.getenv("DATABASE_PATH", "data/messages.sqlite3")),
        log_file=Path(os.getenv("LOG_FILE", "data/bot.log")),
        response_log_file=Path(os.getenv("RESPONSE_LOG_FILE", "data/responses.log")),
        telegram_download_limit_mb=int(os.getenv("TELEGRAM_DOWNLOAD_LIMIT_MB", "0")),
        transcribe_voice=_bool(os.getenv("TRANSCRIBE_VOICE", "false")),
        whisper_model=os.getenv("WHISPER_MODEL", "large-v3").strip(),
        whisper_device=os.getenv("WHISPER_DEVICE", "cpu").strip(),
        whisper_compute_type=os.getenv("WHISPER_COMPUTE_TYPE", "int8").strip(),
        whisper_language=os.getenv("WHISPER_LANGUAGE", "").strip(),
        max_voice_seconds=int(os.getenv("MAX_VOICE_SECONDS", "600")),
        voice_download_dir=Path(os.getenv("VOICE_DOWNLOAD_DIR", "data/voice")),
        transcription_format_enabled=_bool(os.getenv("TRANSCRIPTION_FORMAT_ENABLED", "true")),
        transcription_format_provider=transcription_format_provider,
        transcription_format_model=os.getenv(
            "TRANSCRIPTION_FORMAT_MODEL",
            os.getenv("VIDEO_RECOGNITION_MODEL", "qwen2.5vl:7b"),
        ).strip(),
        transcription_format_num_ctx=int(os.getenv("TRANSCRIPTION_FORMAT_NUM_CTX", "32768")),
        transcription_format_num_predict=int(os.getenv("TRANSCRIPTION_FORMAT_NUM_PREDICT", "4096")),
        max_transcription_format_chars=int(os.getenv("MAX_TRANSCRIPTION_FORMAT_CHARS", "12000")),
        image_recognition_model=os.getenv("IMAGE_RECOGNITION_MODEL", "qwen2.5vl:7b").strip(),
        image_recognition_num_ctx=int(os.getenv("IMAGE_RECOGNITION_NUM_CTX", "32768")),
        max_image_size_mb=int(os.getenv("MAX_IMAGE_SIZE_MB", "20")),
        image_download_dir=Path(os.getenv("IMAGE_DOWNLOAD_DIR", "data/images")),
        meme_enabled=_bool(os.getenv("MEME_ENABLED", "true"), default=True),
        meme_model=os.getenv("MEME_MODEL", "").strip(),
        meme_output_dir=Path(os.getenv("MEME_OUTPUT_DIR", "data/memes")),
        meme_font_path=(
            Path(font_path)
            if (font_path := os.getenv("MEME_FONT_PATH", "").strip())
            else None
        ),
        meme_max_image_size_mb=int(
            os.getenv("MEME_MAX_IMAGE_SIZE_MB", os.getenv("MAX_IMAGE_SIZE_MB", "20"))
        ),
        meme_num_predict=int(os.getenv("MEME_NUM_PREDICT", "160")),
        video_recognition_model=os.getenv("VIDEO_RECOGNITION_MODEL", "qwen2.5vl:7b").strip(),
        video_recognition_num_ctx=int(os.getenv("VIDEO_RECOGNITION_NUM_CTX", "32768")),
        video_recognition_num_predict=int(os.getenv("VIDEO_RECOGNITION_NUM_PREDICT", "800")),
        max_video_size_mb=int(os.getenv("MAX_VIDEO_SIZE_MB", "50")),
        max_video_seconds=int(os.getenv("MAX_VIDEO_SECONDS", "120")),
        video_download_dir=Path(os.getenv("VIDEO_DOWNLOAD_DIR", "data/video")),
        video_frame_dir=Path(os.getenv("VIDEO_FRAME_DIR", "data/video_frames")),
        video_frame_count=int(os.getenv("VIDEO_FRAME_COUNT", "8")),
        video_frame_max_width=int(os.getenv("VIDEO_FRAME_MAX_WIDTH", "960")),
        video_transcribe_audio=_bool(os.getenv("VIDEO_TRANSCRIBE_AUDIO", "false")),
        max_message_chars=int(os.getenv("MAX_MESSAGE_CHARS", "4000")),
        max_transcription_chars=int(os.getenv("MAX_TRANSCRIPTION_CHARS", "50000")),
        max_summary_input_chars=int(os.getenv("MAX_SUMMARY_INPUT_CHARS", "120000")),
        chunk_chars=int(os.getenv("CHUNK_CHARS", "18000")),
        default_summary_period=os.getenv("DEFAULT_SUMMARY_PERIOD", "24h").strip(),
        memory_enabled=_bool(os.getenv("MEMORY_ENABLED", "true")),
        memory_recent_period=os.getenv("MEMORY_RECENT_PERIOD", "24h").strip(),
        memory_chunk_chars=int(os.getenv("MEMORY_CHUNK_CHARS", "18000")),
        memory_max_blocks=int(os.getenv("MEMORY_MAX_BLOCKS", "200")),
        memory_search_limit=int(os.getenv("MEMORY_SEARCH_LIMIT", "8")),
        wiki_search_enabled=_bool(os.getenv("WIKI_SEARCH_ENABLED", "true"), default=True),
        wiki_language=os.getenv("WIKI_LANGUAGE", "ru").strip() or "ru",
        wiki_timeout_seconds=int(os.getenv("WIKI_TIMEOUT_SECONDS", "20")),
        wiki_max_results=max(1, int(os.getenv("WIKI_MAX_RESULTS", "3"))),
        wiki_user_agent=(
            os.getenv("WIKI_USER_AGENT", DEFAULT_WIKI_USER_AGENT).strip()
            or DEFAULT_WIKI_USER_AGENT
        ),
        # Legacy names remain readable for existing development environments.
        # Only an explicit environment key counts; SDK home configuration cannot enable tracing.
        tracing_enabled=_bool(os.getenv("TRACING_ENABLED", os.getenv("OPIK_ENABLED", "false"))),
        tracing_backend=os.getenv("TRACING_BACKEND", "opik").strip(),
        tracing_project_name=os.getenv("TRACING_PROJECT_NAME", os.getenv("OPIK_PROJECT_NAME", "telegram-summary-bot")).strip(),
        tracing_capture_content=_bool(os.getenv("TRACING_CAPTURE_CONTENT", os.getenv("OPIK_CAPTURE_CONTENT", "false"))),
        tracing_api_key=os.getenv("TRACING_API_KEY", os.getenv("OPIK_API_KEY", "")).strip(),
        tracing_workspace=os.getenv("TRACING_WORKSPACE", os.getenv("OPIK_WORKSPACE", "")).strip(),
        tracing_endpoint=os.getenv("TRACING_ENDPOINT", os.getenv("OPIK_URL_OVERRIDE", "")).strip().rstrip("/"),
        whisper_local_files_only=_bool(os.getenv("WHISPER_LOCAL_FILES_ONLY", "true"), default=True),
        autonomous_jokes_enabled=_bool(os.getenv("AUTONOMOUS_JOKES_ENABLED", "false")),
        autonomous_jokes_shadow_mode=_bool(os.getenv("AUTONOMOUS_JOKES_SHADOW_MODE", "true"), default=True),
        autonomous_jokes_block_messages=block_messages,
        autonomous_jokes_partial_min_messages=partial_min,
        autonomous_jokes_max_block_age=_duration(
            os.getenv("AUTONOMOUS_JOKES_MAX_BLOCK_AGE", "24h"), name="AUTONOMOUS_JOKES_MAX_BLOCK_AGE"
        ),
        autonomous_jokes_initial_lookback=_duration(
            os.getenv("AUTONOMOUS_JOKES_INITIAL_LOOKBACK", "7d"), name="AUTONOMOUS_JOKES_INITIAL_LOOKBACK"
        ),
        autonomous_jokes_startup_grace_seconds=startup_grace_seconds,
        autonomous_jokes_poll_seconds=poll_seconds,
        autonomous_jokes_lease_seconds=lease_seconds,
        autonomous_joke_judge_model=os.getenv("AUTONOMOUS_JOKE_JUDGE_MODEL", "").strip(),
        autonomous_joke_announce=_bool(os.getenv("AUTONOMOUS_JOKE_ANNOUNCE", "true"), default=True),
        autonomous_jokes_run_interval=_duration(
            os.getenv("AUTONOMOUS_JOKES_RUN_INTERVAL", "6h"), name="AUTONOMOUS_JOKES_RUN_INTERVAL",
        ),
        autonomous_jokes_max_jobs_per_run=joke_limits["AUTONOMOUS_JOKES_MAX_JOBS_PER_RUN"],
        autonomous_jokes_session_max_calls=joke_limits["AUTONOMOUS_JOKES_SESSION_MAX_CALLS"],
        autonomous_jokes_session_max_seconds=joke_limits["AUTONOMOUS_JOKES_SESSION_MAX_SECONDS"],
        autonomous_jokes_max_validation_failures=joke_limits["AUTONOMOUS_JOKES_MAX_VALIDATION_FAILURES"],
        joke_max_source_age=_duration(os.getenv("JOKE_MAX_SOURCE_AGE", "48h"), name="JOKE_MAX_SOURCE_AGE"),
        bot_auto_casino_enabled=_bool(os.getenv("BOT_AUTO_CASINO_ENABLED", "true"), default=True),
        bot_auto_casino_chance=chance,
        tts_enabled=_bool(os.getenv("TTS_ENABLED", "false")),
        tts_provider=os.getenv("TTS_PROVIDER", "cosyvoice3").strip(),
        tts_default_voice=os.getenv("TTS_DEFAULT_VOICE", "anubarak").strip(),
        tts_local_voices_dir=Path(os.getenv("TTS_LOCAL_VOICES_DIR", "voices/local")).resolve(),
        tts_output_dir=Path(os.getenv("TTS_OUTPUT_DIR", "data/tts")).resolve(),
        tts_python_path=Path(os.getenv("TTS_PYTHON_PATH", ".venv-cosyvoice3/bin/python")).absolute(),
        tts_cosyvoice_upstream_dir=Path(os.getenv("TTS_COSYVOICE_UPSTREAM_DIR", "tts/cosyvoice3/upstream")).resolve(),
        tts_model_dir=Path(os.getenv("TTS_MODEL_DIR", "tts/cosyvoice3/models/Fun-CosyVoice3-0.5B-2512")).resolve(),
        tts_max_text_chars=_tts_int("TTS_MAX_TEXT_CHARS", 2000),
        tts_max_audio_seconds=_tts_int("TTS_MAX_AUDIO_SECONDS", 180),
        tts_timeout_seconds=_tts_int("TTS_TIMEOUT_SECONDS", 180),
        tts_encoding_timeout_seconds=_tts_int("TTS_ENCODING_TIMEOUT_SECONDS", 60),
        tts_upload_timeout_seconds=_tts_int("TTS_UPLOAD_TIMEOUT_SECONDS", 60),
        profile_model=os.getenv("PROFILE_MODEL", "").strip(),
        profile_batch_chars=max(512, int(os.getenv("PROFILE_BATCH_CHARS", "2000"))),
        profile_batch_messages=max(1, int(os.getenv("PROFILE_BATCH_MESSAGES", "8"))),
        profile_num_predict=max(128, int(os.getenv("PROFILE_NUM_PREDICT", "256"))),
        profile_timeout_seconds=max(1, int(os.getenv("PROFILE_TIMEOUT_SECONDS", "60"))),
        profile_refresh_interval_seconds=max(1, int(os.getenv("PROFILE_REFRESH_INTERVAL_SECONDS", "120"))),
        autonomous_joke_announcement_max_age=_duration(
            os.getenv("AUTONOMOUS_JOKE_ANNOUNCEMENT_MAX_AGE", "24h"),
            name="AUTONOMOUS_JOKE_ANNOUNCEMENT_MAX_AGE",
        ),
        autonomous_joke_announce_backlog=_bool(os.getenv("AUTONOMOUS_JOKE_ANNOUNCE_BACKLOG", "false")),
        autonomous_joke_announcement_min_interval=_duration(
            os.getenv("AUTONOMOUS_JOKE_ANNOUNCEMENT_MIN_INTERVAL", "12h"),
            name="AUTONOMOUS_JOKE_ANNOUNCEMENT_MIN_INTERVAL",
        ),
    )
