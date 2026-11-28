from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from telegram_llm_antispam.config import Settings
from telegram_llm_antispam.db import Database
from telegram_llm_antispam.features import build_message_features
from telegram_llm_antispam.models import (
    ActionResult,
    DecisionAction,
    LocalDecision,
    UserContext,
    VoteSession,
)
from telegram_llm_antispam.notifications import (
    _format_llm_section,
    notify_admins,
    review_card_text,
    update_vote_notifications,
)
from test_llm import _settings


class FakeBot:
    def __init__(self) -> None:
        self.messages: list[tuple[int, str, object]] = []
        self.edits: list[tuple[int, int, str, object]] = []
        self.next_message_id = 100

    async def send_message(self, user_id: int, text: str, reply_markup=None) -> None:
        self.messages.append((user_id, text, reply_markup))
        self.next_message_id += 1
        return SimpleNamespace(message_id=self.next_message_id)

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup=None,
    ) -> None:
        self.edits.append((chat_id, message_id, text, reply_markup))


def _db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "bot.db")
    db.connect()
    db.migrate()
    return db


def _settings_with_admins() -> Settings:
    settings = _settings()
    return Settings(
        bot_token=settings.bot_token,
        database_path=Path(":memory:"),
        log_level=settings.log_level,
        admin_user_ids=(100,),
        admin_notify_user_ids=(101,),
        allowed_chat_ids=(),
        require_allowed_chat=True,
        whitelist_domains=settings.whitelist_domains,
        whitelisted_user_ids=settings.whitelisted_user_ids,
        vote_min_confirmations=settings.vote_min_confirmations,
        vote_timeout_seconds=settings.vote_timeout_seconds,
        vote_sweep_interval_seconds=settings.vote_sweep_interval_seconds,
        vote_expired_message_ttl_seconds=settings.vote_expired_message_ttl_seconds,
        low_reputation_threshold=settings.low_reputation_threshold,
        high_reputation_threshold=settings.high_reputation_threshold,
        reputation_ban_threshold=settings.reputation_ban_threshold,
        default_reputation=settings.default_reputation,
        spam_reputation_penalty=settings.spam_reputation_penalty,
        ham_reputation_reward=settings.ham_reputation_reward,
        normal_message_reputation_reward=settings.normal_message_reputation_reward,
        repeat_window_seconds=settings.repeat_window_seconds,
        repeat_min_distinct_senders=settings.repeat_min_distinct_senders,
        fingerprint_review_weight=settings.fingerprint_review_weight,
        fingerprint_ban_weight=settings.fingerprint_ban_weight,
        llm_fingerprint_initial_weight=settings.llm_fingerprint_initial_weight,
        vote_confirmed_fingerprint_weight=settings.vote_confirmed_fingerprint_weight,
        fingerprint_false_positive_penalty=settings.fingerprint_false_positive_penalty,
        fingerprint_hit_weight_increment=settings.fingerprint_hit_weight_increment,
        fingerprint_hit_weight_cap=settings.fingerprint_hit_weight_cap,
        llm_review_threshold=settings.llm_review_threshold,
        llm_ban_threshold=settings.llm_ban_threshold,
        newapi_base_url=settings.newapi_base_url,
        newapi_api_key=settings.newapi_api_key,
        newapi_model=settings.newapi_model,
        newapi_timeout_seconds=settings.newapi_timeout_seconds,
        newapi_temperature=settings.newapi_temperature,
        newapi_max_tokens=settings.newapi_max_tokens,
        preview_punctuation_confidence=settings.preview_punctuation_confidence,
        new_user_link_confidence=settings.new_user_link_confidence,
        og_fetch_enabled=settings.og_fetch_enabled,
        og_short_text_max_chars=settings.og_short_text_max_chars,
        og_fetch_timeout_seconds=settings.og_fetch_timeout_seconds,
        og_fetch_max_bytes=settings.og_fetch_max_bytes,
        og_fetch_max_text_chars=settings.og_fetch_max_text_chars,
        og_fetch_max_redirects=settings.og_fetch_max_redirects,
        profile_bio_fetch_enabled=settings.profile_bio_fetch_enabled,
        profile_bio_cache_ttl_seconds=settings.profile_bio_cache_ttl_seconds,
    )


def test_notify_admins_sends_one_combined_record_with_admin_ban_button(tmp_path):
    db = _db(tmp_path)
    bot = FakeBot()
    try:
        message = SimpleNamespace(
            message_id=7,
            chat=SimpleNamespace(id=-100123),
            from_user=SimpleNamespace(id=42),
            text=". https://spam.example",
        )
        context = UserContext(chat_id=-100123, user_id=42, reputation_score=20, messages_seen=0)
        features = build_message_features(message, context)
        features.metadata["sender_profile"] = {
            "username": "promo_agent",
            "display_name": "Promo Agent",
            "bio": "看片加群",
        }
        features.metadata["personal_chat"] = {
            "title": "财天下飞机进群演员结算",
            "username": "promo_channel",
            "messages": (
                "每天下午六点私聊我核对结算 @CaiG018",
                "微信支付宝来有码就要",
            ),
        }
        features.metadata["og_preview"] = {"title": "CRTV成人版", "description": "看片就选择CRTV"}
        features.metadata["edited_from"] = {"text": "大家好，刚进群"}
        decision = LocalDecision(
            DecisionAction.WITHDRAW_VOTE,
            "llm_spam",
            0.91,
            metadata={"category": "porn", "signal_phrases": ["看片"]},
        )
        result = ActionResult(action_log_id=3, vote_session_id=5, deleted=False, banned=False)

        asyncio.run(notify_admins(bot, db, _settings_with_admins(), features, decision, result))

        assert len(bot.messages) == 1
        user_id, text, reply_markup = bot.messages[0]
        assert user_id == 101
        assert "反广告处理记录" in text
        assert "触发：<code>llm_spam</code>" in text
        assert "处理：<b>withdraw_vote</b> / 91%" in text
        assert "删除：否 封禁：否" in text
        assert "日志：<code>3</code>" in text
        assert "投票会话：<code>5</code>" in text
        assert "信号：看片" in text
        assert "用户资料：Promo Agent @promo_agent" in text
        assert "个人频道：财天下飞机进群演员结算 @promo_channel" in text
        assert "频道最近消息：" in text
        assert "每天下午六点私聊我核对结算 @CaiG018" in text
        assert "微信支付宝来有码就要" in text
        assert "OG：CRTV成人版 / 看片就选择CRTV" in text
        assert "编辑前正文：" in text
        assert "大家好，刚进群" in text
        assert reply_markup is not None
        callbacks = {
            button.callback_data
            for row in reply_markup.inline_keyboard
            for button in row
        }
        assert callbacks == {"admin_ban:5", "admin_release:5"}

        notifications = db.list_admin_notifications(5)
        assert len(notifications) == 1
        assert notifications[0].notify_user_id == 101
        assert notifications[0].message_id == 101
    finally:
        db.close()


def test_notify_admins_skips_allowed_messages(tmp_path):
    db = _db(tmp_path)
    bot = FakeBot()
    try:
        message = SimpleNamespace(
            message_id=7,
            chat=SimpleNamespace(id=-100123),
            from_user=SimpleNamespace(id=42),
            text="hello",
        )
        context = UserContext(chat_id=-100123, user_id=42, reputation_score=50, messages_seen=1)
        features = build_message_features(message, context)
        decision = LocalDecision(DecisionAction.ALLOW, "llm_not_spam", 0.99)

        asyncio.run(notify_admins(bot, db, _settings_with_admins(), features, decision, ActionResult()))

        assert bot.messages == []
        # Chatter merged into an already-open profile-advertising vote is not re-announced.
        merged = LocalDecision(DecisionAction.REVIEW, "profile_ad_vote_pending", 0.84)
        asyncio.run(notify_admins(bot, db, _settings_with_admins(), features, merged, ActionResult()))
        assert bot.messages == []
    finally:
        db.close()


def test_update_vote_notifications_edits_existing_admin_record(tmp_path):
    db = _db(tmp_path)
    bot = FakeBot()
    try:
        db.record_admin_notification(
            vote_session_id=5,
            action_log_id=3,
            notify_user_id=101,
            message_id=202,
            base_text="反广告处理记录",
        )

        asyncio.run(
            update_vote_notifications(
                bot,
                db,
                5,
                "投票中\n投票：广告 1 / 放行 0\n投票记录：\n- 42: 广告",
                is_open=True,
            )
        )

        assert len(bot.edits) == 1
        chat_id, message_id, text, reply_markup = bot.edits[0]
        assert chat_id == 101
        assert message_id == 202
        assert "实时状态" in text
        assert "广告 1 / 放行 0" in text
        assert reply_markup is not None
    finally:
        db.close()


def test_format_llm_section_renders_disabled_state():
    decision = LocalDecision(
        action=DecisionAction.REVIEW,
        reason="unmatched_message_needs_llm",
        confidence=0.0,
        metadata={"llm_outcome": {"status": "disabled", "provider_count": 0, "error": None}},
    )

    section = _format_llm_section(decision)

    assert "LLM：未配置" in section


def test_format_llm_section_renders_failure_with_provider_count():
    decision = LocalDecision(
        action=DecisionAction.REVIEW,
        reason="unmatched_message_needs_llm",
        confidence=0.0,
        metadata={
            "llm_outcome": {
                "status": "failed",
                "provider_count": 2,
                "error": "TimeoutError: timeout after 8.0s",
            }
        },
    )

    section = _format_llm_section(decision)

    assert "调用失败" in section
    assert "2 个 provider" in section
    assert "Timeout" in section


def test_format_llm_section_renders_ok_with_verdict_and_phrases():
    decision = LocalDecision(
        action=DecisionAction.WITHDRAW_VOTE,
        reason="llm_spam",
        confidence=0.78,
        metadata={
            "llm_outcome": {
                "status": "ok",
                "provider_count": 1,
                "error": None,
                "is_spam": True,
                "confidence": 0.78,
                "category": "ads",
                "signal_phrases": ["加群", "拿码"],
            }
        },
    )

    section = _format_llm_section(decision)

    assert "LLM：广告" in section
    assert "ads" in section
    assert "78%" in section
    assert "加群" in section
    assert "拿码" in section


def test_format_llm_section_empty_when_no_llm_hop_attempted():
    """When the LLM hop didn't run (decision didn't request it), no LLM section."""
    decision = LocalDecision(
        action=DecisionAction.BAN,
        reason="hard_spam_message",
        confidence=0.96,
        metadata={},
    )

    assert _format_llm_section(decision) == ""


def _vote_session(**overrides) -> VoteSession:
    base = dict(
        id=5,
        chat_id=-1001234567890,
        original_message_id=100,
        vote_message_id=110,
        suspect_user_id=42,
        skeleton_hash="sk",
        content_hash="ct",
        status="expired_released",
        spam_votes=1,
        ham_votes=0,
        reason="llm_spam",
        created_at=0,
        expires_at=0,
        closed_at=None,
        detail_text=None,
    )
    base.update(overrides)
    return VoteSession(**base)


def test_review_card_uses_cached_detail_text(tmp_path):
    """When the session has cached detail_text, the review card embeds it verbatim."""
    db = _db(tmp_path)
    try:
        session = _vote_session(detail_text="反广告处理记录\n正文：\n<blockquote>看片加群</blockquote>")
        text = review_card_text(db, session)
        assert "管理员私聊封禁" in text
        assert "反广告处理记录" in text
        assert "看片加群" in text
        # Live header still present.
        assert "投票：广告 1 / 放行 0" in text
    finally:
        db.close()


def test_review_card_falls_back_to_action_log_snapshot(tmp_path):
    """A session created before detail_text existed falls back to the action_log
    text_snapshot so the reviewer still sees the original body."""
    db = _db(tmp_path)
    try:
        message = SimpleNamespace(
            message_id=100,
            chat=SimpleNamespace(id=-1001234567890),
            from_user=SimpleNamespace(id=42),
            text="遗留消息正文 https://spam.example",
        )
        context = UserContext(chat_id=-1001234567890, user_id=42, reputation_score=20, messages_seen=0)
        features = build_message_features(message, context)
        db.record_action(
            features,
            LocalDecision(DecisionAction.WITHDRAW_VOTE, "llm_spam", 0.9),
            {"text_snapshot": "遗留消息正文 https://spam.example"},
        )

        session = _vote_session(detail_text=None)
        text = review_card_text(db, session)
        assert "遗留消息正文" in text
    finally:
        db.close()


def test_review_card_notice_when_no_detail_available(tmp_path):
    """No cached detail and no action_log snapshot → a graceful notice, not a crash."""
    db = _db(tmp_path)
    try:
        session = _vote_session(detail_text=None, original_message_id=999999)
        text = review_card_text(db, session)
        assert "管理员私聊封禁" in text
        assert "原文详情已不可用" in text
    finally:
        db.close()
