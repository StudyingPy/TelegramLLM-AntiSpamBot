from __future__ import annotations

import html
from typing import Any

from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .config import Settings
from .db import Database
from .models import ActionResult, DecisionAction, LocalDecision, MessageFeatures, VoteSession, VoteTally


async def notify_admins(
    bot: Any,
    db: Database,
    settings: Settings,
    features: MessageFeatures,
    decision: LocalDecision,
    result: ActionResult,
) -> None:
    if not settings.notify_user_ids or decision.action == DecisionAction.ALLOW:
        return
    # The user's open profile-advertising vote already notified admins.
    if decision.reason == "profile_ad_vote_pending":
        return

    text = _notification_text(features, decision, result)
    reply_markup = None
    if result.vote_session_id is not None:
        reply_markup = admin_action_keyboard(result.vote_session_id)

    send_text = text
    if result.vote_session_id is not None:
        session = db.get_vote_session(result.vote_session_id)
        if session is not None:
            send_text = f"{text}\n\n实时状态：\n{_esc(vote_status_text(db, session))}"

    for user_id in settings.notify_user_ids:
        try:
            sent_message = await bot.send_message(user_id, send_text, reply_markup=reply_markup)
        except TelegramAPIError:
            continue
        message_id = getattr(sent_message, "message_id", None)
        if message_id is not None:
            db.record_admin_notification(
                vote_session_id=result.vote_session_id,
                action_log_id=result.action_log_id,
                notify_user_id=user_id,
                message_id=int(message_id),
                base_text=text,
            )


async def update_vote_notifications(
    bot: Any,
    db: Database,
    session_id: int,
    status_text: str,
    *,
    is_open: bool,
) -> None:
    notifications = db.list_admin_notifications(session_id)
    if not notifications:
        return

    reply_markup = admin_action_keyboard(session_id) if is_open else None
    live_text = f"\n\n实时状态：\n{_esc(status_text)}"
    for notification in notifications:
        try:
            await bot.edit_message_text(
                chat_id=notification.notify_user_id,
                message_id=notification.message_id,
                text=f"{notification.base_text}{live_text}",
                reply_markup=reply_markup,
            )
            db.touch_admin_notification(notification.id)
        except TelegramAPIError:
            continue


def vote_status_text(
    db: Database,
    session_or_tally: VoteSession | VoteTally,
    *,
    label: str | None = None,
    moderator_user_id: int | None = None,
) -> str:
    spam_votes = session_or_tally.spam_votes
    ham_votes = session_or_tally.ham_votes
    status = session_or_tally.status
    lines = [
        label or _status_label(status),
        f"状态：{status}",
        f"投票：广告 {spam_votes} / 放行 {ham_votes}",
    ]
    # An admin action (skip-vote ban, or catch-up review after timeout) records who
    # did it. Surface that ID here so the global-admin notification — edited in place,
    # same as a live vote result — attributes the manual decision.
    if moderator_user_id is not None:
        lines.append(f"补审操作者：{moderator_user_id}")
    session_id = (
        session_or_tally.id
        if isinstance(session_or_tally, VoteSession)
        else session_or_tally.session_id
    )
    records = db.list_vote_records(session_id)
    if records:
        lines.append("投票记录：")
        for record in records[:10]:
            vote = "广告" if record.vote == "spam" else "放行"
            lines.append(f"- {record.voter_user_id}: {vote}")
    else:
        lines.append("投票记录：暂无")
    return "\n".join(lines)


def admin_action_keyboard(session_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="跳过投票并封禁",
                    callback_data=f"admin_ban:{session_id}",
                ),
                InlineKeyboardButton(
                    text="管理员放行",
                    callback_data=f"admin_release:{session_id}",
                ),
            ]
        ]
    )


# Backwards-compatible name for external callers; the keyboard now carries both
# administrator terminal actions.
admin_ban_keyboard = admin_action_keyboard


REVIEW_DEEPLINK_PREFIX = "review_"


def review_deeplink_button(
    bot_username: str,
    session_id: int,
    *,
    text: str,
) -> InlineKeyboardButton:
    """Build the shared private-review deep link used before and after timeout."""

    url = f"https://t.me/{bot_username}?start={REVIEW_DEEPLINK_PREFIX}{session_id}"
    return InlineKeyboardButton(text=text, url=url)


def catchup_review_keyboard(bot_username: str, session_id: int) -> InlineKeyboardMarkup:
    """Button shown on a timed-out group vote message.

    It is a deep link into the bot's private chat carrying the session id
    (`https://t.me/<bot>?start=review_<id>`). Tapping it opens a DM where the
    admin re-reviews the released message and can still ban or keep it. We use a
    URL button rather than a callback because the private-chat review has to run
    where `can_manage_chat` can verify the tapper is a real admin of the group.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                review_deeplink_button(
                    bot_username,
                    session_id,
                    text="前往私聊补审",
                )
            ]
        ]
    )


def review_action_keyboard(session_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="确认封禁",
                    callback_data=f"review_ban:{session_id}",
                ),
                InlineKeyboardButton(
                    text="维持放行",
                    callback_data=f"review_keep:{session_id}",
                ),
            ]
        ]
    )


def review_card_text(db: Database, session: VoteSession) -> str:
    """Private administrator review card for an open, timed-out, or closed vote.

    The card leads with the full moderation detail (identical to what global admins
    receive) so a reviewer can judge from原文/资料/OG/LLM, followed by a live
    status header carrying the current tally and state.
    """
    detail = _review_detail_block(db, session)
    message_link = _message_link(session.chat_id, session.original_message_id)

    header = [
        "管理员私聊封禁",
        f"原消息：{message_link}",
        f"投票：广告 {session.spam_votes} / 放行 {session.ham_votes}",
        f"当前状态：{_status_label(session.status)}",
    ]
    if session.status not in {"open", "expired_released"}:
        header.append("该会话已被处理，补审仅供参考。")

    header_text = "\n".join(header)
    if detail:
        return f"{header_text}\n\n────────\n{detail}"
    return header_text


def _review_detail_block(db: Database, session: VoteSession) -> str:
    """Full detail for the review card.

    Primary source is the detail_text cached on the session at creation (present for
    every session created after this feature shipped). Falls back to the action_log
    text_snapshot for pre-existing sessions, which carries less (no profile/OG/LLM),
    and to a bare notice if even that is gone.
    """
    if session.detail_text:
        return session.detail_text
    snapshot = db.get_action_text_snapshot(session.chat_id, session.original_message_id)
    if snapshot:
        return (
            f"疑似用户：<code>{session.suspect_user_id or '-'}</code>\n"
            f"触发：<code>{_esc(session.reason)}</code>\n"
            f"正文：\n<blockquote>{_esc(snapshot[:800])}</blockquote>"
        )
    return (
        f"疑似用户：<code>{session.suspect_user_id or '-'}</code>\n"
        f"触发：<code>{_esc(session.reason)}</code>\n"
        "（原文详情已不可用，可点击上方原消息链接查看。）"
    )


def build_moderation_detail_text(
    features: MessageFeatures,
    decision: LocalDecision,
    result: ActionResult,
) -> str:
    """Public builder for the full moderation detail block.

    Same content admins receive via notify_admins. Persisted onto the vote session
    at creation so catch-up review can render it regardless of whether any admin
    notification was sent.
    """
    return _notification_text(features, decision, result)


def _notification_text(
    features: MessageFeatures,
    decision: LocalDecision,
    result: ActionResult,
) -> str:
    profile = features.metadata.get("sender_profile")
    profile_text = ""
    if isinstance(profile, dict):
        display_name = profile.get("display_name") or ""
        username = profile.get("username") or ""
        bio = profile.get("bio") or ""
        profile_text = (
            f"\n用户资料：{_esc(str(display_name))}"
            f" @{_esc(str(username)) if username else '-'}"
            f"\nBio：{_esc(str(bio)) if bio else '-'}"
        )

    personal_chat = features.metadata.get("personal_chat")
    personal_chat_text = ""
    if isinstance(personal_chat, dict):
        title = str(personal_chat.get("title") or "").strip()
        username = str(personal_chat.get("username") or "").strip()
        messages = personal_chat.get("messages")
        message_lines = (
            [f"- {_esc(str(item)[:500])}" for item in messages[:3] if str(item).strip()]
            if isinstance(messages, (list, tuple))
            else []
        )
        channel_label = _esc(title) if title else "-"
        if username:
            channel_label += f" @{_esc(username)}"
        personal_chat_text = f"\n个人频道：{channel_label}"
        if message_lines:
            personal_chat_text += "\n频道最近消息：\n" + "\n".join(message_lines)

    og_preview = features.metadata.get("og_preview")
    og_text = ""
    if isinstance(og_preview, dict):
        og_text = (
            "\nOG："
            f"{_esc(str(og_preview.get('title') or '-'))} / "
            f"{_esc(str(og_preview.get('description') or '-'))}"
        )

    llm_text = _format_llm_section(decision)
    context = decision.metadata.get("user_trust")
    trust_text = ""
    if isinstance(context, dict):
        tier = {"trusted": "老用户保护", "observed": "观察期", "low_reputation": "低信誉", "bot": "Bot"}
        trust_text = (
            f"\n用户分层：{tier.get(str(context.get('tier')), '未知')}"
            f" / 信誉 {context.get('reputation_score', '-')}"
            f" / 正常消息 {context.get('normal_messages_seen', 0)}"
        )
    original = decision.metadata.get("local_rule_reason")
    if original:
        trust_text += f"\n原规则：{_esc(str(original))}"
    if decision.metadata.get("fingerprint_id") is not None:
        trust_text += f"\n命中指纹：{decision.metadata['fingerprint_id']}"
    repeat = decision.metadata.get("recruitment_repeat")
    if isinstance(repeat, dict):
        trust_text += (
            f"\n重复招揽：本账号 {repeat.get('same_sender_count', 0)} 次"
            f" / 同群 {repeat.get('distinct_senders', 0)} 个账号"
            f" / 窗口 {repeat.get('window_seconds', 0)} 秒"
        )
    if decision.metadata.get("giveaway_reply"):
        trust_text += "\n活动口令：匹配已验证来源的抽奖通知"
    visual = decision.metadata.get("visual_review")
    corroborated = decision.metadata.get("corroborated_recruitment")
    if isinstance(corroborated, dict):
        trust_text += (
            f"\n代收招揽双模型印证：Jev {corroborated['jev_noul']:.0%}"
            f" / MiMo {corroborated['mimo_confidence']:.0%}"
        )
    if isinstance(visual, dict):
        trust_text += f"\n视觉审核：{_esc(str(visual.get('status', 'unknown')))}"
        if visual.get("status") == "failed":
            error = str(visual.get("error_type") or "unknown")
            trust_text += f"\n视觉失败原因：{_esc(error)}"
            if visual.get("http_status") is not None:
                trust_text += f" / HTTP {_esc(str(visual['http_status']))}"
            if visual.get("attempt_count") is not None:
                trust_text += f" / 已尝试 {_esc(str(visual['attempt_count']))} 次"
        for item in (visual.get("evidence") or [])[:2]:
            trust_text += f"\n视觉来源 {_esc(str(item.get('source', '')))}：{_esc(str(item.get('text', ''))[:120])}"

    links = ", ".join(link.url for link in features.links) or "-"
    snapshot = features.text[:800] or "(empty)"
    edited_from = features.metadata.get("edited_from")
    previous_snapshot = ""
    if isinstance(edited_from, dict):
        previous_text = str(edited_from.get("text") or "")[:800] or "(empty)"
        previous_snapshot = (
            f"\n编辑前正文：\n<blockquote>{_esc(previous_text)}</blockquote>"
        )
    message_link = _message_link(features.chat_id, features.message_id)
    return (
        "反广告处理记录\n"
        f"群组：<code>{features.chat_id}</code>\n"
        f"消息：{message_link}\n"
        f"用户：<code>{features.user_id or '-'}</code>"
        f"{profile_text}\n"
        f"{personal_chat_text}"
        f"触发：<code>{_esc(decision.reason)}</code>\n"
        f"{trust_text}\n"
        f"处理：<b>{decision.action.value}</b> / {decision.confidence:.0%}\n"
        f"删除：{_fmt_bool(result.deleted)} 封禁：{_fmt_bool(result.banned)}\n"
        f"日志：<code>{result.action_log_id or '-'}</code>\n"
        f"投票会话：<code>{result.vote_session_id or '-'}</code>\n"
        f"链接：{_esc(links)}"
        f"{og_text}"
        f"{llm_text}\n"
        f"正文：\n<blockquote>{_esc(snapshot)}</blockquote>"
        f"{previous_snapshot}"
    )


def _message_link(chat_id: int, message_id: int) -> str:
    chat_id_text = str(chat_id)
    if chat_id_text.startswith("-100"):
        internal_id = chat_id_text[4:]
        return f'<a href="https://t.me/c/{internal_id}/{message_id}">{message_id}</a>'
    return f"<code>{message_id}</code>"


def _fmt_bool(value: bool | None) -> str:
    if value is None:
        return "-"
    return "是" if value else "否"


def _status_label(status: str) -> str:
    return {
        "open": "投票中",
        "confirmed_spam": "投票结束：确认广告",
        "released": "投票结束：放行",
        "expired_released": "投票超时：默认放行",
        "admin_banned": "管理员已跳过投票并封禁",
        "external_banned": "用户已被其他管理员/机器人封禁，投票已清理",
    }.get(status, f"状态更新：{status}")


def _format_llm_section(decision: LocalDecision) -> str:
    legacy = _format_legacy_llm_section(decision)
    chain = decision.metadata.get("model_chain")
    if not isinstance(chain, dict) or chain.get("mode") != "review":
        return legacy
    primary = chain.get("primary_result") or {}
    if primary.get("status") == "ok":
        text = (f"\nJev初审：广告概率 {float(primary['noul']):.0%}"
                f" / {_esc(str(primary.get('category') or 'unknown'))}")
    else:
        text = f"\nJev初审：调用失败 / {_esc(str(primary.get('error') or 'unknown'))}"
    if chain.get("decision_source") == "jev_only":
        visual = decision.metadata.get("visual_review")
        if isinstance(visual, dict) and visual.get("status") == "failed":
            return text + "\nMiMo视觉复核：未完成，Jev仅为文字初审"
        return text + "\nMiMo复核：不可用，采用Jev单独判定"
    text += legacy.replace("\nLLM：", "\nMiMo复核：", 1)
    if chain.get("decision_source") == "pending_review":
        text += "\n复核未完成，保持待复核"
    elif chain.get("agreement") is False:
        text += "\n初审与复核结论不一致，采用MiMo复核结论"
    return text


def _format_legacy_llm_section(decision: LocalDecision) -> str:
    """Render the LLM hop section. Always emits a line when the LLM was attempted.

    Three shapes:
    - outcome=disabled              → "LLM：未配置"
    - outcome=failed                → "LLM：调用失败（N 个 provider） / <error>"
    - outcome=ok                    → "LLM：<category> / <confidence>" + 可选信号短语
    Legacy code paths that wrote llm_confidence/category without an outcome still render.
    """

    outcome = decision.metadata.get("llm_outcome")
    if isinstance(outcome, dict):
        status = str(outcome.get("status") or "")
        provider_count = outcome.get("provider_count") or 0
        if status == "disabled":
            return "\nLLM：未配置"
        if status == "failed":
            error = str(outcome.get("error") or "未知错误")
            return f"\nLLM：调用失败（{provider_count} 个 provider） / {_esc(error)}"
        if status == "ok":
            category = str(outcome.get("category") or "-")
            confidence = float(outcome.get("confidence") or 0.0)
            verdict = "广告" if outcome.get("is_spam") else "正常"
            phrases = outcome.get("signal_phrases")
            phrase_text = ""
            if isinstance(phrases, list | tuple) and phrases:
                phrase_text = (
                    f"\n信号：{_esc(', '.join(str(item) for item in phrases[:8]))}"
                )
            return (
                f"\nLLM：{verdict} / {_esc(category)} / {confidence:.0%}"
                f"{phrase_text}"
            )

    if "llm_confidence" in decision.metadata or "category" in decision.metadata:
        phrases = decision.metadata.get("llm_signal_phrases") or decision.metadata.get(
            "signal_phrases"
        )
        phrase_text = ""
        if isinstance(phrases, list | tuple) and phrases:
            phrase_text = f"\n信号：{_esc(', '.join(str(item) for item in phrases[:8]))}"
        category = (
            decision.metadata.get("llm_category") or decision.metadata.get("category") or "-"
        )
        confidence = decision.metadata.get("llm_confidence", decision.confidence)
        return f"\nLLM：{_esc(str(category))} / {float(confidence):.0%}{phrase_text}"

    return ""


def _esc(value: str) -> str:
    return html.escape(value, quote=False)
