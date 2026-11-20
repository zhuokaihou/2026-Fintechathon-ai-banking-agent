"""账单修改确认卡：标签、分类与商户规则、月度预算、异常核对、周期计划与预测开关、商户别名/归并/拆分/撤销等。

数据源是 NovaBillActionORM（加密载荷中的 arguments、title、lines、fields、card_version）。
这是确认卡：卡上展示待保存的修改及其影响，本人只能确认保存或取消，不在卡上编辑字段。
模型 manage_task_card 新建确认卡、在同一张卡上替换为新的修改内容（重新校验、重置有效期、版本加一）或撤销卡片；
确认保存只能由本人点击，且只按卡上当前版本执行。
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from ...audit.spans import audited
from ....schemas.nova_bills import BillChange, PrepareBillChange
from .base import CardContext, TaskCardError

LABEL = "账单修改"
STATUSES = {"pending": "AWAITING_CONFIRMATION", "completed": "COMPLETED", "cancelled": "CANCELLED", "expired": "EXPIRED"}


class BillChanges(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=False)
    change: BillChange | None = Field(default=None, description=(
        "要保存的账单设置修改（按 action 区分类型；对象、版本和异常指纹先用查询工具取得，归并/拆分先预览并原样传 digest）。"
        "update 时整体替换卡上的修改内容"))

    def empty(self) -> bool:
        return self.change is None


def card_view(public: dict, payload: dict) -> dict:
    """卡上展示的全部内容：标题、逐项修改前后、完整影响说明、有效期与状态；模型另可读到结构化的修改参数。"""
    status = STATUSES.get(public["status"], public["status"])
    pending = status == "AWAITING_CONFIRMATION"
    return {
        "card_id": public["action_id"], "card_type": "bill", "version": payload.get("card_version", 0),
        "status": status,
        "fields": {"title": public["title"], "items": public.get("fields", []),
                   "change": (payload.get("arguments") or {}).get("change")},
        "options": {}, "lines": public["lines"], "expires_at": public["expires_at"], "notice": public["notice"],
        "missing_fields": [],
        "awaiting_user": ["等待本人在卡片上确认保存"] if pending else [],
        "editable": pending, "cancellable": pending, "agent_released": False,
    }


def _selected_tx(cc: CardContext) -> str | None:
    page = cc.page
    if page is None:
        return None
    selected = page.selected.id if getattr(page, "selected", None) else None
    workspace = getattr(page, "bill_workspace", None)
    if selected is None and workspace and workspace.selected and workspace.selected.type == "transaction":
        selected = workspace.selected.id
    return selected


async def _result(cc: CardContext, public: dict, **extra) -> dict:
    from ...bank import nova_bills
    return {**extra, "card_id": public["action_id"], "card": public["card"],
            "bill_actions": await nova_bills.cards(cc.db, cc.user_id, cc.session_id)}


def _error(error) -> TaskCardError:
    return TaskCardError(error.message, error.code, getattr(error, "status_code", 409))


@audited("bills")
async def apply_changes(context: CardContext, *, card_id: str | None, expected_version: int | None,
                        changes: BillChanges) -> dict:
    """新建（card_id 为 None）确认卡，或在同一张待确认卡上替换修改内容。不保存任何账单设置。"""
    from ...bank import nova_bills
    from ...bank.transfer_service import BankError
    cc = context
    if changes.change is None:
        raise TaskCardError("请提供要保存的账单设置修改", "BILL_CHANGE_REQUIRED", 422)
    arguments = PrepareBillChange(change=changes.change)
    try:
        if card_id is None:
            public = await nova_bills.prepare(cc.db, cc.user_id, cc.session_id, cc.request_id, arguments, _selected_tx(cc))
            return await _result(cc, public, changed=["新建任务卡"], rejected=[])
        public, changed = await nova_bills.revise(cc.db, cc.user_id, cc.session_id, card_id, arguments,
                                                  _selected_tx(cc), expected_version)
    except BankError as error:
        await cc.db.rollback()
        raise _error(error) from error
    if not changed:
        return await _result(cc, public, changed=[], rejected=[], error="BILL_CARD_NO_CHANGE",
                             message="卡片上已是这项修改，没有变化。")
    return await _result(cc, public, changed=["修改内容"], rejected=[])


@audited("bills")
async def cancel(context: CardContext, *, card_id: str, expected_version: int | None) -> dict:
    from ...bank import nova_bills
    from ...bank.transfer_service import BankError
    cc = context
    try:
        public = await nova_bills.decide(cc.db, cc.user_id, cc.session_id, card_id, "cancel", expected_version)
    except BankError as error:
        await cc.db.rollback()
        raise _error(error) from error
    return await _result(cc, public)


async def read(cc: CardContext, *, card_id: str | None) -> dict:
    from ...bank import nova_bills
    from ...bank.transfer_service import BankError
    try:
        cards = [item["card"] for item in await nova_bills.cards(cc.db, cc.user_id, cc.session_id)]
    except BankError:
        return {"cards": []}
    if card_id is None:
        return {"cards": [card for card in cards if card["status"] == "AWAITING_CONFIRMATION"]}
    card = next((card for card in cards if card["card_id"] == card_id), None)
    if card is None:
        raise TaskCardError(f"指定的{LABEL}任务卡不存在或不属于当前会话", "TASK_CARD_NOT_FOUND", 404)
    return {"card": card}


async def ground_agent_changes(cc: CardContext, changes: BillChanges) -> tuple[BillChanges, list[str]]:
    return changes, []


def reply(result: dict, rejected: list[str]) -> str:
    card = result.get("card") or {}
    fields = card.get("fields") or {}
    title = fields.get("title") or "账单修改"
    if result.get("error") == "BILL_CARD_NO_CHANGE":
        return "确认卡上已是这项修改，没有变化。"
    if card.get("status") == "CANCELLED":
        return f"“{title}”确认卡已取消，账单设置没有改变。"
    if card.get("status") == "COMPLETED":
        return f"“{title}”已由本人确认保存。"
    items = "；".join(
        f"{item['label']}：{item['value']}" if item.get("value") is not None
        else f"{item['label']}：{item.get('before')} → {item.get('after')}" for item in fields.get("items") or [])
    head = "已更新确认卡" if "修改内容" in (result.get("changed") or []) else "已生成确认卡"
    return (f"{head}“{title}”" + (f"：{items}" if items else "") + "。尚未保存，15 分钟内请本人在卡片上确认保存；"
            "聊天中的“确认”不会执行。")
