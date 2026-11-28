from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .config import Settings
from .fingerprint_store import FingerprintStore
from .webui_store import FingerprintWebStore
from .models import (
    AdminNotification,
    FingerprintRecord,
    LocalDecision,
    MessageFeatures,
    SenderProfile,
    UserContext,
    VoteRecord,
    VoteSession,
    VoteTally,
)


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS user_reputation (
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    reputation_score REAL NOT NULL DEFAULT 50,
    first_seen_at INTEGER NOT NULL,
    last_seen_at INTEGER NOT NULL,
    messages_seen INTEGER NOT NULL DEFAULT 0,
    spam_confirmed INTEGER NOT NULL DEFAULT 0,
    ham_confirmed INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, user_id)
);

CREATE TABLE IF NOT EXISTS user_profiles (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    last_name TEXT,
    language_code TEXT,
    is_bot INTEGER NOT NULL DEFAULT 0,
    is_premium INTEGER,
    bio TEXT,
    bio_fetched_at INTEGER,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS allowed_chats (
    chat_id INTEGER PRIMARY KEY,
    title TEXT,
    added_by_user_id INTEGER,
    added_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS whitelisted_users (
    user_id INTEGER PRIMARY KEY,
    note TEXT,
    added_by_user_id INTEGER,
    added_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS fingerprints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint_type TEXT NOT NULL,
    value TEXT NOT NULL UNIQUE,
    weight REAL NOT NULL DEFAULT 50,
    hit_count INTEGER NOT NULL DEFAULT 0,
    false_positive_count INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'manual',
    last_hit_at INTEGER,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS vote_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    original_message_id INTEGER NOT NULL,
    vote_message_id INTEGER,
    suspect_user_id INTEGER,
    skeleton_hash TEXT,
    content_hash TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    spam_votes INTEGER NOT NULL DEFAULT 0,
    ham_votes INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL,
    detail_text TEXT,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    closed_at INTEGER
);

CREATE TABLE IF NOT EXISTS vote_session_votes (
    session_id INTEGER NOT NULL,
    voter_user_id INTEGER NOT NULL,
    vote TEXT NOT NULL CHECK (vote IN ('spam', 'ham')),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (session_id, voter_user_id),
    FOREIGN KEY (session_id) REFERENCES vote_sessions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS action_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    message_id INTEGER,
    user_id INTEGER,
    action TEXT NOT NULL,
    reason TEXT NOT NULL,
    confidence REAL NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS admin_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vote_session_id INTEGER,
    action_log_id INTEGER,
    notify_user_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    base_text TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS message_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    user_id INTEGER,
    skeleton_hash TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    simhash TEXT NOT NULL,
    link_domains_json TEXT NOT NULL DEFAULT '[]',
    created_at INTEGER NOT NULL
);

-- Short-lived message bodies used only to provide bounded same-user context to
-- the moderation model.  Hashes alone support repeat detection but cannot show
-- the model what the user's earlier messages said.
CREATE TABLE IF NOT EXISTS recent_user_messages (
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    text_snapshot TEXT NOT NULL,
    clean_text TEXT NOT NULL,
    skeleton_hash TEXT NOT NULL,
    simhash TEXT NOT NULL,
    link_domains_json TEXT NOT NULL DEFAULT '[]',
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    PRIMARY KEY (chat_id, message_id)
);

-- Short recruitment candidates only; no message bodies or profile snapshots.
CREATE TABLE IF NOT EXISTS recruitment_repeats (
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    repeat_key TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    PRIMARY KEY (chat_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_recruitment_repeats_key
    ON recruitment_repeats(chat_id, repeat_key, created_at);
CREATE INDEX IF NOT EXISTS idx_recruitment_repeats_expiry ON recruitment_repeats(expires_at);

-- Explicit keywords from verified group activity notices, hashes only.
CREATE TABLE IF NOT EXISTS giveaway_keywords (
    chat_id INTEGER NOT NULL,
    prompt_message_id INTEGER NOT NULL,
    repeat_key TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    PRIMARY KEY (chat_id, prompt_message_id, repeat_key)
);
CREATE INDEX IF NOT EXISTS idx_giveaway_keywords_key ON giveaway_keywords(chat_id, repeat_key);

-- Only messages from new / low-reputation users are retained here.  Telegram's
-- edited_message update contains the new body, not the previous revision, so a
-- short-lived baseline is required to tell an innocent edit from an edit that
-- turns an ordinary message into an advertisement.
CREATE TABLE IF NOT EXISTS edit_watch_messages (
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    text_snapshot TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    PRIMARY KEY (chat_id, message_id)
);

CREATE TABLE IF NOT EXISTS bot_only_messages (
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    caller_user_id INTEGER NOT NULL,
    bot_usernames_json TEXT NOT NULL,
    ad_bot_confirmed INTEGER NOT NULL DEFAULT 0,
    confirmed_bot_username TEXT,
    advertising_bot_message_id INTEGER,
    created_at INTEGER NOT NULL,
    confirmed_at INTEGER,
    PRIMARY KEY (chat_id, message_id)
);

CREATE INDEX IF NOT EXISTS idx_fingerprints_value ON fingerprints(value);
CREATE INDEX IF NOT EXISTS idx_fingerprints_type_value ON fingerprints(fingerprint_type, value);
CREATE INDEX IF NOT EXISTS idx_user_profiles_updated_at ON user_profiles(updated_at);
CREATE INDEX IF NOT EXISTS idx_allowed_chats_added_at ON allowed_chats(added_at);
CREATE INDEX IF NOT EXISTS idx_vote_sessions_status ON vote_sessions(status, expires_at);
CREATE INDEX IF NOT EXISTS idx_admin_notifications_vote_session
    ON admin_notifications(vote_session_id);
CREATE INDEX IF NOT EXISTS idx_observations_skeleton_time
    ON message_observations(skeleton_hash, created_at);
CREATE INDEX IF NOT EXISTS idx_recent_user_messages_time
    ON recent_user_messages(chat_id, user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_recent_user_messages_expiry
    ON recent_user_messages(expires_at);
CREATE INDEX IF NOT EXISTS idx_edit_watch_expiry
    ON edit_watch_messages(expires_at);
CREATE INDEX IF NOT EXISTS idx_bot_only_messages_caller
    ON bot_only_messages(chat_id, caller_user_id, ad_bot_confirmed, message_id);
CREATE INDEX IF NOT EXISTS idx_bot_only_messages_time
    ON bot_only_messages(chat_id, created_at);
"""


class Database(FingerprintStore, FingerprintWebStore):
    def __init__(
        self, path: Path, default_reputation: float = 50,
        fingerprint_false_positive_penalty: float = 30,
    ) -> None:
        self._path = path
        self._default_reputation = default_reputation
        self._fingerprint_false_positive_penalty = fingerprint_false_positive_penalty
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.RLock()

    @classmethod
    def from_settings(cls, settings: Settings) -> "Database":
        return cls(
            settings.database_path, default_reputation=settings.default_reputation,
            fingerprint_false_positive_penalty=settings.fingerprint_false_positive_penalty,
        )

    def connect(self) -> None:
        if self._path != Path(":memory:"):
            self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def migrate(self) -> None:
        with self._locked_conn() as conn:
            conn.executescript(SCHEMA_SQL)
            self._ensure_columns(conn)
            self._migrate_fingerprint_store(conn)
            self._migrate_webui_store(conn)
            conn.commit()

    def _ensure_columns(self, conn: sqlite3.Connection) -> None:
        """Add columns introduced after a table's original CREATE.

        SCHEMA_SQL only runs CREATE TABLE IF NOT EXISTS, so an existing deployment's
        table keeps its old columns. Each new column needs an idempotent ALTER here.
        `detail_text` on vote_sessions caches the full moderation detail so catch-up
        review can show it independent of whether an admin notification was sent.
        """
        for table, column, ddl in (
            ("vote_sessions", "detail_text", "ALTER TABLE vote_sessions ADD COLUMN detail_text TEXT"),
            ("user_reputation", "joined_at", "ALTER TABLE user_reputation ADD COLUMN joined_at INTEGER"),
            ("user_reputation", "normal_messages_seen",
             "ALTER TABLE user_reputation ADD COLUMN normal_messages_seen INTEGER NOT NULL DEFAULT 0"),
            ("fingerprints", "enabled",
             "ALTER TABLE fingerprints ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1"),
            ("fingerprints", "pattern_text", "ALTER TABLE fingerprints ADD COLUMN pattern_text TEXT"),
            ("fingerprints", "last_audited_at",
             "ALTER TABLE fingerprints ADD COLUMN last_audited_at INTEGER"),
            ("fingerprints", "last_audit_signature",
             "ALTER TABLE fingerprints ADD COLUMN last_audit_signature TEXT"),
        ):
            existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            if column not in existing:
                conn.execute(ddl)

    def allow_chat(self, chat_id: int, title: str | None, added_by_user_id: int | None) -> None:
        with self._locked_conn() as conn:
            conn.execute(
                """
                INSERT INTO allowed_chats (chat_id, title, added_by_user_id, added_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    title = excluded.title,
                    added_by_user_id = excluded.added_by_user_id,
                    added_at = excluded.added_at
                """,
                (chat_id, title, added_by_user_id, _now()),
            )
            conn.commit()

    def disallow_chat(self, chat_id: int) -> None:
        with self._locked_conn() as conn:
            conn.execute("DELETE FROM allowed_chats WHERE chat_id = ?", (chat_id,))
            conn.commit()

    def is_chat_allowed(self, chat_id: int, configured_chat_ids: tuple[int, ...]) -> bool:
        if chat_id in configured_chat_ids:
            return True
        with self._locked_conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM allowed_chats WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
        return row is not None

    def whitelist_user(self, user_id: int, note: str | None, added_by_user_id: int | None) -> None:
        with self._locked_conn() as conn:
            conn.execute(
                """
                INSERT INTO whitelisted_users (user_id, note, added_by_user_id, added_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    note = excluded.note,
                    added_by_user_id = excluded.added_by_user_id,
                    added_at = excluded.added_at
                """,
                (user_id, note, added_by_user_id, _now()),
            )
            conn.commit()

    def unwhitelist_user(self, user_id: int) -> bool:
        with self._locked_conn() as conn:
            cursor = conn.execute(
                "DELETE FROM whitelisted_users WHERE user_id = ?",
                (user_id,),
            )
            conn.commit()
        return cursor.rowcount > 0

    def is_user_whitelisted(self, user_id: int, configured_user_ids: tuple[int, ...]) -> bool:
        """Whitelisted users completely bypass moderation. Mirrors is_chat_allowed:
        env-configured ids take effect immediately, runtime additions via the
        whitelist-user CLI command are persisted in the whitelisted_users table.
        """
        if user_id in configured_user_ids:
            return True
        with self._locked_conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM whitelisted_users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        return row is not None

    def list_whitelisted_users(self) -> tuple[dict[str, Any], ...]:
        with self._locked_conn() as conn:
            rows = conn.execute(
                """
                SELECT user_id, note, added_by_user_id, added_at
                FROM whitelisted_users
                ORDER BY added_at DESC, user_id ASC
                """
            ).fetchall()
        return tuple(dict(row) for row in rows)

    def get_user_profile(self, user_id: int) -> SenderProfile | None:
        with self._locked_conn() as conn:
            row = conn.execute(
                """
                SELECT user_id, username, first_name, last_name, language_code, is_bot,
                    is_premium, bio, bio_fetched_at, updated_at
                FROM user_profiles
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()
        return _sender_profile_from_row(row) if row is not None else None

    def upsert_user_profile(self, profile: SenderProfile) -> SenderProfile:
        now = _now()
        with self._locked_conn() as conn:
            conn.execute(
                """
                INSERT INTO user_profiles (
                    user_id, username, first_name, last_name, language_code, is_bot,
                    is_premium, bio, bio_fetched_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    username = excluded.username,
                    first_name = excluded.first_name,
                    last_name = excluded.last_name,
                    language_code = excluded.language_code,
                    is_bot = excluded.is_bot,
                    is_premium = COALESCE(excluded.is_premium, user_profiles.is_premium),
                    bio = COALESCE(excluded.bio, user_profiles.bio),
                    bio_fetched_at = COALESCE(excluded.bio_fetched_at, user_profiles.bio_fetched_at),
                    updated_at = excluded.updated_at
                """,
                (
                    profile.user_id,
                    profile.username,
                    profile.first_name,
                    profile.last_name,
                    profile.language_code,
                    int(profile.is_bot),
                    None if profile.is_premium is None else int(profile.is_premium),
                    profile.bio,
                    profile.bio_fetched_at,
                    now,
                ),
            )
            row = conn.execute(
                """
                SELECT user_id, username, first_name, last_name, language_code, is_bot,
                    is_premium, bio, bio_fetched_at, updated_at
                FROM user_profiles
                WHERE user_id = ?
                """,
                (profile.user_id,),
            ).fetchone()
            conn.commit()
        return _sender_profile_from_row(row)

    def update_user_profile_bio(self, user_id: int, bio: str | None) -> SenderProfile | None:
        now = _now()
        with self._locked_conn() as conn:
            conn.execute(
                """
                UPDATE user_profiles
                SET bio = ?, bio_fetched_at = ?, updated_at = ?
                WHERE user_id = ?
                """,
                (bio, now, now, user_id),
            )
            row = conn.execute(
                """
                SELECT user_id, username, first_name, last_name, language_code, is_bot,
                    is_premium, bio, bio_fetched_at, updated_at
                FROM user_profiles
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()
            conn.commit()
        return _sender_profile_from_row(row) if row is not None else None

    def get_user_context(self, chat_id: int, user_id: int) -> UserContext:
        now = _now()
        with self._locked_conn() as conn:
            row = conn.execute(
                """
                SELECT chat_id, user_id, reputation_score, first_seen_at, last_seen_at, messages_seen,
                    joined_at, normal_messages_seen
                FROM user_reputation
                WHERE chat_id = ? AND user_id = ?
                """,
                (chat_id, user_id),
            ).fetchone()

        if row is None:
            return UserContext(
                chat_id=chat_id,
                user_id=user_id,
                reputation_score=self._default_reputation,
                messages_seen=0,
                first_seen_at=now,
                last_seen_at=None,
            )

        return UserContext(
            chat_id=row["chat_id"],
            user_id=row["user_id"],
            reputation_score=row["reputation_score"],
            messages_seen=row["messages_seen"],
            first_seen_at=row["first_seen_at"],
            last_seen_at=row["last_seen_at"],
            joined_at=row["joined_at"],
            normal_messages_seen=row["normal_messages_seen"],
        )

    def record_user_join(self, chat_id: int, user_id: int, joined_at: int | None = None) -> None:
        now = _now()
        with self._locked_conn() as conn:
            conn.execute(
                """INSERT INTO user_reputation
                   (chat_id,user_id,reputation_score,first_seen_at,last_seen_at,joined_at)
                   VALUES (?,?,?,?,?,?) ON CONFLICT(chat_id,user_id)
                   DO UPDATE SET joined_at=excluded.joined_at""",
                (chat_id, user_id, self._default_reputation, now, now,
                 now if joined_at is None else joined_at),
            )
            conn.commit()

    def record_message_seen(
        self,
        features: MessageFeatures,
        reputation_delta: float = 0,
        confirmed_normal: bool = False,
    ) -> None:
        if features.user_id is None:
            return
        now = _now()
        initial_reputation = max(
            0,
            min(100, self._default_reputation + reputation_delta),
        )
        with self._locked_conn() as conn:
            inserted = conn.execute(
                "INSERT OR IGNORE INTO processed_messages VALUES (?,?,?,?,?)",
                (features.chat_id, features.message_id, features.user_id,
                 int(confirmed_normal), now),
            ).rowcount
            if not inserted:
                conn.commit()
                return
            conn.execute(
                """
                INSERT INTO user_reputation (
                    chat_id, user_id, reputation_score, first_seen_at, last_seen_at, messages_seen,
                    normal_messages_seen
                )
                VALUES (?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(chat_id, user_id) DO UPDATE SET
                    last_seen_at = excluded.last_seen_at,
                    messages_seen = user_reputation.messages_seen + 1,
                    normal_messages_seen = user_reputation.normal_messages_seen
                        + excluded.normal_messages_seen,
                    reputation_score = max(
                        0,
                        min(100, user_reputation.reputation_score + ?)
                    )
                """,
                (
                    features.chat_id,
                    features.user_id,
                    initial_reputation,
                    now,
                    now,
                    int(confirmed_normal),
                    reputation_delta,
                ),
            )
            conn.commit()

    def was_message_processed(self, chat_id: int, message_id: int) -> bool:
        with self._locked_conn() as conn:
            return conn.execute(
                "SELECT 1 FROM processed_messages WHERE chat_id=? AND message_id=?",
                (chat_id, message_id),
            ).fetchone() is not None

    def count_credited_messages_since(self, chat_id: int, user_id: int, since: int) -> int:
        """Messages that earned normal history (``processed_messages.normal``) since a time."""
        with self._locked_conn() as conn:
            return int(conn.execute(
                "SELECT COUNT(*) FROM processed_messages "
                "WHERE chat_id=? AND user_id=? AND normal=1 AND created_at>=?",
                (chat_id, user_id, since),
            ).fetchone()[0])

    def user_recently_sent_same_text(
        self, chat_id: int, user_id: int, message_id: int, clean_text: str
    ) -> bool:
        if not clean_text.strip():
            return False
        with self._locked_conn() as conn:
            return conn.execute(
                "SELECT 1 FROM recent_user_messages WHERE chat_id=? AND user_id=? "
                "AND message_id!=? AND expires_at>? AND clean_text=? LIMIT 1",
                (chat_id, user_id, message_id, _now(), clean_text),
            ).fetchone() is not None

    def has_open_vote_for_user(self, chat_id: int, user_id: int) -> bool:
        with self._locked_conn() as conn:
            return conn.execute(
                "SELECT 1 FROM vote_sessions WHERE chat_id=? AND suspect_user_id=? "
                "AND status='open' LIMIT 1",
                (chat_id, user_id),
            ).fetchone() is not None

    def record_observation(self, features: MessageFeatures) -> None:
        with self._locked_conn() as conn:
            conn.execute(
                """
                INSERT INTO message_observations (
                    chat_id, message_id, user_id, skeleton_hash, content_hash, simhash,
                    link_domains_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    features.chat_id,
                    features.message_id,
                    features.user_id,
                    features.skeleton_hash,
                    features.content_hash,
                    str(features.simhash),
                    json.dumps(list(features.link_domains), ensure_ascii=False),
                    _now(),
                ),
            )
            conn.commit()

    def purge_expired_recent_user_messages(self, *, now: int | None = None) -> int:
        """Delete expired same-user context snapshots."""
        cutoff = _now() if now is None else now
        with self._locked_conn() as conn:
            cursor = conn.execute(
                "DELETE FROM recent_user_messages WHERE expires_at <= ?",
                (cutoff,),
            )
            conn.commit()
        return int(cursor.rowcount)

    def get_recent_user_message_context(
        self,
        chat_id: int,
        user_id: int | None,
        *,
        message_id: int | None = None,
        skeleton_hash: str,
        simhash: int,
        limit: int = 6,
        candidate_limit: int = 24,
        now: int | None = None,
    ) -> tuple[dict[str, Any], ...]:
        """Return bounded recent messages ranked by same-skeleton/simhash proximity."""
        if user_id is None or limit <= 0 or candidate_limit <= 0:
            return ()
        cutoff = _now() if now is None else now
        with self._locked_conn() as conn:
            rows = conn.execute(
                """
                SELECT message_id, text_snapshot, clean_text, skeleton_hash, simhash,
                    link_domains_json, created_at
                FROM recent_user_messages
                WHERE chat_id = ? AND user_id = ?
                    AND expires_at > ? AND (? IS NULL OR message_id != ?)
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (chat_id, user_id, cutoff, message_id, message_id, max(1, candidate_limit)),
            ).fetchall()

        ranked: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                previous_simhash = int(item["simhash"])
            except (TypeError, ValueError):
                previous_simhash = 0
            item["simhash_distance"] = (simhash ^ previous_simhash).bit_count()
            item["same_skeleton"] = item["skeleton_hash"] == skeleton_hash
            item["age_seconds"] = max(0, cutoff - int(item["created_at"]))
            try:
                domains = json.loads(item.pop("link_domains_json") or "[]")
            except json.JSONDecodeError:
                domains = []
            item["link_domains"] = [str(domain) for domain in domains] if isinstance(domains, list) else []
            item.pop("skeleton_hash", None)
            item.pop("simhash", None)
            ranked.append(item)

        ranked.sort(
            key=lambda item: (
                not item["same_skeleton"],
                int(item["simhash_distance"]),
                -int(item["created_at"]),
            )
        )
        return tuple(ranked[:limit])

    def record_recent_user_message(
        self,
        features: MessageFeatures,
        *,
        retention_seconds: int = 86_400,
        max_chars: int = 800,
        max_messages: int = 24,
    ) -> None:
        """Store a bounded, expiring body for future same-user clustering."""
        if features.user_id is None or not features.text.strip():
            return
        now = _now()
        text = features.text[: max(1, max_chars)]
        clean_text = features.clean_text[: max(1, max_chars)]
        with self._locked_conn() as conn:
            conn.execute(
                """
                INSERT INTO recent_user_messages (
                    chat_id, user_id, message_id, text_snapshot, clean_text,
                    skeleton_hash, simhash, link_domains_json, created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, message_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    text_snapshot = excluded.text_snapshot,
                    clean_text = excluded.clean_text,
                    skeleton_hash = excluded.skeleton_hash,
                    simhash = excluded.simhash,
                    link_domains_json = excluded.link_domains_json,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (
                    features.chat_id,
                    features.user_id,
                    features.message_id,
                    text,
                    clean_text,
                    features.skeleton_hash,
                    str(features.simhash),
                    json.dumps(list(features.link_domains), ensure_ascii=False),
                    now,
                    now + max(1, retention_seconds),
                ),
            )
            conn.execute(
                """
                DELETE FROM recent_user_messages
                WHERE chat_id = ? AND user_id = ?
                    AND message_id NOT IN (
                        SELECT message_id FROM recent_user_messages
                        WHERE chat_id = ? AND user_id = ?
                        ORDER BY created_at DESC
                        LIMIT ?
                    )
                """,
                (
                    features.chat_id,
                    features.user_id,
                    features.chat_id,
                    features.user_id,
                    max(1, max_messages),
                ),
            )
            conn.commit()

    def get_fingerprint(self, value: str) -> FingerprintRecord | None:
        with self._locked_conn() as conn:
            row = conn.execute(
                """
                SELECT id, fingerprint_type, value, weight, hit_count, false_positive_count, source,
                    enabled
                FROM fingerprints
                WHERE value = ?
                """,
                (value,),
            ).fetchone()

        if row is None:
            return None
        return FingerprintRecord(
            id=row["id"],
            fingerprint_type=row["fingerprint_type"],
            value=row["value"],
            weight=row["weight"],
            hit_count=row["hit_count"],
            false_positive_count=row["false_positive_count"],
            source=row["source"],
            enabled=bool(row["enabled"]),
        )

    def get_strongest_fingerprint(self, values: tuple[tuple[str, str], ...]) -> FingerprintRecord | None:
        if not values:
            return None
        with self._locked_conn() as conn:
            rows = []
            for fingerprint_type, value in values:
                row = conn.execute(
                    """
                    SELECT id, fingerprint_type, value, weight, hit_count, false_positive_count, source,
                        enabled
                    FROM fingerprints
                    WHERE fingerprint_type = ? AND value = ? AND enabled=1
                    """,
                    (fingerprint_type, value),
                ).fetchone()
                if row is not None:
                    rows.append(row)

        if not rows:
            return None
        row = max(rows, key=lambda item: item["weight"])
        return FingerprintRecord(
            id=row["id"],
            fingerprint_type=row["fingerprint_type"],
            value=row["value"],
            weight=row["weight"],
            hit_count=row["hit_count"],
            false_positive_count=row["false_positive_count"],
            source=row["source"],
            enabled=bool(row["enabled"]),
        )

    def record_fingerprint_hit(
        self,
        fingerprint_id: int,
        *,
        weight_increment: float = 0.0,
        weight_cap: float = 0.0,
        count_hit: bool = True,
    ) -> float | None:
        """Record a hit and optionally bump the fingerprint weight.

        Each hit on a known-spam fingerprint is corroborating evidence, so we
        let weight climb by ``weight_increment`` per hit up to ``weight_cap``.
        The cap is intentionally kept below ``fingerprint_ban_weight`` so that
        repeated hits raise confidence without ever crossing the auto-ban line
        on their own — only vote-confirmed / strict content fingerprints may.
        An already-higher weight (e.g. vote-confirmed) is never lowered.

        Returns the resulting weight, or ``None`` if the fingerprint was gone.
        """
        with self._locked_conn() as conn:
            if count_hit:
                conn.execute(
                    """
                    UPDATE fingerprints
                    SET hit_count = hit_count + 1, last_hit_at = ?
                    WHERE id = ? AND enabled=1
                    """,
                    (_now(), fingerprint_id),
                )
            if weight_increment > 0:
                conn.execute(
                    """
                    UPDATE fingerprints
                    SET weight = max(weight, min(weight + ?, ?))
                    WHERE id = ? AND enabled=1
                    """,
                    (weight_increment, weight_cap, fingerprint_id),
                )
            row = conn.execute(
                "SELECT weight FROM fingerprints WHERE id = ?",
                (fingerprint_id,),
            ).fetchone()
            conn.commit()
        return None if row is None else row["weight"]

    def upsert_fingerprint(
        self,
        fingerprint_type: str,
        value: str,
        weight: float,
        source: str,
        pattern_text: str | None = None,
    ) -> None:
        now = _now()
        bounded_weight = max(0.0, min(100.0, weight))
        with self._locked_conn() as conn:
            conn.execute(
                """
                INSERT INTO fingerprints (
                    fingerprint_type, value, weight, hit_count, false_positive_count,
                    source, last_hit_at, created_at, pattern_text
                )
                VALUES (?, ?, ?, 0, 0, ?, ?, ?, ?)
                ON CONFLICT(value) DO UPDATE SET
                    fingerprint_type = excluded.fingerprint_type,
                    weight = max(fingerprints.weight, excluded.weight),
                    source = excluded.source,
                    last_hit_at = excluded.last_hit_at,
                    pattern_text = coalesce(excluded.pattern_text, fingerprints.pattern_text)
                WHERE fingerprints.enabled=1
                """,
                (fingerprint_type, value, bounded_weight, source, now, now,
                 pattern_text[:4000] if pattern_text else None),
            )
            conn.commit()

    def mark_fingerprint_false_positive(self, value: str, penalty: float) -> None:
        with self._locked_conn() as conn:
            conn.execute(
                """
                UPDATE fingerprints
                SET
                    false_positive_count = false_positive_count + 1,
                    weight = max(0, weight - ?),
                    source = CASE
                        WHEN false_positive_count + 1 >= 3 THEN 'disabled_false_positive'
                        ELSE source
                    END
                WHERE value = ?
                """,
                (penalty, value),
            )
            conn.commit()

    def list_fingerprints(
        self,
        *,
        fingerprint_type: str | None = None,
        min_weight: float = 0.0,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[dict[str, Any], ...]:
        params: list[Any] = [min_weight]
        type_clause = ""
        if fingerprint_type:
            type_clause = " AND fingerprint_type = ?"
            params.append(fingerprint_type)
        params.extend((max(1, limit), max(0, offset)))
        with self._locked_conn() as conn:
            rows = conn.execute(
                f"""
                SELECT id, fingerprint_type, value, weight, hit_count, false_positive_count,
                    source, last_hit_at, created_at, pattern_text, enabled
                FROM fingerprints
                WHERE weight >= ?{type_clause}
                ORDER BY enabled DESC, weight DESC, hit_count DESC, id ASC
                LIMIT ? OFFSET ?
                """,
                tuple(params),
            ).fetchall()
        return tuple(dict(row) for row in rows)

    def count_fingerprints(self) -> int:
        with self._locked_conn() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM fingerprints").fetchone()[0])

    def get_fingerprint_by_id(self, fingerprint_id: int) -> dict[str, Any] | None:
        with self._locked_conn() as conn:
            row = conn.execute(
                "SELECT * FROM fingerprints WHERE id = ?",
                (fingerprint_id,),
            ).fetchone()
        return None if row is None else dict(row)

    def delete_fingerprint(self, fingerprint_id: int) -> bool:
        with self._locked_conn() as conn:
            cursor = conn.execute(
                "DELETE FROM fingerprints WHERE id = ?",
                (fingerprint_id,),
            )
            conn.commit()
        return cursor.rowcount > 0

    def delete_fingerprints_by_value(self, value: str) -> int:
        """Delete every fingerprint row whose `value` column matches `value`.

        Returns the number of rows removed. Used by the purge-empty-fingerprint admin
        command to clear stale e3b0c4... rows in one shot regardless of how many
        fingerprint_type variants ended up sharing the same poisoned hash.
        """
        with self._locked_conn() as conn:
            cursor = conn.execute(
                "DELETE FROM fingerprints WHERE value = ?",
                (value,),
            )
            conn.commit()
        return cursor.rowcount

    def find_vote_sessions_by_hash(self, hash_value: str) -> tuple[dict[str, Any], ...]:
        """Return every vote_session whose content_hash or skeleton_hash equals
        `hash_value`, with the original message's text_snapshot joined from
        action_log when available.

        Operators run this via `antispam-admin inspect-fingerprint <hash>` to figure
        out why a fingerprint got upgraded — see the message text that voted-spam
        confirmed it, and decide whether to keep or delete.
        """
        with self._locked_conn() as conn:
            rows = conn.execute(
                """
                SELECT id, chat_id, suspect_user_id, status, reason,
                    skeleton_hash, content_hash, created_at, original_message_id
                FROM vote_sessions
                WHERE content_hash = ? OR skeleton_hash = ?
                ORDER BY created_at DESC
                LIMIT 50
                """,
                (hash_value, hash_value),
            ).fetchall()

            results: list[dict[str, Any]] = []
            for row in rows:
                entry = dict(row)
                # action_log stores text_snapshot in metadata_json at moderation time.
                # Look it up by (chat_id, message_id) matching the session's original.
                snap_row = conn.execute(
                    """
                    SELECT metadata_json
                    FROM action_log
                    WHERE chat_id = ? AND message_id = ?
                    ORDER BY id ASC
                    LIMIT 1
                    """,
                    (row["chat_id"], row["original_message_id"]),
                ).fetchone()
                if snap_row is not None:
                    try:
                        meta = json.loads(snap_row["metadata_json"] or "{}")
                        snap = meta.get("text_snapshot")
                        if isinstance(snap, str):
                            entry["text_snapshot"] = snap
                    except json.JSONDecodeError:
                        pass
                results.append(entry)
        return tuple(results)

    def get_action_text_snapshot(self, chat_id: int, message_id: int) -> str | None:
        """Return the text_snapshot stored in action_log for a moderated message.

        Fallback source for catch-up review detail on sessions created before the
        detail_text column existed. The WITHDRAW_VOTE / BAN action paths store
        text_snapshot in metadata_json at moderation time.
        """
        with self._locked_conn() as conn:
            row = conn.execute(
                """
                SELECT metadata_json
                FROM action_log
                WHERE chat_id = ? AND message_id = ?
                ORDER BY id ASC
                LIMIT 1
                """,
                (chat_id, message_id),
            ).fetchone()
        if row is None:
            return None
        try:
            meta = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            return None
        snap = meta.get("text_snapshot")
        return snap if isinstance(snap, str) else None

    def remember_giveaway_keywords(
        self, chat_id: int, prompt_message_id: int, keys: tuple[str, ...],
    ) -> None:
        now = _now()
        with self._locked_conn() as conn:
            conn.execute("DELETE FROM giveaway_keywords WHERE expires_at <= ?", (now,))
            conn.execute(
                "DELETE FROM giveaway_keywords WHERE chat_id = ? AND prompt_message_id = ?",
                (chat_id, prompt_message_id),
            )
            conn.executemany(
                "INSERT INTO giveaway_keywords VALUES (?, ?, ?, ?)",
                [(chat_id, prompt_message_id, key, now + 7200) for key in keys[:8]],
            )
            conn.commit()

    def active_giveaway_prompt(self, chat_id: int, repeat_key: str) -> int | None:
        with self._locked_conn() as conn:
            conn.execute("DELETE FROM giveaway_keywords WHERE expires_at <= ?", (_now(),))
            row = conn.execute(
                """SELECT prompt_message_id FROM giveaway_keywords
                WHERE chat_id = ? AND repeat_key = ? ORDER BY expires_at DESC LIMIT 1""",
                (chat_id, repeat_key),
            ).fetchone()
            conn.commit()
        return int(row[0]) if row else None

    def record_recruitment_repeat(
        self, features: MessageFeatures, repeat_key: str, *, window_seconds: int,
    ) -> dict[str, Any]:
        """Atomically reserve a candidate and count same-chat, distinct messages.

        Called before any model await so concurrent accounts cannot all miss the
        threshold. Duplicate delivery keeps the original time and counts only once.
        """
        now = _now()
        window = max(1, window_seconds)
        with self._locked_conn() as conn:
            conn.execute("DELETE FROM recruitment_repeats WHERE expires_at <= ?", (now,))
            conn.execute(
                "INSERT OR IGNORE INTO recruitment_repeats VALUES (?, ?, ?, ?, ?, ?)",
                (features.chat_id, features.message_id, features.user_id, repeat_key,
                 now, now + window),
            )
            counts = conn.execute(
                """SELECT COUNT(*) AS message_count, COUNT(DISTINCT user_id) AS distinct_senders,
                    COALESCE(SUM(user_id = ?), 0) AS same_sender_count
                FROM recruitment_repeats
                WHERE chat_id = ? AND repeat_key = ? AND created_at > ?""",
                (features.user_id, features.chat_id, repeat_key, now - window),
            ).fetchone()
            own_ids = conn.execute(
                """SELECT message_id FROM recruitment_repeats
                WHERE chat_id = ? AND repeat_key = ? AND user_id = ? AND created_at > ?
                ORDER BY created_at DESC, message_id DESC LIMIT 30""",
                (features.chat_id, repeat_key, features.user_id, now - window),
            ).fetchall()
            conn.commit()
        return {
            "message_count": int(counts["message_count"]),
            "distinct_senders": int(counts["distinct_senders"]),
            "same_sender_count": int(counts["same_sender_count"]),
            "same_sender_message_ids": [int(row["message_id"]) for row in own_ids],
            "window_seconds": window,
        }

    def count_recent_skeleton_senders(
        self,
        skeleton_hash: str,
        window_seconds: int,
        exclude_user_id: int | None = None,
    ) -> int:
        since = _now() - window_seconds
        with self._locked_conn() as conn:
            row = conn.execute(
                """
                SELECT COUNT(DISTINCT user_id) AS sender_count
                FROM message_observations
                WHERE skeleton_hash = ?
                    AND created_at >= ?
                    AND user_id IS NOT NULL
                    AND (? IS NULL OR user_id != ?)
                """,
                (skeleton_hash, since, exclude_user_id, exclude_user_id),
            ).fetchone()
        return int(row["sender_count"] if row is not None else 0)

    def record_action(
        self,
        features: MessageFeatures,
        decision: LocalDecision,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        payload = dict(decision.metadata)
        if metadata:
            payload.update(metadata)

        with self._locked_conn() as conn:
            cursor = conn.execute(
                """
                INSERT INTO action_log (
                    chat_id, message_id, user_id, action, reason, confidence,
                    metadata_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    features.chat_id,
                    features.message_id,
                    features.user_id,
                    decision.action.value,
                    decision.reason,
                    decision.confidence,
                    json.dumps(payload, ensure_ascii=False),
                    _now(),
                ),
            )
            conn.commit()
            return int(cursor.lastrowid)

    def create_vote_session(
        self,
        features: MessageFeatures,
        decision: LocalDecision,
        timeout_seconds: int,
        detail_text: str | None = None,
    ) -> int:
        now = _now()
        with self._locked_conn() as conn:
            cursor = conn.execute(
                """
                INSERT INTO vote_sessions (
                    chat_id, original_message_id, suspect_user_id, skeleton_hash, content_hash,
                    reason, detail_text, created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    features.chat_id,
                    features.message_id,
                    features.user_id,
                    features.skeleton_hash,
                    features.content_hash,
                    decision.reason,
                    detail_text,
                    now,
                    now + timeout_seconds,
                ),
            )
            conn.commit()
            return int(cursor.lastrowid)

    def set_vote_message_id(self, session_id: int, vote_message_id: int) -> None:
        with self._locked_conn() as conn:
            conn.execute(
                "UPDATE vote_sessions SET vote_message_id = ? WHERE id = ?",
                (vote_message_id, session_id),
            )
            conn.commit()

    def set_vote_detail_text(self, session_id: int, detail_text: str) -> None:
        with self._locked_conn() as conn:
            conn.execute(
                "UPDATE vote_sessions SET detail_text = ? WHERE id = ?",
                (detail_text, session_id),
            )
            conn.commit()

    def add_vote(self, session_id: int, voter_user_id: int, vote: str) -> VoteTally | None:
        if vote not in {"spam", "ham"}:
            raise ValueError("vote must be spam or ham")

        now = _now()
        with self._locked_conn() as conn:
            session = conn.execute(
                """
                SELECT id, chat_id, suspect_user_id, spam_votes, ham_votes, status
                FROM vote_sessions
                WHERE id = ?
                """,
                (session_id,),
            ).fetchone()
            if session is None:
                return None
            if session["status"] != "open":
                return VoteTally(
                    session_id=session["id"],
                    chat_id=session["chat_id"],
                    suspect_user_id=session["suspect_user_id"],
                    spam_votes=session["spam_votes"],
                    ham_votes=session["ham_votes"],
                    status=session["status"],
                    changed=False,
                )

            existing = conn.execute(
                """
                SELECT vote
                FROM vote_session_votes
                WHERE session_id = ? AND voter_user_id = ?
                """,
                (session_id, voter_user_id),
            ).fetchone()

            changed = False
            spam_delta = 0
            ham_delta = 0
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO vote_session_votes (
                        session_id, voter_user_id, vote, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (session_id, voter_user_id, vote, now, now),
                )
                changed = True
                spam_delta = 1 if vote == "spam" else 0
                ham_delta = 1 if vote == "ham" else 0
            elif existing["vote"] != vote:
                conn.execute(
                    """
                    UPDATE vote_session_votes
                    SET vote = ?, updated_at = ?
                    WHERE session_id = ? AND voter_user_id = ?
                    """,
                    (vote, now, session_id, voter_user_id),
                )
                changed = True
                spam_delta = 1 if vote == "spam" else -1
                ham_delta = 1 if vote == "ham" else -1

            if changed:
                conn.execute(
                    """
                    UPDATE vote_sessions
                    SET spam_votes = spam_votes + ?, ham_votes = ham_votes + ?
                    WHERE id = ?
                    """,
                    (spam_delta, ham_delta, session_id),
                )
                conn.commit()

            updated = conn.execute(
                """
                SELECT id, chat_id, suspect_user_id, spam_votes, ham_votes, status
                FROM vote_sessions
                WHERE id = ?
                """,
                (session_id,),
            ).fetchone()

        return VoteTally(
            session_id=updated["id"],
            chat_id=updated["chat_id"],
            suspect_user_id=updated["suspect_user_id"],
            spam_votes=updated["spam_votes"],
            ham_votes=updated["ham_votes"],
            status=updated["status"],
            changed=changed,
        )

    def list_vote_records(self, session_id: int, limit: int = 20) -> tuple[VoteRecord, ...]:
        with self._locked_conn() as conn:
            rows = conn.execute(
                """
                SELECT voter_user_id, vote, created_at, updated_at
                FROM vote_session_votes
                WHERE session_id = ?
                ORDER BY updated_at DESC, created_at DESC
                LIMIT ?
                """,
                (session_id, limit),
            ).fetchall()

        return tuple(
            VoteRecord(
                voter_user_id=row["voter_user_id"],
                vote=row["vote"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
            for row in rows
        )

    def close_vote_session(
        self,
        session_id: int,
        status: str,
        *,
        allowed_from: tuple[str, ...] = ("open",),
    ) -> bool:
        """Move a vote session into a terminal `status`.

        By default only an `open` session can be closed — this guards the live
        vote flow against double-processing. Catch-up review (an admin acting on
        a session that already timed out to `expired_released`) passes a wider
        `allowed_from` so the timed-out session can still be flipped to
        `admin_banned` / `confirmed_spam` after the fact.
        """
        placeholders = ",".join("?" for _ in allowed_from)
        with self._locked_conn() as conn:
            cursor = conn.execute(
                f"""
                UPDATE vote_sessions
                SET status = ?, closed_at = ?
                WHERE id = ? AND status IN ({placeholders})
                """,
                (status, _now(), session_id, *allowed_from),
            )
            conn.commit()

        return cursor.rowcount > 0

    def purge_expired_edit_watch_snapshots(self, *, now: int | None = None) -> int:
        """Delete expired edit baselines and return the number removed."""
        cutoff = _now() if now is None else now
        with self._locked_conn() as conn:
            cursor = conn.execute(
                "DELETE FROM edit_watch_messages WHERE expires_at <= ?",
                (cutoff,),
            )
            conn.commit()
        return int(cursor.rowcount)

    def get_edit_watch_snapshot(
        self,
        chat_id: int,
        message_id: int,
        *,
        now: int | None = None,
    ) -> dict[str, Any] | None:
        """Return a watched message's original content, if its TTL has not elapsed."""
        cutoff = _now() if now is None else now
        with self._locked_conn() as conn:
            row = conn.execute(
                """
                SELECT chat_id, message_id, user_id, text_snapshot, content_hash,
                    created_at, expires_at
                FROM edit_watch_messages
                WHERE chat_id = ? AND message_id = ? AND expires_at > ?
                """,
                (chat_id, message_id, cutoff),
            ).fetchone()
            if row is None:
                conn.execute(
                    "DELETE FROM edit_watch_messages WHERE chat_id = ? AND message_id = ?",
                    (chat_id, message_id),
                )
                conn.commit()
                return None
        return dict(row)

    def save_edit_watch_snapshot(
        self,
        features: MessageFeatures,
        *,
        ttl_seconds: int = 86_400,
    ) -> None:
        """Store a bounded baseline for a message whose author is worth watching."""
        if features.user_id is None:
            return
        now = _now()
        text = features.text[:4000]
        with self._locked_conn() as conn:
            conn.execute(
                """
                INSERT INTO edit_watch_messages (
                    chat_id, message_id, user_id, text_snapshot, content_hash,
                    created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, message_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    text_snapshot = excluded.text_snapshot,
                    content_hash = excluded.content_hash,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (
                    features.chat_id,
                    features.message_id,
                    features.user_id,
                    text,
                    features.content_hash,
                    now,
                    now + max(60, int(ttl_seconds)),
                ),
            )
            conn.commit()

    def delete_edit_watch_snapshot(self, chat_id: int, message_id: int) -> None:
        with self._locked_conn() as conn:
            conn.execute(
                "DELETE FROM edit_watch_messages WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            )
            conn.commit()

    def record_bot_only_message(
        self,
        chat_id: int,
        message_id: int,
        caller_user_id: int,
        bot_usernames: tuple[str, ...],
    ) -> None:
        """Persist a human message whose only content is one or more bot mentions.

        The raw invocation messages are kept because Telegram only lets the action
        layer delete old messages when their message IDs are known. Usernames are
        normalized by the caller before storage.
        """

        if not bot_usernames:
            return
        with self._locked_conn() as conn:
            conn.execute(
                """
                INSERT INTO bot_only_messages (
                    chat_id, message_id, caller_user_id, bot_usernames_json, created_at
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, message_id) DO NOTHING
                """,
                (
                    chat_id,
                    message_id,
                    caller_user_id,
                    json.dumps(list(bot_usernames), ensure_ascii=False),
                    _now(),
                ),
            )
            conn.commit()

    def confirm_bot_only_invocation_ad(
        self,
        chat_id: int,
        bot_username: str,
        advertising_bot_message_id: int,
        *,
        reply_to_message_id: int | None = None,
        fallback_window_seconds: int = 300,
    ) -> int | None:
        """Attribute an advertising bot response to the invocation that called it.

        An explicit Telegram reply is authoritative. Some bots send a standalone
        response instead, so the safe fallback is the closest preceding bot-only
        message in the same chat which names that bot and falls inside a short time
        window. Returns the caller user ID when an invocation was confirmed.
        """

        normalized_username = bot_username.casefold().lstrip("@")
        now = _now()
        with self._locked_conn() as conn:
            if reply_to_message_id is not None:
                rows = conn.execute(
                    """
                    SELECT chat_id, message_id, caller_user_id, bot_usernames_json
                    FROM bot_only_messages
                    WHERE chat_id = ? AND message_id = ?
                    LIMIT 1
                    """,
                    (chat_id, reply_to_message_id),
                ).fetchall()
            else:
                rows = []

            matched = _find_bot_only_message(rows, normalized_username)
            if matched is None:
                rows = conn.execute(
                    """
                    SELECT chat_id, message_id, caller_user_id, bot_usernames_json
                    FROM bot_only_messages
                    WHERE chat_id = ?
                        AND message_id < ?
                        AND created_at >= ?
                    ORDER BY message_id DESC
                    """,
                    (
                        chat_id,
                        advertising_bot_message_id,
                        now - max(0, fallback_window_seconds),
                    ),
                ).fetchall()
                matched = _find_bot_only_message(rows, normalized_username)

            if matched is None:
                return None

            conn.execute(
                """
                UPDATE bot_only_messages
                SET ad_bot_confirmed = 1,
                    confirmed_bot_username = ?,
                    advertising_bot_message_id = ?,
                    confirmed_at = ?
                WHERE chat_id = ? AND message_id = ?
                """,
                (
                    normalized_username,
                    advertising_bot_message_id,
                    now,
                    matched["chat_id"],
                    matched["message_id"],
                ),
            )
            conn.commit()
            return int(matched["caller_user_id"])

    def has_prior_confirmed_ad_bot_invocation(
        self,
        chat_id: int,
        caller_user_id: int,
        before_message_id: int,
    ) -> bool:
        with self._locked_conn() as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM bot_only_messages
                WHERE chat_id = ?
                    AND caller_user_id = ?
                    AND ad_bot_confirmed = 1
                    AND message_id < ?
                LIMIT 1
                """,
                (chat_id, caller_user_id, before_message_id),
            ).fetchone()
        return row is not None

    def list_bot_only_message_ids(self, chat_id: int, caller_user_id: int) -> tuple[int, ...]:
        with self._locked_conn() as conn:
            rows = conn.execute(
                """
                SELECT message_id
                FROM bot_only_messages
                WHERE chat_id = ? AND caller_user_id = ?
                ORDER BY message_id ASC
                """,
                (chat_id, caller_user_id),
            ).fetchall()
        return tuple(int(row["message_id"]) for row in rows)

    def get_vote_session(self, session_id: int) -> VoteSession | None:
        with self._locked_conn() as conn:
            row = conn.execute(
                "SELECT * FROM vote_sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
        return _vote_session_from_row(row) if row is not None else None

    def list_vote_sessions_for_user(
        self,
        chat_id: int,
        user_id: int,
        *,
        statuses: tuple[str, ...] | None = None,
        limit: int = 50,
    ) -> tuple[VoteSession, ...]:
        params: list[Any] = [chat_id, user_id]
        status_clause = ""
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            status_clause = f" AND status IN ({placeholders})"
            params.extend(statuses)
        params.append(limit)

        with self._locked_conn() as conn:
            rows = conn.execute(
                f"""
                SELECT *
                FROM vote_sessions
                WHERE chat_id = ? AND suspect_user_id = ?
                    {status_clause}
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return tuple(_vote_session_from_row(row) for row in rows)

    def list_open_vote_sessions(self, limit: int = 50) -> tuple[VoteSession, ...]:
        with self._locked_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM vote_sessions WHERE status = 'open' ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return tuple(_vote_session_from_row(row) for row in rows)

    def expire_open_vote_sessions(self, limit: int = 100) -> tuple[VoteSession, ...]:
        now = _now()
        with self._locked_conn() as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM vote_sessions
                WHERE status = 'open' AND expires_at <= ?
                ORDER BY expires_at ASC
                LIMIT ?
                """,
                (now, limit),
            ).fetchall()
            if not rows:
                return ()

            ids = [row["id"] for row in rows]
            placeholders = ",".join("?" for _ in ids)
            conn.execute(
                f"""
                UPDATE vote_sessions
                SET status = 'expired_released', closed_at = ?
                WHERE status = 'open' AND id IN ({placeholders})
                """,
                (now, *ids),
            )
            conn.commit()

        return tuple(
            _vote_session_from_row(row, status="expired_released", closed_at=now) for row in rows
        )

    def record_vote_session_action(
        self,
        session_id: int,
        action: str,
        reason: str,
        confidence: float = 0.0,
        metadata: dict[str, Any] | None = None,
    ) -> int | None:
        with self._locked_conn() as conn:
            row = conn.execute(
                "SELECT * FROM vote_sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            if row is None:
                return None

            payload = {
                "vote_session_id": row["id"],
                "vote_message_id": row["vote_message_id"],
                "spam_votes": row["spam_votes"],
                "ham_votes": row["ham_votes"],
                "status": row["status"],
            }
            if metadata:
                payload.update(metadata)

            cursor = conn.execute(
                """
                INSERT INTO action_log (
                    chat_id, message_id, user_id, action, reason, confidence,
                    metadata_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["chat_id"],
                    row["original_message_id"],
                    row["suspect_user_id"],
                    action,
                    reason,
                    confidence,
                    json.dumps(payload, ensure_ascii=False),
                    _now(),
                ),
            )
            conn.commit()
            return int(cursor.lastrowid)

    def record_admin_notification(
        self,
        *,
        vote_session_id: int | None,
        action_log_id: int | None,
        notify_user_id: int,
        message_id: int,
        base_text: str,
    ) -> int:
        now = _now()
        with self._locked_conn() as conn:
            cursor = conn.execute(
                """
                INSERT INTO admin_notifications (
                    vote_session_id, action_log_id, notify_user_id, message_id,
                    base_text, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    vote_session_id,
                    action_log_id,
                    notify_user_id,
                    message_id,
                    base_text,
                    now,
                    now,
                ),
            )
            conn.commit()
            return int(cursor.lastrowid)

    def list_admin_notifications(self, vote_session_id: int) -> tuple[AdminNotification, ...]:
        with self._locked_conn() as conn:
            rows = conn.execute(
                """
                SELECT id, vote_session_id, action_log_id, notify_user_id, message_id,
                    base_text, created_at, updated_at
                FROM admin_notifications
                WHERE vote_session_id = ?
                ORDER BY id ASC
                """,
                (vote_session_id,),
            ).fetchall()

        return tuple(_admin_notification_from_row(row) for row in rows)

    def touch_admin_notification(self, notification_id: int) -> None:
        with self._locked_conn() as conn:
            conn.execute(
                "UPDATE admin_notifications SET updated_at = ? WHERE id = ?",
                (_now(), notification_id),
            )
            conn.commit()

    def adjust_reputation(self, chat_id: int, user_id: int, delta: float) -> None:
        now = _now()
        with self._locked_conn() as conn:
            conn.execute(
                """
                INSERT INTO user_reputation (
                    chat_id, user_id, reputation_score, first_seen_at, last_seen_at, messages_seen
                )
                VALUES (?, ?, ?, ?, ?, 0)
                ON CONFLICT(chat_id, user_id) DO UPDATE SET
                    reputation_score = max(0, min(100, user_reputation.reputation_score + ?)),
                    last_seen_at = excluded.last_seen_at
                """,
                (
                    chat_id,
                    user_id,
                    max(0, min(100, self._default_reputation + delta)),
                    now,
                    now,
                    delta,
                ),
            )
            conn.commit()

    def _locked_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("Database.connect() must be called before use")
        self._lock.acquire()
        return _LockedConnection(self._conn, self._lock)  # type: ignore[return-value]


class _LockedConnection:
    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock) -> None:
        self._conn = conn
        self._lock = lock

    def __enter__(self) -> sqlite3.Connection:
        return self._conn

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self._lock.release()


def _now() -> int:
    return int(time.time())


def _find_bot_only_message(
    rows: list[sqlite3.Row],
    normalized_username: str,
) -> sqlite3.Row | None:
    for row in rows:
        try:
            usernames = json.loads(row["bot_usernames_json"])
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(usernames, list):
            continue
        if normalized_username in {
            str(username).casefold().lstrip("@") for username in usernames
        }:
            return row
    return None


def _row_get(row: sqlite3.Row, key: str) -> Any:
    """sqlite3.Row has no .get(); index access raises IndexError for absent columns.

    Returns None when the column is missing so a VoteSession built from a SELECT that
    predates the detail_text column (or any partial projection) still constructs.
    """
    return row[key] if key in row.keys() else None


def _vote_session_from_row(
    row: sqlite3.Row,
    status: str | None = None,
    closed_at: int | None = None,
) -> VoteSession:
    return VoteSession(
        id=row["id"],
        chat_id=row["chat_id"],
        original_message_id=row["original_message_id"],
        vote_message_id=row["vote_message_id"],
        suspect_user_id=row["suspect_user_id"],
        skeleton_hash=row["skeleton_hash"],
        content_hash=row["content_hash"],
        status=status if status is not None else row["status"],
        spam_votes=row["spam_votes"],
        ham_votes=row["ham_votes"],
        reason=row["reason"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        closed_at=closed_at if closed_at is not None else row["closed_at"],
        detail_text=_row_get(row, "detail_text"),
    )


def _admin_notification_from_row(row: sqlite3.Row) -> AdminNotification:
    return AdminNotification(
        id=row["id"],
        vote_session_id=row["vote_session_id"],
        action_log_id=row["action_log_id"],
        notify_user_id=row["notify_user_id"],
        message_id=row["message_id"],
        base_text=row["base_text"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _sender_profile_from_row(row: sqlite3.Row) -> SenderProfile:
    is_premium = row["is_premium"]
    return SenderProfile(
        user_id=row["user_id"],
        username=row["username"],
        first_name=row["first_name"],
        last_name=row["last_name"],
        language_code=row["language_code"],
        is_bot=bool(row["is_bot"]),
        is_premium=None if is_premium is None else bool(is_premium),
        bio=row["bio"],
        bio_fetched_at=row["bio_fetched_at"],
        updated_at=row["updated_at"],
    )
