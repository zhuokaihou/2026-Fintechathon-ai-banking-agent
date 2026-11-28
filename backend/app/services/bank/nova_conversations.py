"""Bank-side conversation API. Plaintext is confined to this service boundary."""
from ..audit.spans import audited
import base64
import binascii
import hashlib
import json
import os
import re
from uuid import uuid4
from datetime import datetime, timezone

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select, func, delete
from sqlalchemy.ext.asyncio import AsyncSession

from ...models.nova_conversation import NovaConversationORM, NovaConversationMessageORM
from ...security.auth_configuration import jwt_signing_secret


class ConversationError(Exception):
    def __init__(self, message: str = "会话不存在", status_code: int = 404):
        self.message, self.status_code = message, status_code
        super().__init__(message)


class ConversationUnreadable(ConversationError):
    code = "CONVERSATION_DATA_UNAVAILABLE"

    def __init__(self):
        super().__init__("这段对话暂时无法读取。可以继续使用其他对话。", 409)


def _key() -> bytes:
    secret = os.getenv("NOVA_CONVERSATION_KEY") or jwt_signing_secret()
    return hashlib.sha256(("nova-conversations-v1:" + secret).encode()).digest()


def _encrypt(value: str) -> str:
    nonce = os.urandom(12)
    return base64.urlsafe_b64encode(nonce + AESGCM(_key()).encrypt(nonce, value.encode(), None)).decode()


def _decrypt(value: str) -> str:
    raw = base64.urlsafe_b64decode(value)
    if len(raw) < 28:  # 12 bytes for the nonce and 16 bytes for the authentication tag.
        raise InvalidTag
    return AESGCM(_key()).decrypt(raw[:12], raw[12:], None).decode()


def _read_text(ciphertext: str) -> str:
    try:
        return redact(_decrypt(ciphertext))
    except (binascii.Error, InvalidTag, UnicodeDecodeError):
        raise ConversationUnreadable() from None


def redact(value: str) -> str:
    """Remove complete recipient identifiers before showing history or calling an LLM."""
    value = redact_proof(value)
    value = re.sub(r"(?<!\d)(?:\d[ -]?){15,18}\d(?!\d)", "[银行卡号已隐藏]", value)
    return re.sub(r"(?<!\d)(?:\+86[ -]?)?1[3-9](?:[ -]?\d){9}(?!\d)", "[手机号已隐藏]", value)


def redact_proof(value: str) -> str:
    """Keep fund codes intact while preventing chat from carrying MFA proofs."""
    return re.sub(r'((?:验证码|动态码|短信码|TOTP|OTP)\s*(?:是|为|[:：])?\s*)\d{6}(?!\d)',
                  r'\1[验证码已隐藏，请在可信验证卡输入]', value, flags=re.IGNORECASE)


@audited("assistant")
async def create(db: AsyncSession, user_id: str) -> dict:
    row = add_conversation(db, user_id, "NOVA-" + uuid4().hex)
    await db.commit()
    await db.refresh(row)
    return _summary(row)


def add_conversation(db: AsyncSession, user_id: str, session_id: str, title: str = "新对话") -> NovaConversationORM:
    """Create a server-chosen conversation inside the caller's transaction."""
    now = datetime.now(timezone.utc)
    row = NovaConversationORM(conversation_id=session_id, user_id=user_id,
                              title_ciphertext=_encrypt(redact(title[:40])), created_at=now, updated_at=now)
    db.add(row)
    return row


def _summary(row: NovaConversationORM, *, allow_unreadable: bool = False) -> dict:
    base = {"session_id": row.conversation_id,
            "created_at": row.created_at.isoformat(), "updated_at": row.updated_at.isoformat()}
    try:
        return {**base, "title": _read_text(row.title_ciphertext)}
    except ConversationUnreadable:
        if not allow_unreadable:
            raise
        return {**base, "title": "暂时无法读取的对话", "unavailable": True}


async def list_conversations(db: AsyncSession, user_id: str) -> list[dict]:
    rows = (await db.scalars(select(NovaConversationORM).where(NovaConversationORM.user_id == user_id)
                             .order_by(NovaConversationORM.updated_at.desc(), NovaConversationORM.conversation_id.desc())
                             .limit(100))).all()
    return [_summary(row, allow_unreadable=True) for row in rows]


async def get(db: AsyncSession, user_id: str, session_id: str) -> dict:
    row = await db.get(NovaConversationORM, session_id)
    if row is None or row.user_id != user_id:
        raise ConversationError()
    summary = _summary(row)
    messages = (await db.scalars(select(NovaConversationMessageORM).where(
        NovaConversationMessageORM.conversation_id == session_id)
        .order_by(NovaConversationMessageORM.sequence, NovaConversationMessageORM.position))).all()
    return {**summary, "messages": [_public_message(item) for item in messages]}


def _public_message(item: NovaConversationMessageORM) -> dict:
    content = _read_text(item.content_ciphertext)
    if item.role == "support":
        greeting = json.loads(content)
        return {"role": "assistant", "sender": "support", "staff_number": greeting["staff_number"],
                "content": greeting["content"], "request_id": item.request_id}
    return {"role": item.role, "content": content, "request_id": item.request_id}


async def saved_turn(db: AsyncSession, user_id: str, session_id: str, request_id: str, message: str) -> dict | None:
    row = await db.get(NovaConversationORM, session_id)
    if row is None or row.user_id != user_id:
        raise ConversationError()
    messages = await db.scalars(select(NovaConversationMessageORM).where(
        NovaConversationMessageORM.conversation_id == session_id,
        NovaConversationMessageORM.request_id == request_id,
    ))
    by_role = {item.role: item for item in messages}
    if not by_role:
        return None
    user_message = by_role.get('user')
    try:
        original = _decrypt(user_message.content_ciphertext) if user_message else None
    except (binascii.Error, InvalidTag, UnicodeDecodeError):
        raise ConversationUnreadable() from None
    if original != message:
        raise ConversationError("请求编号已用于其他消息", 409)
    assistant = by_role.get('support') or by_role.get('assistant')
    if assistant is None:
        return None
    message = _public_message(assistant)
    return {'reply': message['content'], **{key: message[key] for key in ('sender', 'staff_number') if key in message}}


def turn_audit_reference(session_id: str, request_id: str) -> str:
    digest = hashlib.sha256(f"{session_id}:{request_id}".encode()).hexdigest()
    return "nova-turn:" + digest


def _record_turn_audit(db: AsyncSession, user_id: str, session_id: str, request_id: str) -> None:
    from ..audit.context import current
    from ..audit.writer import add_to_session, event_data
    context = current.get()
    if context is None:
        return
    add_to_session(db, event_data(
        action="nova.turn_saved", phase="result", outcome="committed", domain="assistant",
        source_module="bank.nova_conversations", subject_user_id=user_id,
        source_ref=turn_audit_reference(session_id, request_id), facts={"session_id": session_id},
        context=context,
    ))


async def append_turn(db: AsyncSession, user_id: str, session_id: str,
                      request_id: str, message: str, reply: str, *, staff_number: str | None = None) -> dict:
    row = await db.get(NovaConversationORM, session_id, with_for_update=True, populate_existing=True)
    if row is None or row.user_id != user_id:
        raise ConversationError()
    existing = await db.scalar(select(NovaConversationMessageORM).where(
        NovaConversationMessageORM.conversation_id == session_id,
        NovaConversationMessageORM.request_id == request_id,
        NovaConversationMessageORM.role == "user"))
    if existing:
        if _decrypt(existing.content_ciphertext) != message:
            raise ConversationError("请求编号已用于其他消息", 409)
        return _summary(row)
    has_messages = await db.scalar(select(NovaConversationMessageORM.message_id).where(
        NovaConversationMessageORM.conversation_id == session_id).limit(1))
    if not has_messages:
        row.title_ciphertext = _encrypt(redact(message[:40]))
    sequence = (await db.scalar(select(func.coalesce(func.max(NovaConversationMessageORM.sequence), -1)).where(
        NovaConversationMessageORM.conversation_id == session_id))) + 1
    response = ("assistant", reply) if staff_number is None else (
        "support", json.dumps({"content": reply, "staff_number": staff_number}, ensure_ascii=False))
    for position, (role, content) in enumerate((("user", message), response)):
        db.add(NovaConversationMessageORM(message_id=uuid4().hex, conversation_id=session_id,
                                          request_id=request_id, role=role, sequence=sequence, position=position,
                                          content_ciphertext=_encrypt(content)))
    row.updated_at = datetime.now(timezone.utc)
    _record_turn_audit(db, user_id, session_id, request_id)
    await db.commit()
    return _summary(row)


async def append_reply(db: AsyncSession, user_id: str, session_id: str, request_id: str, reply: str) -> dict:
    """Record a NOVA reply that no user message started, such as continuing a task graph."""
    row = await db.get(NovaConversationORM, session_id, with_for_update=True, populate_existing=True)
    if row is None or row.user_id != user_id:
        raise ConversationError()
    existing = await db.scalar(select(NovaConversationMessageORM.message_id).where(
        NovaConversationMessageORM.conversation_id == session_id,
        NovaConversationMessageORM.request_id == request_id))
    if existing:
        return _summary(row)
    sequence = (await db.scalar(select(func.coalesce(func.max(NovaConversationMessageORM.sequence), -1)).where(
        NovaConversationMessageORM.conversation_id == session_id))) + 1
    db.add(NovaConversationMessageORM(message_id=uuid4().hex, conversation_id=session_id, request_id=request_id,
                                      role="assistant", sequence=sequence, position=0,
                                      content_ciphertext=_encrypt(reply)))
    row.updated_at = datetime.now(timezone.utc)
    _record_turn_audit(db, user_id, session_id, request_id)
    await db.commit()
    return _summary(row)


@audited("assistant")
async def remove(db: AsyncSession,user_id: str,session_id: str):
    """Purge conversation/cache only. Bank transactions and audit remain owned facts."""
    from ...integrations.wealth_authorization import lock_profile
    await lock_profile(db, user_id)
    row = await db.get(NovaConversationORM, session_id, populate_existing=True)
    if row is None or row.user_id != user_id:
        raise ConversationError()
    await _remove_sessions(db, user_id, {session_id})
    await db.commit()


@audited("assistant")
async def remove_all(db: AsyncSession, user_id: str) -> None:
    from ...integrations.wealth_authorization import lock_profile
    await lock_profile(db, user_id)
    session_ids = set(await db.scalars(select(NovaConversationORM.conversation_id).where(
        NovaConversationORM.user_id == user_id)))
    if session_ids:
        await _remove_sessions(db, user_id, session_ids)
    await db.commit()


async def _remove_sessions(db: AsyncSession, user_id: str, session_ids: set[str]) -> None:
    from ...models.wealth import WealthConversationORM
    from ...models.wealth_research import WealthChatRequestORM
    from ...models.nova_task import NovaSessionORM,NovaTaskMessageORM,NovaMessageReceiptORM
    cards=(await db.scalars(select(WealthConversationORM).where(WealthConversationORM.user_id==user_id))).all()
    related=[c for c in cards if c.data.get('nova_session_id') in session_ids]
    cache_ids={s for c in related for s in c.data.get('action_session_ids',[])}
    cache_ids.update(c.session_id for c in related)
    for c in cards:
        if c.session_id in cache_ids:await db.delete(c)
    receipts=(await db.scalars(select(WealthChatRequestORM).where(WealthChatRequestORM.user_id==user_id))).all()
    receipt_sessions = session_ids | cache_ids
    for r in receipts:
        if r.response.get('session_id') in receipt_sessions:await db.delete(r)
    await db.execute(delete(NovaTaskMessageORM).where(NovaTaskMessageORM.user_id==user_id,NovaTaskMessageORM.session_id.in_(session_ids)))
    await db.execute(delete(NovaSessionORM).where(NovaSessionORM.user_id==user_id,NovaSessionORM.session_id.in_(session_ids)))
    transfer_receipts=(await db.scalars(select(NovaMessageReceiptORM).where(NovaMessageReceiptORM.user_id==user_id))).all()
    for r in transfer_receipts:
        if r.response.get('session_id') in session_ids:await db.delete(r)
    await db.execute(delete(NovaConversationMessageORM).where(NovaConversationMessageORM.conversation_id.in_(session_ids)))
    from ...models.nova_reference_context import NovaReferenceContextORM
    from ...models.nova_execution import NovaExecutionORM
    from ...models.nova_task_flow import NovaTaskFlowORM
    await db.execute(delete(NovaTaskFlowORM).where(NovaTaskFlowORM.conversation_id.in_(session_ids),
        NovaTaskFlowORM.user_id==user_id))
    await db.execute(delete(NovaExecutionORM).where(NovaExecutionORM.conversation_id.in_(session_ids),
        NovaExecutionORM.user_id==user_id))
    await db.execute(delete(NovaReferenceContextORM).where(NovaReferenceContextORM.conversation_id.in_(session_ids),
        NovaReferenceContextORM.user_id==user_id))
    from ...models.nova_bill_action import NovaBillActionORM
    await db.execute(delete(NovaBillActionORM).where(NovaBillActionORM.session_id.in_(session_ids),
        NovaBillActionORM.user_id==user_id))
    from ...models.nova_bill_result import NovaBillResultORM
    await db.execute(delete(NovaBillResultORM).where(NovaBillResultORM.session_id.in_(session_ids),
        NovaBillResultORM.user_id==user_id))
    from ...models.nova_wealth_view import NovaWealthViewORM
    await db.execute(delete(NovaWealthViewORM).where(NovaWealthViewORM.session_id.in_(session_ids),
        NovaWealthViewORM.user_id==user_id))
    from ...models.nova_task_graph import NovaTaskGraphORM
    await db.execute(delete(NovaTaskGraphORM).where(NovaTaskGraphORM.session_id.in_(session_ids),
        NovaTaskGraphORM.user_id==user_id))
    from ...models.nova_agent_runtime import NovaAgentRuntimeORM
    await db.execute(delete(NovaAgentRuntimeORM).where(NovaAgentRuntimeORM.conversation_id.in_(session_ids),
        NovaAgentRuntimeORM.user_id==user_id))
    await db.execute(delete(NovaConversationORM).where(NovaConversationORM.user_id==user_id,
        NovaConversationORM.conversation_id.in_(session_ids)))


async def owned(db, user_id, session_id):
    """Raise unless the conversation exists and belongs to this user."""
    from ...models.nova_conversation import NovaConversationORM
    owner = await db.get(NovaConversationORM, session_id)
    if owner is None or owner.user_id != user_id:
        raise ConversationError()
