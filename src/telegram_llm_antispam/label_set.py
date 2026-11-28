"""Human labelling queue on top of short-lived Jev observations, with a durable label set.

Observations keep plaintext model inputs only for ``JEV_RETENTION_DAYS``. The queue is
computed on demand from that store, prioritised by how informative each message is for
judging the models. Only messages a reviewer actually labels are copied, together with
their frozen model inputs and outputs, into a separate SQLite file that does not expire.

The labelling view is blind: it exposes what the models were shown, never their answers,
the queue reason or the final moderation outcome. Those are revealed after saving.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

QUEUE_REASONS = (
    "admin_released",
    "model_disagreement",
    "allow_then_banned",
    "visual_enforced",
    "low_confidence_review",
    "random_sample",
)
MESSAGE_LABELS = ("spam", "ham", "unknown")
PROFILE_LABELS = ("spam", "ham", "unknown", "not_applicable")
RANDOM_SAMPLE_PERCENT = 5
MAX_PENDING_PER_USER = 2
LATER_BAN_WINDOW_SECONDS = 48 * 3600
MAX_NOTE_CHARS = 500
JOIN = "new_chat_member"
BAN_ACTIONS = (
    "ban", "auto_banned_user", "admin_banned_user", "catchup_banned_user", "vote_confirmed_spam",
    "external_ban_closed_vote",
)

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS labels (
 observation_id TEXT PRIMARY KEY,
 observed_at REAL NOT NULL, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
 user_id INTEGER, update_type TEXT NOT NULL, payload_hash TEXT NOT NULL,
 queue_reasons TEXT NOT NULL, record_json TEXT NOT NULL, jev_json TEXT NOT NULL,
 baseline_json TEXT NOT NULL, final_json TEXT NOT NULL,
 reviewer_id INTEGER NOT NULL, message_label TEXT NOT NULL, profile_label TEXT NOT NULL,
 evidence_sufficient INTEGER NOT NULL, note TEXT NOT NULL,
 first_labeled_at REAL NOT NULL, labeled_at REAL NOT NULL, revision INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS labels_labeled_at ON labels(labeled_at);
"""


class LabelError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _loads(value: str | None) -> dict:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _readonly(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def model_outcomes(jev: dict, baseline: dict, final: dict) -> dict[str, Any]:
    """Normalise the stored model answers; MiMo is unknown when Jev decided alone."""
    noul = jev.get("noul") if jev.get("status") == "ok" else None
    metadata = baseline.get("metadata") if isinstance(baseline.get("metadata"), dict) else {}
    chain = metadata.get("model_chain") if isinstance(metadata.get("model_chain"), dict) else {}
    judgement = baseline.get("judgement") if isinstance(baseline.get("judgement"), dict) else {}
    source = chain.get("decision_source")
    mimo_ok = baseline.get("status") == "ok" and bool(judgement) and source != "jev_only"
    visual = metadata.get("visual_review") if isinstance(metadata.get("visual_review"), dict) else None
    return {
        "jev_noul": noul if isinstance(noul, (int, float)) else None,
        "jev_category": jev.get("category"),
        "mimo_is_spam": judgement.get("is_spam") if mimo_ok else None,
        "mimo_confidence": judgement.get("confidence") if mimo_ok else None,
        "mimo_category": judgement.get("category") if mimo_ok else None,
        "decision_source": source,
        "visual_status": visual.get("status") if visual else None,
        "visual_message_promotional": visual.get("message_is_promotional") if visual else None,
        "visual_profile_advertising": visual.get("profile_has_advertising") if visual else None,
        "final_action": final.get("action"),
        "final_reason": final.get("reason"),
    }


def queue_reasons(
    observation_id: str, update_type: str, outcomes: dict[str, Any], *,
    released: bool, later_banned: bool,
) -> list[str]:
    reasons = []
    is_join = update_type == JOIN
    action = outcomes["final_action"]
    noul, mimo = outcomes["jev_noul"], outcomes["mimo_is_spam"]
    if released:
        reasons.append("admin_released")
    if (not is_join and outcomes["visual_status"] is None and noul is not None
            and mimo is not None and (noul >= 0.5) != bool(mimo)):
        reasons.append("model_disagreement")
    if not is_join and action in {"allow", "review"} and later_banned:
        reasons.append("allow_then_banned")
    if outcomes["visual_status"] == "ok" and action in {"ban", "withdraw_vote"}:
        reasons.append("visual_enforced")
    if action == "review":
        reasons.append("low_confidence_review")
    if not reasons and update_type == "message":
        bucket = int(hashlib.sha256(observation_id.encode("utf-8")).hexdigest()[:8], 16) % 100
        if bucket < RANDOM_SAMPLE_PERCENT:
            reasons.append("random_sample")
    return reasons


def _priority(reasons: list[str]) -> int:
    return min(QUEUE_REASONS.index(reason) for reason in reasons)


def telegram_link(chat_id: int, message_id: int) -> str | None:
    text = str(chat_id)
    if not text.startswith("-100") or message_id <= 0:
        return None
    return f"https://t.me/c/{text[4:]}/{message_id}"


def _text(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    value = str(value)
    return value[:limit] if value.strip() else None


def blind_view(record: dict, baseline: dict) -> dict[str, Any]:
    """What the models were shown, without any model answer or moderation outcome."""
    state = record.get("state") if isinstance(record.get("state"), dict) else {}
    profile = state.get("sender_profile") if isinstance(state.get("sender_profile"), dict) else {}
    channel = state.get("personal_chat") if isinstance(state.get("personal_chat"), dict) else None
    og = state.get("og_preview") if isinstance(state.get("og_preview"), dict) else None
    edited = state.get("edited_from") if isinstance(state.get("edited_from"), dict) else None
    visual_context = state.get("visual_context") if isinstance(state.get("visual_context"), dict) else None
    metadata = baseline.get("metadata") if isinstance(baseline.get("metadata"), dict) else {}
    visual = metadata.get("visual_review") if isinstance(metadata.get("visual_review"), dict) else {}
    evidence = visual.get("evidence") if isinstance(visual.get("evidence"), list) else []
    images = visual_context.get("images") if visual_context and isinstance(
        visual_context.get("images"), list) else []
    return {
        "text": _text(state.get("raw_text"), 4000),
        "text_truncated": bool(record.get("text_truncated_for_models")),
        "profile": {
            "display_name": _text(profile.get("display_name"), 200),
            "username": _text(profile.get("username"), 100),
            "bio": _text(profile.get("bio"), 500),
            "is_bot": bool(profile.get("is_bot")),
            "is_premium": bool(profile.get("is_premium")),
        } if profile else None,
        "personal_chat": {
            "title": _text(channel.get("title"), 300),
            "username": _text(channel.get("username"), 100),
            "messages": [str(item)[:1200] for item in channel.get("messages", [])[:3]]
            if isinstance(channel.get("messages"), list) else [],
        } if channel else None,
        "og_preview": {
            key: _text(og.get(key), 1000) for key in ("url", "final_url", "title", "description")
        } if og else None,
        "links": [
            {"source": _text(link.get("source"), 40), "url": _text(link.get("url"), 500)}
            for link in state.get("links", [])[:20] if isinstance(link, dict)
        ] if isinstance(state.get("links"), list) else [],
        "edited_from": _text(edited.get("text"), 4000) if edited else None,
        "recent_messages": [
            {"text": _text(item.get("text"), 800), "age_seconds": item.get("age_seconds")}
            for item in state.get("recent_messages", [])[:6] if isinstance(item, dict)
        ] if isinstance(state.get("recent_messages"), list) else [],
        "visual_sources": sorted({
            str(image.get("source")) for image in images
            if isinstance(image, dict) and image.get("source")
        }),
        "visual_transcripts": [
            {"source": _text(item.get("source"), 40), "text": _text(item.get("text"), 600)}
            for item in evidence[:12] if isinstance(item, dict)
        ],
    }


class LabelSet:
    def __init__(self, observation_path: Path, moderation_path: Path, label_path: Path,
                 clock: Any = None) -> None:
        label_path = Path(label_path)
        if label_path.resolve() in {Path(observation_path).resolve(), Path(moderation_path).resolve()}:
            raise ValueError("The label set must use its own database file")
        self._observation_path = Path(observation_path)
        self._moderation_path = Path(moderation_path)
        self._clock = clock or time.time
        self._lock = threading.RLock()
        label_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(label_path, timeout=5, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        try:
            os.chmod(label_path, 0o600)
        except OSError:
            pass

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _moderation_context(self, since: float) -> tuple[set, dict]:
        released: set[tuple[int, int]] = set()
        bans: dict[tuple[int, int], list[float]] = defaultdict(list)
        if not self._moderation_path.exists():
            return released, bans
        conn = _readonly(self._moderation_path)
        try:
            for row in conn.execute(
                "SELECT chat_id, original_message_id FROM vote_sessions "
                "WHERE status='released' AND created_at>=?", (since - 86400,),
            ):
                released.add((row[0], row[1]))
            marks = ",".join("?" for _ in BAN_ACTIONS)
            for row in conn.execute(
                f"SELECT chat_id, user_id, created_at FROM action_log "
                f"WHERE created_at>=? AND action IN ({marks})", (since, *BAN_ACTIONS),
            ):
                bans[(row[0], row[1])].append(row[2])
        finally:
            conn.close()
        return released, bans

    def _observation_rows(self, observation_id: str | None = None) -> list[sqlite3.Row]:
        if not self._observation_path.exists():
            return []
        conn = _readonly(self._observation_path)
        try:
            sql = (
                "SELECT id, created_at, chat_id, message_id, user_id, update_type, payload_hash, "
                "jev_json, baseline_json, final_json, "
                "substr(json_extract(record_json, '$.state.raw_text'), 1, 80) AS preview "
                "FROM observations WHERE expires_at>? AND jev_json IS NOT NULL "
                "AND baseline_json IS NOT NULL AND final_json IS NOT NULL"
            )
            params: tuple = (self._clock(),)
            if observation_id is not None:
                sql += " AND id=?"
                params += (observation_id,)
            return conn.execute(sql + " ORDER BY created_at DESC", params).fetchall()
        finally:
            conn.close()

    def _labeled_ids(self) -> set[str]:
        with self._lock:
            return {row[0] for row in self._conn.execute("SELECT observation_id FROM labels")}

    def _with_reasons(self, rows: list[sqlite3.Row]) -> list[tuple[sqlite3.Row, dict, list[str]]]:
        if not rows:
            return []
        released, bans = self._moderation_context(min(row["created_at"] for row in rows))
        result = []
        for row in rows:
            outcomes = model_outcomes(
                _loads(row["jev_json"]), _loads(row["baseline_json"]), _loads(row["final_json"]))
            later_banned = any(
                row["created_at"] < banned_at <= row["created_at"] + LATER_BAN_WINDOW_SECONDS
                for banned_at in bans.get((row["chat_id"], row["user_id"]), ())
            )
            reasons = queue_reasons(
                row["id"], row["update_type"], outcomes,
                released=(row["chat_id"], row["message_id"]) in released,
                later_banned=later_banned,
            )
            result.append((row, outcomes, reasons))
        return result

    def _pending_with_hidden(self) -> tuple[list[tuple[sqlite3.Row, dict, list[str]]], int]:
        """Prioritised queue keeping a few representatives per user.

        One chatter account can produce dozens of near-identical rows (e.g. every
        allowed line of a later-banned user); showing them all would bias both the
        labelling effort and the metrics towards that single account.
        """
        labeled = self._labeled_ids()
        per_user = Counter(
            (row["chat_id"], row["user_id"]) for row in self._labeled_rows_users()
        )
        rows = [row for row in self._observation_rows() if row["id"] not in labeled]
        pending = [item for item in self._with_reasons(rows) if item[2]]
        pending.sort(key=lambda item: (_priority(item[2]), -item[0]["created_at"]))
        kept, hidden = [], 0
        for item in pending:
            key = (item[0]["chat_id"], item[0]["user_id"])
            if item[0]["user_id"] is not None and per_user[key] >= MAX_PENDING_PER_USER:
                hidden += 1
                continue
            per_user[key] += 1
            kept.append(item)
        return kept, hidden

    def _pending(self) -> list[tuple[sqlite3.Row, dict, list[str]]]:
        return self._pending_with_hidden()[0]

    def _labeled_rows_users(self) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute("SELECT chat_id, user_id FROM labels").fetchall()

    def list_pending(self, *, offset: int = 0, limit: int = 20) -> tuple[list[dict], int]:
        pending = self._pending()
        items = [
            {
                "id": row["id"],
                "observed_at": int(row["created_at"]),
                "update_type": row["update_type"],
                "preview": row["preview"] or "",
            }
            for row, _outcomes, _reasons in pending[offset:offset + limit]
        ]
        return items, len(pending)

    def list_labeled(self, *, offset: int = 0, limit: int = 20) -> tuple[list[dict], int]:
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM labels").fetchone()[0]
            rows = self._conn.execute(
                "SELECT observation_id, observed_at, update_type, message_label, profile_label, "
                "evidence_sufficient, labeled_at, "
                "substr(json_extract(record_json, '$.state.raw_text'), 1, 80) AS preview "
                "FROM labels ORDER BY labeled_at DESC LIMIT ? OFFSET ?", (limit, offset),
            ).fetchall()
        return [
            {
                "id": row["observation_id"],
                "observed_at": int(row["observed_at"]),
                "update_type": row["update_type"],
                "preview": row["preview"] or "",
                "message_label": row["message_label"],
                "profile_label": row["profile_label"],
                "evidence_sufficient": bool(row["evidence_sufficient"]),
                "labeled_at": int(row["labeled_at"]),
            }
            for row in rows
        ], total

    def _stored(self, observation_id: str) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM labels WHERE observation_id=?", (observation_id,)
            ).fetchone()

    def _live_record(self, observation_id: str) -> tuple[dict, dict] | None:
        if not self._observation_path.exists():
            return None
        conn = _readonly(self._observation_path)
        try:
            row = conn.execute(
                "SELECT * FROM observations WHERE id=? AND expires_at>?",
                (observation_id, self._clock()),
            ).fetchone()
        finally:
            conn.close()
        return (dict(row), _loads(row["record_json"])) if row else None

    def get(self, observation_id: str) -> dict[str, Any] | None:
        stored = self._stored(observation_id)
        if stored is not None:
            return self._detail(dict(stored), _loads(stored["record_json"]), stored)
        live = self._live_record(observation_id)
        if live is None or not live[0].get("final_json"):
            return None
        return self._detail(live[0], live[1], None)

    @staticmethod
    def _detail(row: dict, record: dict, stored: sqlite3.Row | None) -> dict[str, Any]:
        baseline = _loads(row.get("baseline_json"))
        observed_at = row.get("created_at", row.get("observed_at"))
        detail = {
            "id": row.get("id", row.get("observation_id")),
            "observed_at": int(observed_at or 0),
            "update_type": row["update_type"],
            "payload_hash": row["payload_hash"],
            "link": telegram_link(row["chat_id"], row["message_id"]),
            "view": blind_view(record, baseline),
            "label": None,
            "reveal": None,
        }
        if stored is not None:
            detail["label"] = {
                "message_label": stored["message_label"],
                "profile_label": stored["profile_label"],
                "evidence_sufficient": bool(stored["evidence_sufficient"]),
                "note": stored["note"],
                "labeled_at": int(stored["labeled_at"]),
                "revision": stored["revision"],
            }
            detail["reveal"] = {
                **model_outcomes(_loads(stored["jev_json"]), baseline, _loads(stored["final_json"])),
                "queue_reasons": json.loads(stored["queue_reasons"]),
            }
        return detail

    def save(self, observation_id: str, *, payload_hash: str, reviewer_id: int,
             message_label: str, profile_label: str, evidence_sufficient: bool,
             note: str) -> dict[str, Any]:
        if message_label not in MESSAGE_LABELS or profile_label not in PROFILE_LABELS:
            raise LabelError("invalid_label")
        if type(evidence_sufficient) is not bool or not isinstance(note, str) \
                or len(note) > MAX_NOTE_CHARS:
            raise LabelError("invalid_label")
        now = self._clock()
        live = self._live_record(observation_id)
        stored = self._stored(observation_id)
        if live is not None and live[0].get("final_json"):
            row = live[0]
            if row["payload_hash"] != payload_hash:
                raise LabelError("observation_changed")
            reasons = self._with_reasons([row])[0][2]
            snapshot = (
                observation_id, row["created_at"], row["chat_id"], row["message_id"],
                row["user_id"], row["update_type"], row["payload_hash"], json.dumps(reasons),
                row["record_json"], row["jev_json"] or "{}", row["baseline_json"] or "{}",
                row["final_json"] or "{}",
            )
        elif stored is not None:
            if stored["payload_hash"] != payload_hash:
                raise LabelError("observation_changed")
            snapshot = None
        else:
            raise LabelError("observation_not_found")
        values = (reviewer_id, message_label, profile_label, int(evidence_sufficient), note.strip())
        with self._lock, self._conn:
            if stored is None:
                self._conn.execute(
                    "INSERT INTO labels VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
                    (*snapshot, *values, now, now),
                )
            else:
                self._conn.execute(
                    "UPDATE labels SET reviewer_id=?, message_label=?, profile_label=?, "
                    "evidence_sufficient=?, note=?, labeled_at=?, revision=revision+1 "
                    "WHERE observation_id=?",
                    (*values, now, observation_id),
                )
        return self.get(observation_id)

    def summary(self) -> dict[str, Any]:
        pending, hidden = self._pending_with_hidden()
        by_reason: Counter = Counter()
        for _row, _outcomes, reasons in pending:
            by_reason.update(reasons)
        with self._lock:
            rows = self._conn.execute(
                "SELECT update_type, message_label, profile_label, evidence_sufficient, "
                "jev_json, baseline_json, final_json FROM labels"
            ).fetchall()
        return {
            "pending_total": len(pending),
            "pending_hidden_same_user": hidden,
            "pending_by_reason": {reason: by_reason.get(reason, 0) for reason in QUEUE_REASONS},
            "labeled_total": len(rows),
            "message_labels": dict(Counter(row["message_label"] for row in rows)),
            "profile_labels": dict(Counter(row["profile_label"] for row in rows)),
            "metrics": message_metrics(rows),
            "server_time": int(self._clock()),
        }


def _confusion(pairs: list[tuple[bool, bool]]) -> dict[str, Any]:
    tp = sum(1 for gold, pred in pairs if gold and pred)
    fp = sum(1 for gold, pred in pairs if not gold and pred)
    fn = sum(1 for gold, pred in pairs if gold and not pred)
    tn = sum(1 for gold, pred in pairs if not gold and not pred)
    return {
        "n": len(pairs), "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "recall": round(tp / (tp + fn), 3) if tp + fn else None,
        "precision": round(tp / (tp + fp), 3) if tp + fp else None,
        "false_positive_rate": round(fp / (fp + tn), 3) if fp + tn else None,
    }


def message_metrics(rows: list[Any]) -> dict[str, dict[str, Any]]:
    """Message-level confusion on sufficient spam/ham labels; joins are profile tasks."""
    groups: dict[str, dict[str, list[tuple[bool, bool]]]] = {
        scope: {"jev": [], "mimo": [], "system": []} for scope in ("all", "text_only", "visual")
    }
    for row in rows:
        if row["update_type"] == JOIN or row["message_label"] not in {"spam", "ham"} \
                or not row["evidence_sufficient"]:
            continue
        gold = row["message_label"] == "spam"
        outcomes = model_outcomes(
            _loads(row["jev_json"]), _loads(row["baseline_json"]), _loads(row["final_json"]))
        scopes = ("all", "visual" if outcomes["visual_status"] else "text_only")
        predictions = {
            "jev": None if outcomes["jev_noul"] is None else outcomes["jev_noul"] >= 0.5,
            "mimo": outcomes["mimo_is_spam"],
            "system": outcomes["final_action"] in {"ban", "withdraw_vote"},
        }
        for scope in scopes:
            for model, prediction in predictions.items():
                if prediction is not None:
                    groups[scope][model].append((gold, bool(prediction)))
    return {
        scope: {model: _confusion(pairs) for model, pairs in models.items()}
        for scope, models in groups.items()
    }
