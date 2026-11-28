"""登录用户的 NOVA 对话入口，不提供银行执行权限。"""
import asyncio
import json
import logging
from datetime import datetime
from uuid import uuid4
from typing import AsyncIterator, Callable, Coroutine, Literal

from anyio import CancelScope
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..middleware.auth import get_current_user
from ..database.connection import get_db
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from ..schemas.calendar import CalendarEventCreate
from ..schemas.nova import PageContext
from ..services.ai.nova_tools import ToolContext
from ..services.ai import nova
from ..services.ai import voice_reply
from ..services.ai import history_scope
from ..services.ai import debug_trace, perf_timing
from ..services.ai.llm import LLMError
from ..services.ai.transfer_manager import ManagerError
from ..services.ai import task_cards
from ..services.ai.nova_session_view import get_session
from ..services.ai.collection_manager import CollectionError, refresh_collection, submit_collection
from ..services.ai.calendar_tools import create_legacy_calendar_event, update_chat_calendar_task
from ..services.ai.calendar_mutation import confirm_calendar_task
from ..services.ai.card_subscription_tools import CardTaskError
from ..models.nova_task import NovaSessionORM
from ..models.nova_conversation import NovaConversationORM
from ..integrations.bank_api import BankApiError, get_bank_api
from ..services.orchestration import TaskError
from ..services.bank.transfer_service import BankError
from ..services.bank import nova_conversations as bank_conversations
from ..services.bank import nova_reference_context

router = APIRouter(prefix="/api/v1/nova", tags=["nova"])
logger = logging.getLogger(__name__)
_running_turns: set[tuple[str, str, str]] = set()
SSE_HEARTBEAT_SECONDS = 15


class HistoryMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=2000)
    page_context: PageContext = Field(default_factory=PageContext)
    history: list[HistoryMessage] = Field(default_factory=list, max_length=12)
    request_id: str | None = Field(default=None, min_length=8, max_length=64, pattern=r'^[A-Za-z0-9_-]+$')
    session_id: str | None = Field(default=None, min_length=8, max_length=64)
    session_version: int = Field(default=0, ge=0)
    debug: bool = False
    voice_output: bool = False
    # 本轮消息来自语音识别时为 voice：人名等可能被识别成同音字，模型据此理解本人的纠正。
    input_mode: Literal["text", "voice", "support_button"] = "text"

    @field_validator("message")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("消息不能为空")
        return value.strip()


async def _admit_chat_turn(request: ChatRequest, current_user: dict = Depends(get_current_user)
                           ) -> AsyncIterator[tuple[ChatRequest, str]]:
    """Keep one active copy of each owner/session/request on this worker."""
    user_id = current_user['user_id']
    key = (user_id, request.session_id, request.request_id) if request.session_id and request.request_id else None
    if key is not None:
        if key in _running_turns:
            raise HTTPException(409, detail={'code':'NOVA_TURN_IN_PROGRESS',
                'message':'NOVA 正在处理这条请求，请稍后用原请求重试。'})
        _running_turns.add(key)
    try:
        yield request, user_id
    finally:
        if key is not None:
            _running_turns.discard(key)


class TaskCardChangeRequest(BaseModel):
    """本人在卡片上的一次修改；changes 与模型 manage_task_card 的修改内容使用同一 Schema。"""
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=8, max_length=64)
    card_version: int = Field(ge=0)
    changes: dict = Field(default_factory=dict)


class TaskCardCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=8, max_length=64)
    card_version: int = Field(ge=0)


class CollectionSubmit(BaseModel):
    """本人发出收款申请；内容以卡上保存的为准，card_version 防止发出时卡片已被改动。"""
    card_version: int | None = Field(default=None, ge=0)


class CollectionRefresh(BaseModel):
    card_version: int | None = Field(default=None, ge=0)


class CalendarTaskLink(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str = Field(min_length=1, max_length=40)


class CalendarTaskConfirm(BaseModel):
    """本人确认执行日程卡；字段以卡上保存的内容为准，card_version 防止确认后卡片被改。"""
    model_config = ConfigDict(extra='forbid')
    card_version: int | None = Field(default=None, ge=0)


def _error_detail(error: LLMError) -> dict:
    message = "NOVA 暂时无法完成查询，请稍后重试。"
    if error.code in {"AGENT_NO_PROGRESS", "AGENT_CONSECUTIVE_FAILURES"}:
        message = "工具调用连续失败或没有进展，本轮处理已停止。请核对需求后重试；已受理交易可继续查询。"
    if error.code == "MODEL_OUTPUT_INCOMPLETE":
        message = ("模型回答超出输出长度限制，未能完整生成。请尝试分项查询。"
                   if error.finish_reason == "length"
                   else "模型回答被中断，未能完整生成，请稍后重试。")
    return {"code": error.code, "message": message}


async def _prepare(
    request: ChatRequest, user_id: str, db: AsyncSession,
) -> tuple[ChatRequest, list[dict], list[dict], dict | None]:
    message = '人工客服' if request.input_mode == 'support_button' else bank_conversations.redact_proof(request.message)
    request = request.model_copy(update={'message': message})
    if request.session_id and request.request_id:
        recorded = await bank_conversations.saved_turn(
            db, user_id, request.session_id, request.request_id, request.message,
        )
        if recorded is not None:
            return request, [], [], recorded
    from ..services.ai.scheduled_funding import validate_dispatch_session
    await validate_dispatch_session(db, user_id, request.request_id, request.session_id, request.message)
    if request.session_id:
        conversation = await bank_conversations.get(db, user_id, request.session_id)
    else:
        created = await bank_conversations.create(db, user_id)
        conversation = {**created, "messages": []}
    # 带上 request_id，供 history_scope 判断每条消息属于哪个任务图。
    full_history = [
        {"role": item["role"], "content": item["content"], "request_id": item.get("request_id")}
        for item in conversation["messages"]
    ]
    history = [{"role": item["role"], "content": item["content"]} for item in full_history[-12:]]
    return request.model_copy(update={"session_id": conversation["session_id"],
                                      "request_id": request.request_id or uuid4().hex}), history, full_history, None


async def _finish(request: ChatRequest, user_id: str, db: AsyncSession, reply: dict) -> dict:
    support = reply.get("sender") == "support"
    if not support:
        reply = await _attach_state(user_id, db, request.session_id, request.request_id, request.page_context, reply)
    await bank_conversations.append_turn(db, user_id, request.session_id,
                                         request.request_id, request.message, reply["reply"], staff_number=reply.get("staff_number") if support else None)
    if request.voice_output and not support:
        reply = {**reply, 'voice_reply': await voice_reply.compose(request.message, reply, request.request_id)}
    return {**reply, "session_id": request.session_id}


async def _live_turn_state(user_id: str, db: AsyncSession, session_id: str, page_context: PageContext) -> dict:
    from ..services.ai import execution_queue
    from ..services.ai.wealth_cards import cards
    state = await get_session(db, user_id, session_id) if await db.get(NovaSessionORM, session_id) else {}
    queue = await execution_queue.load(ToolContext(user_id, db, page_context, session_id=session_id))
    if queue:
        state['execution_queue'] = execution_queue.public(queue)
    wealth_cards = await cards(db, user_id, session_id)
    if wealth_cards:
        state['wealth_cards'] = wealth_cards
    return state


async def _replay_turn(request: ChatRequest, user_id: str, db: AsyncSession, recorded: dict) -> dict:
    from ..services.ai import task_graph, task_graph_status
    from ..services.bank import nova_bill_results, nova_task_graphs, nova_wealth_views
    session_id, request_id = request.session_id, request.request_id
    if recorded.get("sender") == "support":
        return {**recorded, "mode": "replay", "tool_calls": [], "session_id": session_id, "request_id": request_id}
    state = await _live_turn_state(user_id, db, session_id, request.page_context)
    snapshot = await nova_task_graphs.for_request(db, user_id, session_id, request_id)
    graphs = []
    if snapshot is not None:
        touched = task_graph.turn_graphs(snapshot)
        if touched:
            cards = await task_graph_status.card_states(ToolContext(user_id, db, request.page_context, session_id=session_id))
            graphs = [task_graph_status.for_client(task_graph_status.derive(graph, cards)) for graph in touched]
    return {**state, 'session_id': session_id, 'request_id': request_id, **recorded, 'mode': 'replay',
            'tool_calls': [], 'task_graphs': graphs,
            'bill_result_cards': await nova_bill_results.cards(db, user_id, session_id, request_id),
            'wealth_product_views': await nova_wealth_views.views(db, user_id, session_id, request_id)}


async def _attach_state(user_id: str, db: AsyncSession, session_id: str, request_id: str,
                        page_context: PageContext, reply: dict) -> dict:
    """Merge the conversation's live task state into a reply and persist its references and charts."""
    reply = {**reply, **await _live_turn_state(user_id, db, session_id, page_context)}
    tool_calls = reply.get('tool_calls', [])
    await nova_reference_context.save(db, user_id, session_id, tool_calls, request_id)
    from ..services.bank import nova_bill_results, nova_wealth_views
    if 'task_graphs' in reply:
        from ..services.ai import task_graph_status
        reply = {**reply, 'task_graphs': [task_graph_status.for_client(graph) for graph in reply['task_graphs']]}
    bill_results = await nova_bill_results.save(db, user_id, session_id, request_id, reply)
    product_views = await nova_wealth_views.save(db, user_id, session_id, request_id, reply)
    public_calls = [{key: call[key] for key in ('name', 'result', 'node_id') if key in call}
                    for call in tool_calls if not call.get('internal')]
    return {**reply, 'tool_calls': public_calls,
            'bill_result_cards': bill_results, 'wealth_product_views': product_views}


@router.get('/conversations/{session_id}/replies/{request_id}/audit-trace')
async def conversation_reply_audit(session_id: str, request_id: str = Path(min_length=1, max_length=64),
                                   cursor: str | None = Query(None, max_length=4096),
                                   user: dict = Depends(get_current_user),
                                   db: AsyncSession = Depends(get_db)):
    """Resolve a saved turn's server-generated trace scoped to its authenticated owner."""
    from ..models.audit_event import AuditEventORM
    from ..services.audit.query import AuditQueryError, query_events
    owner = user['user_id']
    conversation = await db.get(NovaConversationORM, session_id)
    if conversation is None or conversation.user_id != owner:
        raise HTTPException(404, detail={'code': 'CONVERSATION_NOT_FOUND', 'message': '会话不存在'})
    trace_id = await db.scalar(select(AuditEventORM.trace_id).where(
        AuditEventORM.subject_user_id == owner,
        AuditEventORM.action == 'nova.turn_saved',
        AuditEventORM.source_ref == bank_conversations.turn_audit_reference(session_id, request_id),
    ))
    if trace_id is None:
        raise HTTPException(404, detail={'code': 'TURN_TRACE_NOT_FOUND', 'message': '这条回复没有可查看的处理记录。'})
    try:
        page = await query_events(db, owner, trace_id=trace_id, view='business', cursor=cursor, limit=50)
    except AuditQueryError as error:
        raise HTTPException(422, detail={'code': 'AUDIT_QUERY_INVALID', 'message': str(error)}) from None
    page['items'].reverse()
    return JSONResponse(jsonable_encoder(page), headers={'Cache-Control': 'no-store'})


@router.post('/conversations/{session_id}/replies/{request_id}/voice')
async def spoken_conversation_reply(session_id: str, request_id: str,
                                    current_user: dict = Depends(get_current_user),
                                    db: AsyncSession = Depends(get_db)) -> dict:
    """Generate speech for a stored reply, including replies made before voice mode was enabled."""
    user_id = current_user['user_id']
    try:
        conversation = await bank_conversations.get(db, user_id, session_id)
    except bank_conversations.ConversationError as error:
        raise _transfer_error(error) from error
    message = next((item for item in conversation['messages']
                    if item['role'] == 'assistant' and item['request_id'] == request_id), None)
    if message is None:
        raise HTTPException(status_code=404, detail={'code': 'REPLY_NOT_FOUND', 'message': '回复不存在'})
    prior = next((item['content'] for item in conversation['messages']
                  if item['role'] == 'user' and item['request_id'] == request_id), '继续已完成的任务卡')
    state = await get_session(db, user_id, session_id) if await db.get(NovaSessionORM, session_id) else {}
    speech = await voice_reply.compose(prior, {'reply': message['content'], **state}, request_id)
    return {'voice_reply': speech}


def _transfer_error(error: Exception) -> HTTPException:
    return HTTPException(status_code=getattr(error, "status_code", 409),
                         detail={"code": getattr(error, "code", "TRANSFER_TASK_ERROR"),
                                 "message": getattr(error, "message", str(error))})


@router.get("/task-sessions/{session_id}")
async def task_session(session_id: str, current_user: dict = Depends(get_current_user),
                       db: AsyncSession = Depends(get_db)) -> dict:
    try:
        await bank_conversations.get(db, current_user["user_id"], session_id)
        if await db.get(NovaSessionORM, session_id) is None:
            return {"session_id": session_id, "session_version": 0,
                    "transfer_tasks": [], "collection_cards": [], "card_operations": [], "subscription_tasks": [], "calendar_tasks": [], "shop_tasks": [], "payment_request_tasks": [], "scheduled_tasks": [], "contact_tasks": []}
        return await get_session(db, current_user["user_id"], session_id)
    except (ManagerError, bank_conversations.ConversationError) as error:
        raise _transfer_error(error) from error


@router.post("/task-sessions/{session_id}/collections/{collection_id}/refresh")
async def refresh_collection_card(session_id: str, collection_id: str, request: CollectionRefresh,
                                  current_user: dict = Depends(get_current_user),
                                  db: AsyncSession = Depends(get_db)) -> dict:
    try:
        await bank_conversations.get(db, current_user["user_id"], session_id)
        return await refresh_collection(db, user_id=current_user["user_id"],
                                        session_id=session_id, collection_id=collection_id)
    except (CollectionError, bank_conversations.ConversationError) as error:
        await db.rollback()
        raise _transfer_error(error) from error


@router.post("/task-sessions/{session_id}/collections/{collection_id}/send")
async def send_collection_card(session_id: str, collection_id: str, request: CollectionSubmit,
                               current_user: dict = Depends(get_current_user),
                               db: AsyncSession = Depends(get_db)) -> dict:
    try:
        await bank_conversations.get(db, current_user["user_id"], session_id)
        return await submit_collection(db, user_id=current_user["user_id"],
                                       session_id=session_id, collection_id=collection_id,
                                       **request.model_dump())
    except (CollectionError, BankError, bank_conversations.ConversationError) as error:
        await db.rollback()
        raise _transfer_error(error) from error


@router.post("/task-sessions/{session_id}/calendar-tasks/{entry_id}/event")
async def link_calendar_task(session_id: str, entry_id: str, request: CalendarTaskLink,
                             current_user: dict = Depends(get_current_user),
                             db: AsyncSession = Depends(get_db)) -> dict:
    """本人在聊天日程表单中创建日程后，把它挂到对应任务卡。"""
    try:
        await bank_conversations.get(db, current_user["user_id"], session_id)
        return {"calendar_tasks": await update_chat_calendar_task(
            db, user_id=current_user["user_id"], session_id=session_id, entry_id=entry_id,
            event_id=request.event_id)}
    except (CardTaskError, bank_conversations.ConversationError) as error:
        await db.rollback()
        raise _transfer_error(error) from error


@router.post('/task-sessions/{session_id}/calendar-tasks/{entry_id}/create-event')
async def create_calendar_task_event(session_id: str, entry_id: str, request: CalendarEventCreate,
                                     current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    user_id = current_user['user_id']
    try:
        await bank_conversations.get(db, user_id, session_id)
        tasks = await create_legacy_calendar_event(
            db, user_id=user_id, session_id=session_id, entry_id=entry_id, request=request,
        )
        return {'calendar_tasks': tasks}
    except (CardTaskError, bank_conversations.ConversationError) as error:
        await db.rollback()
        raise _transfer_error(error) from error


@router.post('/task-sessions/{session_id}/calendar-tasks/{entry_id}/confirm')
async def confirm_calendar_mutation(session_id: str, entry_id: str, request: CalendarTaskConfirm,
                                    current_user: dict = Depends(get_current_user),
                                    db: AsyncSession = Depends(get_db)) -> dict:
    try:
        await bank_conversations.get(db, current_user['user_id'], session_id)
        return {'calendar_tasks': await confirm_calendar_task(db, user_id=current_user['user_id'],
                session_id=session_id, entry_id=entry_id, card_version=request.card_version)}
    except (CardTaskError, bank_conversations.ConversationError) as error:
        await db.rollback()
        raise _transfer_error(error) from error


class PresentationAction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    key: str = Field(min_length=3, max_length=110)
    mode: Literal['manual', 'cancel']
    request_id: str = Field(min_length=8, max_length=64)
    draft: dict = Field(default_factory=dict)


@router.get('/presentation/{session_id}')
async def presentation_state(session_id: str, current_user: dict = Depends(get_current_user),
                             db: AsyncSession = Depends(get_db)):
    from ..services.ai.task_presentation import inventory
    try:
        return JSONResponse(await inventory(ToolContext(current_user['user_id'], db, PageContext(), session_id=session_id)),headers={'Cache-Control':'no-store'})
    except bank_conversations.ConversationError as error:
        raise _transfer_error(error) from error


class PresentationPosition(BaseModel):
    model_config = ConfigDict(extra='forbid')
    key: str = Field(min_length=3,max_length=110)
    request_id: str = Field(min_length=8,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')
    existing: bool = False


@router.post('/presentation/{session_id}/position')
async def presentation_position(session_id: str, request: PresentationPosition,
                                current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    from ..services.ai.task_presentation import position
    try:
        return await position(ToolContext(current_user['user_id'],db,PageContext(),session_id=session_id),
                              request.key,request.request_id,request.existing)
    except bank_conversations.ConversationError as error:
        await db.rollback()
        raise _transfer_error(error) from error


class PresentationDraft(BaseModel):
    model_config=ConfigDict(extra='forbid')
    key: str=Field(min_length=3,max_length=110)
    draft: dict=Field(default_factory=dict)


@router.post('/presentation/{session_id}/draft')
async def presentation_draft(session_id:str,request:PresentationDraft,
                             current_user:dict=Depends(get_current_user),db:AsyncSession=Depends(get_db)):
    from ..services.ai.task_presentation import save_draft
    try:
        return await save_draft(ToolContext(current_user['user_id'],db,PageContext(),session_id=session_id),request.key,request.draft)
    except bank_conversations.ConversationError as error:
        await db.rollback()
        raise _transfer_error(error) from error


@router.post('/presentation/{session_id}/release')
async def presentation_release(session_id: str, request: PresentationAction,
                               current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    from ..services.ai.task_presentation import release
    try:
        return await release(ToolContext(current_user['user_id'], db, PageContext(), session_id=session_id),
                             request.key, request.mode, request.request_id, request.draft)
    except Exception as error:
        await db.rollback()
        if isinstance(error, bank_conversations.ConversationError):
            raise _transfer_error(error) from error
        raise HTTPException(409, detail={'message': '当前任务无法安全接管或结束，请先核对原卡片状态。'}) from error


def _card_context(db: AsyncSession, current_user: dict, session_id: str, request_id: str) -> task_cards.CardContext:
    return task_cards.CardContext(db=db, bank=get_bank_api(), user_id=current_user["user_id"],
                                  session_id=session_id, request_id=request_id, actor="user")


def _is_card_error(error: Exception) -> bool:
    """各业务校验错误都带 code 与 message，统一转为 HTTP 错误；其他异常照常上抛。"""
    if isinstance(error, bank_conversations.ConversationError):
        return True
    return isinstance(getattr(error, "code", None), str) and isinstance(getattr(error, "message", None), str)


@router.post("/task-sessions/{session_id}/cards/{card_type}/{card_id}/changes")
async def change_task_card(session_id: str, card_type: str, card_id: str, request: TaskCardChangeRequest,
                           current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    """本人修改、清空或勾选任务卡字段；与模型工具走同一个业务处理器。"""
    try:
        await bank_conversations.get(db, current_user["user_id"], session_id)
        return await task_cards.user_change(_card_context(db, current_user, session_id, request.request_id),
                                            card_type, card_id, request.card_version, request.changes)
    except Exception as error:
        if not _is_card_error(error):
            raise
        await db.rollback()
        raise _transfer_error(error) from error


@router.post("/task-sessions/{session_id}/cards/{card_type}/{card_id}/cancel")
async def cancel_task_card(session_id: str, card_type: str, card_id: str, request: TaskCardCancelRequest,
                           current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    try:
        await bank_conversations.get(db, current_user["user_id"], session_id)
        return await task_cards.user_cancel(_card_context(db, current_user, session_id, request.request_id),
                                            card_type, card_id, request.card_version)
    except Exception as error:
        if not _is_card_error(error):
            raise
        await db.rollback()
        raise _transfer_error(error) from error


@router.post("/chat")
async def chat(turn: tuple[ChatRequest, str] = Depends(_admit_chat_turn),
               db: AsyncSession = Depends(get_db)) -> dict:
    request, user_id = turn
    try:
        request, history, full_history, recorded = await _prepare(request, user_id, db)
        if recorded is not None:
            return await _replay_turn(request, user_id, db, recorded)
        with debug_trace.capture(user_id, request.request_id, request.debug, request.session_id):
            debug_trace.record('user_request', {'message': request.message, 'page_context': request.page_context.model_dump(), 'history': history})
            context = ToolContext(
                user_id, db, request.page_context,
                original_message=request.message,
                input_mode=request.input_mode,
                request_id=request.request_id,
                session_id=request.session_id,
                session_version=request.session_version,
                reference_results=await nova_reference_context.load(db,user_id,request.session_id),
                bank_api=get_bank_api(),
            )
            history, context = await history_scope.apply(context, full_history)
            debug_trace.record('history_scope', {'history': history, 'closed_task_index': context.history_index})
            reply = await nova.chat(bank_conversations.redact(request.message), history, context=context)
            reply = await _finish(request, user_id, db, reply)
            debug_trace.record('final_response', reply)
            return reply
    except LLMError as error:
        raise HTTPException(status_code=503, detail=_error_detail(error)) from None
    except (ManagerError, TaskError, BankApiError, BankError,
            bank_conversations.ConversationError) as error:
        await db.rollback()
        raise _transfer_error(error) from error


def _sse(event: dict) -> str:
    return f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


async def _stream_events(queue: asyncio.Queue[dict | None], run: Callable[[], Coroutine[object, object, None]],
                         *, opening: dict | None = None) -> AsyncIterator[str]:
    if opening is not None:
        yield _sse(opening)
    task = asyncio.create_task(run())
    try:
        while True:
            try:
                async with asyncio.timeout(SSE_HEARTBEAT_SECONDS):
                    event = await queue.get()
            except TimeoutError:
                # Keep the proxy connection open without emitting reply text or restarting the turn.
                yield ": keep-alive\n\n"
                continue
            if event is None:
                return
            yield _sse(event)
    finally:
        # A disconnected client should not leave model calls or tool work running.
        if not task.done():
            task.cancel()
        # The ASGI disconnect scope is already cancelled. Let the worker finish
        # its audit and database cleanup before the request releases its session.
        with CancelScope(shield=True):
            await asyncio.gather(task, return_exceptions=True)


@router.post("/chat/stream")
async def chat_stream(turn: tuple[ChatRequest, str] = Depends(_admit_chat_turn),
                      db: AsyncSession = Depends(get_db)) -> StreamingResponse:
    """与 /chat 同一套工具与事实规则；先tool进度，模型生成正文时实时推送delta，最后done/error。

    已推送的正文与最终回复不一致时（生成中断或被替换），先发reset再补发最终回复。

    认证与参数错误仍在开始推送前以 HTTP 状态码返回；done 的内容与 /chat 的响应体相同。
    """
    request, user_id = turn
    timing = perf_timing.new(request.request_id)
    timing_tokens = perf_timing.activate(timing)
    try:
        #取出历史对话，request验证码信息脱敏
        with perf_timing.span("准备会话与历史 _prepare"):
            request, history, full_history, recorded = await _prepare(request, user_id, db)
    except (ManagerError, TaskError, BankApiError, BankError,
            bank_conversations.ConversationError) as error:
        perf_timing.deactivate(timing_tokens)
        await db.rollback()
        raise _transfer_error(error) from error
    if recorded is not None:
        perf_timing.deactivate(timing_tokens)
        reply = await _replay_turn(request, user_id, db, recorded)

        async def saved_events():
            yield _sse({'type': 'done', **jsonable_encoder(reply)})

        return StreamingResponse(saved_events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    timing["request_id"] = request.request_id
    queue: asyncio.Queue[dict | None] = asyncio.Queue()
    with perf_timing.span("读取引用上下文 reference_context"):
        reference_results = await nova_reference_context.load(db,user_id,request.session_id)
    perf_timing.deactivate(timing_tokens)
    context = ToolContext(
        user_id, db, request.page_context,
        original_message=request.message,
        input_mode=request.input_mode,
        request_id=request.request_id,
        session_id=request.session_id,
        session_version=request.session_version,
        reference_results=reference_results,
        bank_api=get_bank_api(),
    )

    async def emit(event: dict) -> None:
        if event.get("type") != "delta" or not timing.get("first_delta"):
            if event.get("type") == "delta":
                timing["first_delta"] = True
            perf_timing.mark(f"→前端 {event.get('type')}" + (f" {event['name']}" if event.get("name") else ""))
        await queue.put(event)

    async def run() -> None:
        tokens = perf_timing.activate(timing)
        try:
            with debug_trace.capture(user_id, request.request_id, request.debug, request.session_id):
                debug_trace.record('user_request', {'message': request.message, 'page_context': request.page_context.model_dump(), 'history': history})
                # 默认上下文只含未结束任务图的对话；已结束的任务留索引，由 read_task_history 按需读取
                with perf_timing.span("历史范围裁剪 history_scope"):
                    scoped_history, scoped = await history_scope.apply(context, full_history)
                debug_trace.record('history_scope', {'history': scoped_history,
                                                     'closed_task_index': scoped.history_index})
                # 送进对话
                with perf_timing.span("nova.chat"):
                    result = await nova.chat(bank_conversations.redact(request.message), scoped_history, context=scoped, on_event=emit)
                with perf_timing.span("附加任务状态并保存对话 _finish"):
                    result = await _finish(request, user_id, db, result)
                debug_trace.record('final_response', result)
            await queue.put({"type": "done", **jsonable_encoder(result)})
        except asyncio.CancelledError:
            # Release the turn's transaction before HTTP audit finalization.
            with CancelScope(shield=True):
                await db.rollback()
            raise
        except LLMError as error:
            await queue.put({"type": "error", **_error_detail(error)})
        except Exception:
            logger.exception("NOVA 流式对话失败")
            await queue.put({"type": "error", "code": "NOVA_STREAM_FAILED",
                             "message": "NOVA 暂时无法完成查询，请稍后重试。"})
        finally:
            perf_timing.log(timing)
            perf_timing.deactivate(tokens)
            await queue.put(None)

    return StreamingResponse(_stream_events(queue, run), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class TaskSpaceContinue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_context: PageContext = Field(default_factory=PageContext)
    debug: bool = False
    voice_output: bool = False


async def _admit_space_continuation(session_id: str, current_user: dict = Depends(get_current_user)
                                    ) -> AsyncIterator[str | None]:
    user_id = current_user['user_id']
    key = (user_id, session_id, ':continuation')
    if key in _running_turns:
        yield None
        return
    _running_turns.add(key)
    try:
        yield user_id
    finally:
        _running_turns.discard(key)


@router.post('/conversations/{session_id}/task-space/continue')
async def continue_task_space(session_id: str, request: TaskSpaceContinue,
                              user_id: str | None = Depends(_admit_space_continuation),
                              db: AsyncSession = Depends(get_db)):
    """Continue task graphs after the user finished a card that a prepare node waited on.

    The browser only signals that a card changed; live card state decides whether any waiting
    node moved. Nothing to continue returns `{"resumed": false}`; otherwise the reply streams
    with the same events as /chat/stream, led by a `resume` event naming the new request.
    """
    from ..services.ai import task_graph_resume
    if user_id is None:
        return JSONResponse({'resumed': False})
    try:
        conversation = await bank_conversations.get(db, user_id, session_id)
        context = ToolContext(user_id, db, request.page_context, session_id=session_id,
                              reference_results=await nova_reference_context.load(db, user_id, session_id),
                              bank_api=get_bank_api())
        continuation = await task_graph_resume.prepare(context, conversation['messages'])
    except (ManagerError, bank_conversations.ConversationError) as error:
        await db.rollback()
        raise _transfer_error(error) from error
    if continuation is None:
        return JSONResponse({'resumed': False})
    request_id = continuation.context.request_id
    queue: asyncio.Queue[dict | None] = asyncio.Queue()

    async def run() -> None:
        try:
            with debug_trace.capture(user_id, request_id, request.debug, session_id):
                debug_trace.record('graph_continuation', {'request_id': request_id,
                                                          'touched': continuation.space['touched']})
                result = await task_graph_resume.execute(continuation, on_event=queue.put)
                result = await _attach_state(user_id, db, session_id, request_id, request.page_context, result)
                await bank_conversations.append_reply(db, user_id, session_id, request_id, result['reply'])
                if request.voice_output:
                    result = {**result, 'voice_reply': await voice_reply.compose('继续已完成的任务卡', result, request_id)}
                result = {**result, 'session_id': session_id, 'request_id': request_id}
                debug_trace.record('final_response', result)
            await queue.put({"type": "done", **jsonable_encoder(result)})
        except asyncio.CancelledError:
            with CancelScope(shield=True):
                await db.rollback()
            raise
        except LLMError as error:
            await queue.put({"type": "error", **_error_detail(error)})
        except Exception:
            logger.exception("NOVA 任务图续接失败")
            await queue.put({"type": "error", "code": "NOVA_CONTINUE_FAILED",
                             "message": "任务卡已完成，但后续步骤暂时无法继续，请稍后在对话中重试。"})
        finally:
            await queue.put(None)

    opening = {'type': 'resume', 'request_id': request_id}
    return StreamingResponse(_stream_events(queue, run, opening=opening), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get('/conversations/{session_id}/task-graphs')
async def task_graphs(session_id: str, current_user: dict = Depends(get_current_user),
                      db: AsyncSession = Depends(get_db)) -> list[dict]:
    from ..services.bank import nova_task_graphs
    from ..services.ai import task_graph_status
    try:
        graphs = await nova_task_graphs.graphs(db, current_user['user_id'], session_id)
        if not graphs:
            return []
        # Status follows the cards' live state, including cancellations made on the cards.
        states = await task_graph_status.card_states(ToolContext(current_user['user_id'], db, PageContext(),
                                                                 session_id=session_id))
        return [task_graph_status.for_client(task_graph_status.derive(graph, states)) for graph in graphs]
    except bank_conversations.ConversationError as error:
        raise HTTPException(error.status_code, detail={'code': 'CONVERSATION_NOT_FOUND', 'message': error.message}) from error


class WealthCardState(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=1)
    execution_plan_id: str | None = Field(default=None, min_length=1, max_length=64)
    closed: bool = False
    paused: bool | None = None
    reset_draft: bool = False
    backtrack_stage: Literal['match','cash_management','stable','growth','candidates','selected','budget','amounts','purchase_review','allocation','details','holdings','redemption_input','trade'] | None = None
    backtrack_token: str | None = Field(default=None,min_length=1,max_length=64)
    accept_backtrack: bool = False
    switch_to: Literal['planning','recommend'] | None = Field(default=None, description='改为另一种办理方式：关闭本卡并新开整体规划卡或目标产品推荐卡')


class ExecutionAction(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    version:int=Field(ge=1)
    debug:bool=False
    debug_request_id:str|None=Field(default=None,min_length=8,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')


@router.get('/execution-queues/{session_id}')
async def execution_status(session_id:str,current_user:dict=Depends(get_current_user),db:AsyncSession=Depends(get_db)):
    from ..services.ai import execution_queue as queue
    try:
        row=await queue.load(ToolContext(current_user['user_id'],db,PageContext(),session_id=session_id))
        return queue.public(row)
    except bank_conversations.ConversationError as error:raise _transfer_error(error) from error


@router.post('/execution-queues/{session_id}/advance')
async def execution_advance(session_id:str,request:ExecutionAction,current_user:dict=Depends(get_current_user),db:AsyncSession=Depends(get_db)):
    from ..services.ai import execution_queue as queue
    try:
        context=ToolContext(current_user['user_id'],db,PageContext(),session_id=session_id,bank_api=get_bank_api())
        row=await queue.load(context)
        if not row or row.version!=request.version:raise bank_conversations.ConversationError('队列已更新，请刷新进度。',409)
        with debug_trace.capture(current_user['user_id'], request.debug_request_id or uuid4().hex,
                                 request.debug, session_id):
            debug_trace.record('queue_advance', {'session_id': session_id, 'version': request.version, 'queue': queue.public(row)})
            reply=await queue.advance(context)
            reply.pop('_execution_grounded',None)
            from ..services.ai.wealth_cards import cards
            reply['wealth_cards']=await cards(db,current_user['user_id'],session_id)
            if await db.get(NovaSessionORM,session_id):reply.update(await get_session(db,current_user['user_id'],session_id))
            from ..services.bank import nova_bill_results
            root_request = (reply.get('execution_queue') or {}).get('request_id')
            if root_request:
                reply['bill_result_cards'] = await nova_bill_results.save(db,current_user['user_id'],session_id,root_request,reply)
                from ..services.bank import nova_wealth_views
                reply['wealth_product_views'] = await nova_wealth_views.save(db,current_user['user_id'],session_id,root_request,reply)
                await db.commit()
            debug_trace.record('final_response',reply)
            return reply
    except bank_conversations.ConversationError as error:raise _transfer_error(error) from error


@router.post('/execution-queues/{session_id}/stop')
async def execution_stop(session_id:str,request:ExecutionAction,current_user:dict=Depends(get_current_user),db:AsyncSession=Depends(get_db)):
    from ..services.ai import execution_queue as queue
    try:return await queue.stop(ToolContext(current_user['user_id'],db,PageContext(),session_id=session_id),request.version)
    except bank_conversations.ConversationError as error:raise _transfer_error(error) from error


@router.get("/wealth-sessions/{session_id}")
async def wealth_session(session_id: str, current_user: dict = Depends(get_current_user),
                         db: AsyncSession = Depends(get_db)):
    from ..services.ai.wealth_cards import cards
    from ..integrations.wealth_authorization import WealthPolicyError
    try:
        return await cards(db, current_user['user_id'], session_id)
    except WealthPolicyError as error:
        raise _transfer_error(error) from error


@router.post("/wealth-sessions/{session_id}/cards/{task_id}")
async def wealth_card_state(session_id: str, task_id: str, request: WealthCardState,
                            current_user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    from ..services.ai.wealth_cards import save_state
    from ..integrations.wealth_authorization import WealthPolicyError
    try:
        return await save_state(db, current_user['user_id'], session_id, task_id, request.version, request)
    except WealthPolicyError as error:
        await db.rollback()
        raise _transfer_error(error) from error


class WealthViewShare(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    product_id: str = Field(min_length=1,max_length=120)
    product_version: int = Field(ge=1)
    share_class: Literal['A','C'] | None = None


class WealthViewProduct(BaseModel):
    """卡上一张候选卡片（一只基金）：product_id 为当前显示的份额，shares 为可切换的全部份额。"""
    model_config = ConfigDict(extra='forbid', strict=True)
    product_id: str = Field(min_length=1,max_length=120)
    product_version: int = Field(ge=1)
    name: str = Field(max_length=120)
    bucket: Literal['cash_management','stable','growth'] | None = None
    family_id: str | None = Field(default=None,max_length=120)
    shares: list[WealthViewShare] = Field(default_factory=list,max_length=6)
    # 赎回卡上的一行持仓：持仓编号、持有与可赎份额。
    position_key: str | None = Field(default=None,max_length=200)
    units: str | None = Field(default=None,max_length=40)
    redeemable_units: str | None = Field(default=None,max_length=40)


Bucket = Literal['cash_management','stable','growth']


class WealthSelectionHint(BaseModel):
    """规划卡上本人看到的候选池选择提示（展示用，不是交易许可）。"""
    model_config = ConfigDict(extra='forbid', strict=True)
    description: str = Field(default='',max_length=400)
    warning: str = Field(default='',max_length=400)
    required: list[Bucket] = Field(default_factory=list,max_length=3)
    missing: list[Bucket] = Field(default_factory=list,max_length=3)


class WealthAllocationBucket(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    bucket: Bucket
    current_fen: int | None = None
    target_fen: int
    target_ratio: str = Field(max_length=24)


class WealthAllocationPosition(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    product_id: str = Field(min_length=1,max_length=120)
    name: str = Field(max_length=120)
    bucket: Bucket
    current_fen: int
    target_fen: int
    role: Literal['advice','selected','holding']


class WealthAllocationView(BaseModel):
    """规划卡配置核对页上本人看到的配置建议（展示用，不是交易许可）。"""
    model_config = ConfigDict(extra='forbid', strict=True)
    cash_residual_fen: int
    buckets: list[WealthAllocationBucket] = Field(default_factory=list,max_length=3)
    positions: list[WealthAllocationPosition] = Field(default_factory=list,max_length=40)


class WealthViewContext(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: int = Field(ge=1)
    selection_kind: Literal['positions','products'] | None = None
    search_mode: Literal['name','category'] | None = None
    name_query: str = Field(default='',max_length=120)
    search_category: str = Field(default='',max_length=120)
    search_request_id: str | None = Field(default=None,max_length=128)
    risk_answers: dict[str,int] = Field(default_factory=dict,max_length=9)
    visible_products: list[WealthViewProduct] = Field(default_factory=list,max_length=60)
    selected_products: list[WealthViewProduct] = Field(default_factory=list,max_length=160)
    cash_field: Literal['reserve','investment','total'] | None = None
    cash_yuan: str = Field(default='',max_length=24,pattern=r'^(?:\d+(?:\.\d{0,2})?)?$')
    amounts_yuan: dict[str,str] = Field(default_factory=dict,max_length=160)
    selection_hint: WealthSelectionHint | None = None
    # 赎回卡“填写赎回数量”页上每只持仓的输入：持仓 position_key → {mode 输入方式, value 数值, redemption 赎回方式}。
    redemption_inputs: dict[str, dict[str, str]] = Field(default_factory=dict, max_length=60)
    # 风险评估卡上本人是否勾选了“成年、完全民事行为能力”声明；产品查看卡的净值观察范围；收益卡的统计周期。
    risk_adult: bool | None = None
    chart_period: Literal['1m','3m','1y'] | None = None
    allocation: WealthAllocationView | None = None
    selection_reviewed: bool = False
    completed_stages: list[Literal['match','cash_management','stable','growth','candidates','selected','budget','amounts','purchase_review','allocation','details','holdings','redemption_input','trade']] = Field(default_factory=list,max_length=16)

    @field_validator('amounts_yuan')
    @classmethod
    def valid_amounts(cls,value):
        import re
        if any(len(k)>120 or not re.fullmatch(r'(?:\d{1,12}(?:\.\d{0,2})?)?',v) for k,v in value.items()):
            raise ValueError('金额输入格式不合法')
        return value

    @field_validator('risk_answers')
    @classmethod
    def valid_risk_answers(cls,value):
        from ..domain.wealth_risk import QUESTIONS
        ids={question[0] for question in QUESTIONS}
        if any(key not in ids or type(answer) is not int or not 0<=answer<=3
               for key,answer in value.items()):
            raise ValueError('风险问卷答案不合法')
        return value


@router.post('/wealth-sessions/{session_id}/cards/{task_id}/view')
async def wealth_card_view(session_id:str,task_id:str,request:WealthViewContext,
        current_user:dict=Depends(get_current_user),db:AsyncSession=Depends(get_db)):
    from sqlalchemy import update
    from ..models.wealth import WealthConversationORM
    from ..services.ai.wealth_cards import require_card
    from ..integrations.wealth_authorization import WealthPolicyError, lock_profile
    try:
        await lock_profile(db,current_user['user_id'])
        row=await require_card(db,current_user['user_id'],task_id)
        if row.data['nova_session_id']!=session_id or row.version!=request.version:
            raise WealthPolicyError('理财卡片已变化，请重新读取','STALE_WEALTH_CARD',409)
        # Non-authorizing visible context only; all product identities are re-read
        # from the bank if the submodel subsequently resolves an ordinal.
        view = {**(row.data.get('view_context') or {}), **request.model_dump(exclude={'version'}, exclude_unset=True)}
        saved=await db.execute(update(WealthConversationORM).where(WealthConversationORM.session_id==task_id,
            WealthConversationORM.version==request.version).values(data={**row.data,'view_context':view}))
        if saved.rowcount!=1:
            raise WealthPolicyError('理财卡片已变化，请重新读取','STALE_WEALTH_CARD',409)
        await db.commit()
        return {'saved':True}
    except WealthPolicyError as error:
        await db.rollback()
        raise _transfer_error(error) from error
