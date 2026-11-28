from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_env_file(path: Path) -> None:
    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return int(value)


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return float(value)


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_https_url(name: str) -> str | None:
    """Return an https URL with a trailing slash, or None when unset/invalid."""
    value = os.getenv(name, "").strip()
    if not value.lower().startswith("https://"):
        return None
    return value if value.endswith("/") else value + "/"


def _env_list(name: str) -> tuple[str, ...]:
    value = os.getenv(name, "")
    return tuple(part.strip().lower() for part in value.split(",") if part.strip())


def _env_int_tuple(name: str) -> tuple[int, ...]:
    values: list[int] = []
    for item in os.getenv(name, "").split(","):
        item = item.strip()
        if item:
            values.append(int(item))
    return tuple(values)


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str | None
    database_path: Path
    log_level: str
    admin_user_ids: tuple[int, ...]
    admin_notify_user_ids: tuple[int, ...]
    allowed_chat_ids: tuple[int, ...]
    require_allowed_chat: bool
    whitelist_domains: tuple[str, ...]
    whitelisted_user_ids: tuple[int, ...]

    vote_min_confirmations: int
    vote_timeout_seconds: int
    vote_sweep_interval_seconds: int
    vote_expired_message_ttl_seconds: int

    low_reputation_threshold: float
    high_reputation_threshold: float
    reputation_ban_threshold: float
    default_reputation: float
    spam_reputation_penalty: float
    ham_reputation_reward: float
    normal_message_reputation_reward: float

    repeat_window_seconds: int
    repeat_min_distinct_senders: int

    fingerprint_review_weight: float
    fingerprint_ban_weight: float
    llm_fingerprint_initial_weight: float
    vote_confirmed_fingerprint_weight: float
    fingerprint_false_positive_penalty: float
    fingerprint_hit_weight_increment: float
    fingerprint_hit_weight_cap: float
    llm_review_threshold: float
    llm_ban_threshold: float
    newapi_base_url: str | None
    newapi_api_key: str | None
    newapi_model: str
    newapi_timeout_seconds: float
    newapi_temperature: float
    newapi_max_tokens: int

    preview_punctuation_confidence: float
    new_user_link_confidence: float

    og_fetch_enabled: bool
    og_short_text_max_chars: int
    og_fetch_timeout_seconds: float
    og_fetch_max_bytes: int
    og_fetch_max_text_chars: int
    og_fetch_max_redirects: int

    profile_bio_fetch_enabled: bool
    profile_bio_cache_ttl_seconds: int

    long_message_llm_min_chars: int = 500
    new_user_observation_hours: int = 72
    trusted_normal_message_min_count: int = 30
    reputation_credit_min_chars: int = 5
    reputation_credit_daily_limit: int = 10
    fingerprint_audit_enabled: bool = True
    fingerprint_audit_interval_hours: int = 24
    fingerprint_audit_max_per_run: int = 1000
    fingerprint_audit_batch_size: int = 10
    fingerprint_review_user_id: int = 5439265612

    # Telegram Mini App for fingerprint review (embedded HTTP server, off by default).
    webui_enabled: bool = False
    webui_host: str = "127.0.0.1"
    webui_port: int = 8088
    webui_public_url: str | None = None
    webui_init_data_max_age_seconds: int = 600
    webui_session_ttl_seconds: int = 1800
    webui_menu_button: bool = True

    jev_mode: str = "off"
    jev_api_key: str | None = field(default=None, repr=False)
    jev_model: str = "jev-1.13.0"
    jev_proxy_url: str | None = None
    jev_timeout_seconds: float = 3.0
    jev_chat_ids: tuple[int, ...] = ()
    jev_sample_rate: float = 0.1
    jev_max_concurrent: int = 2
    jev_max_calls_per_day: int = 200
    jev_retention_days: int = 7
    jev_observe_local_bypass: bool = False
    jev_observation_path: Path = Path("data/jev-observations.db")
    label_set_path: Path = Path("data/label-set.db")

    recent_context_retention_seconds: int = 86_400
    recent_context_max_messages: int = 6
    recent_context_candidate_limit: int = 24
    recent_context_max_chars: int = 800
    recruitment_repeat_window_seconds: int = 21_600
    recruitment_repeat_min_messages: int = 3
    vision_mode: str = "off"
    vision_chat_ids: tuple[int, ...] = ()
    vision_observation_path: Path = Path("data/vision-observations.db")
    vision_proxy_url: str | None = None
    vision_font_path: str | None = None
    vision_timeout_seconds: float = 60.0
    vision_queue_size: int = 8
    vision_max_concurrent: int = 2
    vision_max_calls_per_day: int = 50
    vision_max_assets: int = 32
    vision_max_images: int = 12
    vision_max_frames: int = 4
    vision_max_download_bytes: int = 4 * 1024 * 1024
    vision_profile_ttl_seconds: int = 300
    vision_retention_days: int = 7

    @property
    def has_newapi(self) -> bool:
        return bool(self.newapi_base_url and self.newapi_api_key and self.newapi_model)

    @property
    def notify_user_ids(self) -> tuple[int, ...]:
        return self.admin_notify_user_ids or self.admin_user_ids

    @classmethod
    def from_env(cls, env_file: Path | str = ".env") -> "Settings":
        _load_env_file(Path(env_file))
        return cls(
            bot_token=os.getenv("TELEGRAM_BOT_TOKEN") or None,
            database_path=Path(os.getenv("DATABASE_PATH", "data/bot.db")),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            admin_user_ids=_env_int_tuple("ADMIN_USER_IDS"),
            admin_notify_user_ids=_env_int_tuple("ADMIN_NOTIFY_USER_IDS"),
            allowed_chat_ids=_env_int_tuple("ALLOWED_CHAT_IDS"),
            require_allowed_chat=_env_bool("REQUIRE_ALLOWED_CHAT", True),
            whitelist_domains=_env_list("WHITELIST_DOMAINS"),
            whitelisted_user_ids=_env_int_tuple("WHITELISTED_USER_IDS"),
            vote_min_confirmations=_env_int("VOTE_MIN_CONFIRMATIONS", 3),
            vote_timeout_seconds=_env_int("VOTE_TIMEOUT_SECONDS", 86400),
            vote_sweep_interval_seconds=_env_int("VOTE_SWEEP_INTERVAL_SECONDS", 60),
            vote_expired_message_ttl_seconds=_env_int(
                "VOTE_EXPIRED_MESSAGE_TTL_SECONDS", 21600
            ),
            low_reputation_threshold=_env_float("LOW_REPUTATION_THRESHOLD", 35),
            high_reputation_threshold=_env_float("HIGH_REPUTATION_THRESHOLD", 80),
            reputation_ban_threshold=_env_float("REPUTATION_BAN_THRESHOLD", 20),
            default_reputation=_env_float("DEFAULT_REPUTATION", 50),
            spam_reputation_penalty=_env_float("SPAM_REPUTATION_PENALTY", 35),
            ham_reputation_reward=_env_float("HAM_REPUTATION_REWARD", 8),
            normal_message_reputation_reward=_env_float(
                "NORMAL_MESSAGE_REPUTATION_REWARD", 2
            ),
            repeat_window_seconds=_env_int("REPEAT_WINDOW_SECONDS", 300),
            repeat_min_distinct_senders=_env_int("REPEAT_MIN_DISTINCT_SENDERS", 3),
            recruitment_repeat_window_seconds=_env_int("RECRUITMENT_REPEAT_WINDOW_SECONDS", 21_600),
            recruitment_repeat_min_messages=_env_int("RECRUITMENT_REPEAT_MIN_MESSAGES", 3),
            fingerprint_review_weight=_env_float("FINGERPRINT_REVIEW_WEIGHT", 40),
            fingerprint_ban_weight=_env_float("FINGERPRINT_BAN_WEIGHT", 85),
            llm_fingerprint_initial_weight=_env_float("LLM_FINGERPRINT_INITIAL_WEIGHT", 50),
            vote_confirmed_fingerprint_weight=_env_float("VOTE_CONFIRMED_FINGERPRINT_WEIGHT", 85),
            fingerprint_false_positive_penalty=_env_float("FINGERPRINT_FALSE_POSITIVE_PENALTY", 30),
            fingerprint_hit_weight_increment=_env_float("FINGERPRINT_HIT_WEIGHT_INCREMENT", 5),
            fingerprint_hit_weight_cap=_env_float("FINGERPRINT_HIT_WEIGHT_CAP", 80),
            llm_review_threshold=_env_float("LLM_REVIEW_THRESHOLD", 0.70),
            llm_ban_threshold=_env_float("LLM_BAN_THRESHOLD", 0.85),
            newapi_base_url=os.getenv("NEWAPI_BASE_URLS") or os.getenv("NEWAPI_BASE_URL") or None,
            newapi_api_key=os.getenv("NEWAPI_API_KEYS") or os.getenv("NEWAPI_API_KEY") or None,
            newapi_model=os.getenv("NEWAPI_MODELS") or os.getenv("NEWAPI_MODEL", "gpt-5.4"),
            newapi_timeout_seconds=_env_float("NEWAPI_TIMEOUT_SECONDS", 8),
            newapi_temperature=_env_float("NEWAPI_TEMPERATURE", 0),
            newapi_max_tokens=_env_int("NEWAPI_MAX_TOKENS", 600),
            preview_punctuation_confidence=_env_float("PREVIEW_PUNCTUATION_CONFIDENCE", 0.82),
            new_user_link_confidence=_env_float("NEW_USER_LINK_CONFIDENCE", 0.72),
            og_fetch_enabled=_env_bool("OG_FETCH_ENABLED", True),
            og_short_text_max_chars=_env_int("OG_SHORT_TEXT_MAX_CHARS", 8),
            og_fetch_timeout_seconds=_env_float("OG_FETCH_TIMEOUT_SECONDS", 3),
            og_fetch_max_bytes=_env_int("OG_FETCH_MAX_BYTES", 65_536),
            og_fetch_max_text_chars=_env_int("OG_FETCH_MAX_TEXT_CHARS", 1200),
            og_fetch_max_redirects=_env_int("OG_FETCH_MAX_REDIRECTS", 3),
            profile_bio_fetch_enabled=_env_bool("PROFILE_BIO_FETCH_ENABLED", True),
            profile_bio_cache_ttl_seconds=_env_int("PROFILE_BIO_CACHE_TTL_SECONDS", 604_800),
            long_message_llm_min_chars=_env_int("LONG_MESSAGE_LLM_MIN_CHARS", 500),
            new_user_observation_hours=_env_int("NEW_USER_OBSERVATION_HOURS", 72),
            trusted_normal_message_min_count=_env_int("TRUSTED_NORMAL_MESSAGE_MIN_COUNT", 30),
            reputation_credit_min_chars=_env_int("REPUTATION_CREDIT_MIN_CHARS", 5),
            reputation_credit_daily_limit=_env_int("REPUTATION_CREDIT_DAILY_LIMIT", 10),
            fingerprint_audit_enabled=_env_bool("FINGERPRINT_AUDIT_ENABLED", True),
            fingerprint_audit_interval_hours=_env_int("FINGERPRINT_AUDIT_INTERVAL_HOURS", 24),
            fingerprint_audit_max_per_run=_env_int("FINGERPRINT_AUDIT_MAX_PER_RUN", 1000),
            fingerprint_audit_batch_size=_env_int("FINGERPRINT_AUDIT_BATCH_SIZE", 10),
            fingerprint_review_user_id=_env_int("FINGERPRINT_REVIEW_USER_ID", 5439265612),
            webui_enabled=_env_bool("WEBUI_ENABLED", False),
            webui_host=os.getenv("WEBUI_HOST", "127.0.0.1").strip() or "127.0.0.1",
            webui_port=_env_int("WEBUI_PORT", 8088),
            webui_public_url=_env_https_url("WEBUI_PUBLIC_URL"),
            webui_init_data_max_age_seconds=_env_int("WEBUI_INIT_DATA_MAX_AGE_SECONDS", 600),
            webui_session_ttl_seconds=_env_int("WEBUI_SESSION_TTL_SECONDS", 1800),
            webui_menu_button=_env_bool("WEBUI_MENU_BUTTON", True),
            jev_mode=os.getenv("JEV_MODE", "off").strip().lower(),
            jev_api_key=os.getenv("JEV_API_KEY") or os.getenv("TYPESAFE_API_KEY") or None,
            jev_model=os.getenv("JEV_MODEL", "jev-1.13.0"),
            jev_proxy_url=os.getenv("JEV_PROXY_URL") or None,
            jev_timeout_seconds=_env_float("JEV_TIMEOUT_SECONDS", 3.0),
            jev_chat_ids=_env_int_tuple("JEV_CHAT_IDS"),
            jev_sample_rate=_env_float("JEV_SAMPLE_RATE", 0.1),
            jev_max_concurrent=_env_int("JEV_MAX_CONCURRENT", 2),
            jev_max_calls_per_day=_env_int("JEV_MAX_CALLS_PER_DAY", 200),
            jev_retention_days=_env_int("JEV_RETENTION_DAYS", 7),
            jev_observe_local_bypass=_env_bool("JEV_OBSERVE_LOCAL_BYPASS", False),
            jev_observation_path=Path(os.getenv("JEV_OBSERVATION_PATH", "data/jev-observations.db")),
            label_set_path=Path(os.getenv("LABEL_SET_PATH", "data/label-set.db")),
            recent_context_retention_seconds=_env_int(
                "RECENT_CONTEXT_RETENTION_SECONDS", 86_400
            ),
            recent_context_max_messages=_env_int("RECENT_CONTEXT_MAX_MESSAGES", 6),
            recent_context_candidate_limit=_env_int("RECENT_CONTEXT_CANDIDATE_LIMIT", 24),
            recent_context_max_chars=_env_int("RECENT_CONTEXT_MAX_CHARS", 800),
            vision_mode=os.getenv("VISION_MODE", "off").strip().lower(),
            vision_chat_ids=_env_int_tuple("VISION_CHAT_IDS"),
            vision_observation_path=Path(os.getenv("VISION_OBSERVATION_PATH", "data/vision-observations.db")),
            vision_proxy_url=os.getenv("VISION_PROXY_URL") or None,
            vision_font_path=os.getenv("VISION_FONT_PATH") or None,
            vision_timeout_seconds=_env_float("VISION_TIMEOUT_SECONDS", 60),
            vision_queue_size=_env_int("VISION_QUEUE_SIZE", 8),
            vision_max_concurrent=_env_int("VISION_MAX_CONCURRENT", 2),
            vision_max_calls_per_day=_env_int("VISION_MAX_CALLS_PER_DAY", 50),
            vision_max_assets=_env_int("VISION_MAX_ASSETS", 32),
            vision_max_images=_env_int("VISION_MAX_IMAGES", 12),
            vision_max_frames=_env_int("VISION_MAX_FRAMES", 4),
            vision_max_download_bytes=_env_int("VISION_MAX_DOWNLOAD_BYTES", 4 * 1024 * 1024),
            vision_profile_ttl_seconds=_env_int("VISION_PROFILE_TTL_SECONDS", 300),
            vision_retention_days=_env_int("VISION_RETENTION_DAYS", 7),
        )
