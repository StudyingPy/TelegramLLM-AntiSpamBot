"""Blind labelling queue and durable label set built on Jev observations."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from telegram_llm_antispam.db import Database
from telegram_llm_antispam.jev_store import SCHEMA as OBSERVATION_SCHEMA
from telegram_llm_antispam.label_set import (
    RANDOM_SAMPLE_PERCENT, LabelError, LabelSet, model_outcomes, queue_reasons,
)
from telegram_llm_antispam.webui.api import ApiRequest, WebUIApi
from telegram_llm_antispam.webui.auth import SessionStore

NOW = 2_000_000_000.0
DAY = 86400
CHAT = -1001234567890
HASH = "a" * 64
REVIEWER = 5439265612


def sampled(want: bool, start: int = 0) -> str:
    for number in range(start, start + 10_000):
        oid = f"{number:032x}"
        bucket = int(hashlib.sha256(oid.encode("utf-8")).hexdigest()[:8], 16) % 100
        if (bucket < RANDOM_SAMPLE_PERCENT) == want:
            return oid
    raise AssertionError("no id found")


def add_observation(path: Path, oid: str, *, created: float, message_id: int, text: str = "你好",
                    update_type: str = "message", user_id: int = 42, noul: float | None = 0.1,
                    mimo: bool = False, confidence: float = 0.9, action: str = "allow",
                    visual: dict | None = None, source: str = "baseline") -> None:
    record = {"state": {
        "raw_text": text,
        "sender_profile": {"display_name": "张三", "username": "zhangsan", "bio": "日结收米"},
        "links": [{"source": "text", "url": "https://t.me/example"}],
        "recent_messages": [{"text": "早上好", "age_seconds": 120}],
    }}
    jev = {"status": "ok", "noul": noul, "category": "earning"} if noul is not None else {"status": "error"}
    metadata = {"model_chain": {"decision_source": source}}
    if visual:
        metadata["visual_review"] = visual
    baseline = {"status": "ok", "metadata": metadata,
                "judgement": {"is_spam": mimo, "confidence": confidence, "category": "recruitment"}}
    final = {"action": action, "reason": "test"}
    conn = sqlite3.connect(path)
    with conn:
        conn.executescript(OBSERVATION_SCHEMA)
        conn.execute(
            "INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (oid, created, created + 30 * DAY, CHAT, message_id, user_id, update_type, HASH, "req",
             json.dumps(record, ensure_ascii=False), json.dumps(jev), json.dumps(baseline),
             json.dumps(final)),
        )
    conn.close()

IDS = {
    "released": "1" * 32, "disagree": "2" * 32, "visual": "3" * 32, "review": "4" * 32,
    "join": "5" * 32, "plain": sampled(False, 100), "sample": sampled(True, 100),
}


class World:
    def __init__(self, tmp_path: Path):
        self.observations = tmp_path / "jev-observations.db"
        self.moderation = tmp_path / "bot.sqlite"
        self.labels_path = tmp_path / "label-set.db"
        db = Database(self.moderation)
        db.connect()
        db.migrate()
        db.close()
        add_observation(self.observations, IDS["released"], created=NOW - 5 * 3600, message_id=1,
                        user_id=11, noul=0.9, mimo=True, action="withdraw_vote", text="加我私聊有福利")
        add_observation(self.observations, IDS["disagree"], created=NOW - 4 * 3600, message_id=2,
                        user_id=7, noul=0.8, mimo=False, confidence=0.35, text="有没有人能收米 一天一万")
        add_observation(self.observations, IDS["visual"], created=NOW - 3 * 3600, message_id=3,
                        user_id=13, noul=0.1, mimo=True, action="ban",
                        visual={"status": "ok", "message_is_promotional": True,
                                "profile_has_advertising": False,
                                "evidence": [{"source": "photo", "text": "扫码进群"}]})
        add_observation(self.observations, IDS["review"], created=NOW - 2 * 3600, message_id=4,
                        user_id=14, noul=0.2, mimo=False, action="review", text="1")
        add_observation(self.observations, IDS["join"], created=NOW - 1800, message_id=0,
                        update_type="new_chat_member", user_id=8, noul=0.9, text="")
        add_observation(self.observations, IDS["plain"], created=NOW - 3600, message_id=5, user_id=15)
        add_observation(self.observations, IDS["sample"], created=NOW - 5400, message_id=6, user_id=16)
        conn = sqlite3.connect(self.moderation)
        with conn:
            conn.execute(
                "INSERT INTO vote_sessions(chat_id, original_message_id, status, reason, created_at, "
                "expires_at) VALUES(?,?,?,?,?,?)",
                (CHAT, 1, "released", "test", int(NOW - 5 * 3600), int(NOW)),
            )
            for user_id in (7, 8):
                conn.execute(
                    "INSERT INTO action_log(chat_id, user_id, action, reason, confidence, created_at) "
                    "VALUES(?,?,?,?,?,?)", (CHAT, user_id, "admin_banned_user", "test", 1.0, int(NOW - 600)),
                )
        conn.close()
        self.clock = [NOW]
        self.labels = LabelSet(self.observations, self.moderation, self.labels_path,
                               clock=lambda: self.clock[0])

    def save(self, key, message_label="spam", profile_label="ham", *, sufficient=True, payload=HASH):
        return self.labels.save(IDS[key], payload_hash=payload, reviewer_id=REVIEWER,
                                message_label=message_label, profile_label=profile_label,
                                evidence_sufficient=sufficient, note="")


@pytest.fixture
def world(tmp_path):
    environment = World(tmp_path)
    yield environment
    environment.labels.close()

def test_queue_orders_informative_messages_and_skips_joins_and_unsampled(world):
    items, total = world.labels.list_pending()
    assert [item["id"] for item in items] == [
        IDS["released"], IDS["disagree"], IDS["visual"], IDS["review"], IDS["sample"]]
    assert total == 5
    summary = world.labels.summary()
    assert summary["pending_by_reason"] == {
        "admin_released": 1, "model_disagreement": 1, "allow_then_banned": 1,
        "visual_enforced": 1, "low_confidence_review": 1, "random_sample": 1}
    assert world.labels.list_pending(offset=1, limit=1)[0][0]["id"] == IDS["disagree"]


def test_queue_keeps_two_representatives_per_user_including_labeled(world):
    chatter = [f"{number:032x}" for number in range(0xc0, 0xc5)]
    for index, oid in enumerate(chatter):
        add_observation(world.observations, oid, created=NOW - 900 - index, message_id=50 + index,
                        user_id=7, text=f"晚上了{index}")
    ids = [item["id"] for item in world.labels.list_pending(limit=50)[0]]
    assert sum(1 for oid in ids if oid in chatter or oid == IDS["disagree"]) == 2
    assert IDS["disagree"] in ids
    summary = world.labels.summary()
    assert summary["pending_total"] == 6 and summary["pending_hidden_same_user"] == 4
    world.save("disagree", "spam", "spam")
    ids = [item["id"] for item in world.labels.list_pending(limit=50)[0]]
    assert sum(1 for oid in ids if oid in chatter) == 1


def test_disagreement_ignores_visual_and_join_rows_and_jev_only_hides_mimo():
    outcomes = model_outcomes({"status": "ok", "noul": 0.9}, {
        "status": "ok", "judgement": {"is_spam": False, "confidence": 0.8},
        "metadata": {"model_chain": {"decision_source": "jev_only"}}}, {"action": "review"})
    assert outcomes["mimo_is_spam"] is None and outcomes["jev_noul"] == 0.9
    visual = {**outcomes, "mimo_is_spam": False, "visual_status": "ok"}
    assert "model_disagreement" not in queue_reasons(
        "0" * 32, "message", visual, released=False, later_banned=False)
    plain = {**outcomes, "mimo_is_spam": False}
    assert "model_disagreement" not in queue_reasons(
        "0" * 32, "new_chat_member", plain, released=False, later_banned=True)
    assert queue_reasons("0" * 32, "message", plain, released=False, later_banned=True)[:2] == [
        "model_disagreement", "allow_then_banned"]


def test_detail_is_blind_until_a_label_is_saved(world):
    detail = world.labels.get(IDS["disagree"])
    assert detail["label"] is None and detail["reveal"] is None
    assert detail["view"]["text"] == "有没有人能收米 一天一万"
    assert detail["view"]["profile"]["bio"] == "日结收米"
    assert detail["link"] == "https://t.me/c/1234567890/2"
    dumped = json.dumps(detail, ensure_ascii=False)
    for secret in ("noul", "is_spam", "confidence", "decision_source", "allow", "earning",
                   "recruitment", "model_disagreement"):
        assert secret not in dumped, secret
    visual = world.labels.get(IDS["visual"])["view"]
    assert visual["visual_transcripts"] == [{"source": "photo", "text": "扫码进群"}]
    assert "message_is_promotional" not in json.dumps(visual)

def test_save_validates_and_snapshot_survives_observation_expiry(world):
    with pytest.raises(LabelError) as error:
        world.save("disagree", payload="b" * 64)
    assert error.value.code == "observation_changed"
    for bad in ({"message_label": "maybe"}, {"profile_label": "spam?"}):
        with pytest.raises(LabelError) as error:
            world.save("disagree", **bad)
        assert error.value.code == "invalid_label"
    with pytest.raises(LabelError):
        world.labels.save(IDS["disagree"], payload_hash=HASH, reviewer_id=REVIEWER,
                          message_label="spam", profile_label="ham", evidence_sufficient="yes",
                          note="")
    with pytest.raises(LabelError):
        world.labels.save(IDS["disagree"], payload_hash=HASH, reviewer_id=REVIEWER,
                          message_label="spam", profile_label="ham", evidence_sufficient=True,
                          note="长" * 501)
    with pytest.raises(LabelError) as error:
        world.labels.save("f" * 32, payload_hash=HASH, reviewer_id=REVIEWER, message_label="spam",
                          profile_label="ham", evidence_sufficient=True, note="")
    assert error.value.code == "observation_not_found"

    saved = world.save("disagree", "spam", "spam")
    assert saved["label"]["revision"] == 1
    assert saved["reveal"]["jev_noul"] == 0.8 and saved["reveal"]["mimo_is_spam"] is False
    assert saved["reveal"]["queue_reasons"] == ["model_disagreement", "allow_then_banned"]
    assert IDS["disagree"] not in [item["id"] for item in world.labels.list_pending()[0]]
    assert world.labels.list_labeled()[0][0]["message_label"] == "spam"

    world.clock[0] = NOW + 31 * DAY
    assert world.labels.list_pending() == ([], 0)
    assert world.labels.get(IDS["review"]) is None
    kept = world.labels.get(IDS["disagree"])
    assert kept["view"]["text"] == "有没有人能收米 一天一万"
    updated = world.save("disagree", "ham", "not_applicable")
    assert updated["label"]["revision"] == 2 and updated["label"]["message_label"] == "ham"
    assert updated["reveal"]["queue_reasons"] == ["model_disagreement", "allow_then_banned"]
    assert world.labels.summary()["labeled_total"] == 1


def test_metrics_use_sufficient_message_labels_and_split_visual_rows(world):
    world.save("released", "spam")
    world.save("disagree", "spam")
    world.save("review", "ham")
    world.save("visual", "ham")
    world.save("sample", "spam", sufficient=False)
    world.save("join", "unknown", "spam")
    metrics = world.labels.summary()["metrics"]
    text_only = metrics["text_only"]
    assert (text_only["jev"]["tp"], text_only["jev"]["tn"], text_only["jev"]["recall"]) == (2, 1, 1.0)
    assert (text_only["mimo"]["tp"], text_only["mimo"]["fn"], text_only["mimo"]["recall"]) == (1, 1, 0.5)
    assert text_only["system"]["recall"] == 0.5 and text_only["system"]["fp"] == 0
    visual = metrics["visual"]
    assert visual["jev"]["tn"] == 1 and visual["mimo"]["fp"] == 1 and visual["system"]["fp"] == 1
    assert metrics["all"]["jev"]["n"] == 4

def _api(world_or_none, tmp_path):
    db = Database(tmp_path / "webui.sqlite")
    db.connect()
    db.migrate()
    sessions = SessionStore(idle_ttl_seconds=1800)
    api = WebUIApi(db=db, bot_token="123456:TEST", reviewer_user_id=REVIEWER,
                   init_data_max_age_seconds=600, sessions=sessions,
                   labels=world_or_none.labels if world_or_none else None)
    return db, api, sessions.create(REVIEWER)


def _call(api, method, path, token, body=None, query=""):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    payload = b""
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    return api.handle(ApiRequest(method, path, query, headers, payload))


def test_label_api_requires_session_and_round_trips_a_blind_label(world, tmp_path):
    db, api, token = _api(world, tmp_path)
    try:
        item_path = f"/api/labels/items/{IDS['disagree']}"
        for method, path in (("GET", "/api/labels/summary"), ("GET", "/api/labels/queue"),
                             ("GET", "/api/labels/done"), ("GET", item_path), ("POST", item_path)):
            assert _call(api, method, path, None, body={} if method == "POST" else None).status == 401
        queue = _call(api, "GET", "/api/labels/queue", token, query="limit=2").json()
        assert queue["total"] == 5 and len(queue["items"]) == 2
        item = _call(api, "GET", item_path, token).json()["item"]
        assert item["reveal"] is None
        bad = _call(api, "POST", item_path, token, body={"payload_hash": "xyz"})
        assert bad.status == 400
        stale = _call(api, "POST", item_path, token, body={
            "payload_hash": "b" * 64, "message_label": "spam", "profile_label": "ham",
            "evidence_sufficient": True, "note": ""})
        assert stale.status == 409 and stale.json()["error"]["code"] == "observation_changed"
        saved = _call(api, "POST", item_path, token, body={
            "payload_hash": item["payload_hash"], "message_label": "spam", "profile_label": "ham",
            "evidence_sufficient": True, "note": "无链接收米"})
        assert saved.status == 200
        assert saved.json()["item"]["reveal"]["jev_noul"] == 0.8
        assert _call(api, "GET", "/api/labels/done", token).json()["total"] == 1
        assert _call(api, "GET", "/api/labels/items/" + "f" * 32, token).status == 404
        page = _call(api, "GET", "/label.html", None)
        assert page.status == 200 and "标注台" in page.body.decode("utf-8")
        script = _call(api, "GET", "/static/label.js", None).body.decode("utf-8")
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            assert sink not in script, sink
    finally:
        db.close()


def test_label_api_is_unavailable_without_a_label_set(tmp_path):
    db, api, token = _api(None, tmp_path)
    try:
        response = _call(api, "GET", "/api/labels/summary", token)
        assert response.status == 503 and response.json()["error"]["code"] == "labels_unavailable"
    finally:
        db.close()
