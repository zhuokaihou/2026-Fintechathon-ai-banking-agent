"""申请虚拟卡任务卡：选择关联的本人借记账户，生成确认信息后由本人确认。

数据源是 NovaSessionORM.state["card_operations"] 中 kind="virtual" 的条目：account_id、notice、operation_id。
本人在卡上选账户、生成确认信息，与模型 manage_task_card 写入、submit=true 都只走 apply_changes()。
"""
from __future__ import annotations

from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from ...audit.spans import audited
from .base import CardContext, TaskCardError, bump, card_result, check_version, copy_state, load_session, receipt, record_receipt
from .card_common import (GROUP, ID, MAX_TASKS, awaiting, card_status, close, debit_accounts, find_kind_entry,
                          open_operation, operation_of, operation_reply, operation_summary, submit_after_save)
from .card_common import read as read_cards

KIND, LABEL = "virtual", "申请虚拟卡"


class VirtualCardValues(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    account_id: str | None = Field(default=None, min_length=1, max_length=32,
        description="虚拟卡关联的本人借记账户：填 options.accounts 中的 option_id")


class VirtualCardChanges(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    set: VirtualCardValues = Field(default_factory=VirtualCardValues, description="要写入卡片的字段")
    submit: bool = Field(default=False, description=(
        "true 表示让银行按卡上内容生成确认信息（不执行）。用户明确要申请时填 true"))

    def empty(self) -> bool:
        return not self.set.model_dump(exclude_none=True) and not self.submit


def _account(entry: dict, accounts: list[dict]) -> str | None:
    return entry.get("account_id") or (accounts[0]["account_id"] if accounts else None)


def card_view(entry: dict, accounts: list[dict], operation: dict | None) -> dict:
    status = card_status(entry, operation)
    account_id = _account(entry, accounts)
    editable = status in {"DRAFT", "AWAITING_CONFIRMATION"}
    return {
        "card_id": entry[ID], "card_type": "card_virtual", "version": entry.get("card_version", 0), "status": status,
        "fields": {"account_id": account_id,
                   "account_label": next((item["label"] for item in accounts if item["account_id"] == account_id), None)},
        "options": {"accounts": [{"option_id": item["account_id"], "label": item["label"],
                                  "selected": item["account_id"] == account_id} for item in accounts]},
        "missing_fields": (["关联借记账户"] if not account_id else []) if editable else [],
        "notice": entry.get("notice"),
        "operation": operation_summary(operation),
        "awaiting_user": awaiting(status),
        "editable": editable,
        "cancellable": status in {"DRAFT", "AWAITING_CONFIRMATION", "AWAITING_MFA"},
        "agent_released": bool(entry.get("agent_released")),
    }


@audited("cards")
async def apply_changes(context: CardContext, *, card_id: str | None, expected_version: int | None,
                        changes: VirtualCardChanges) -> dict:
    cc = context
    payload = ["card_virtual.changes", cc.session_id, card_id, expected_version,
               changes.model_dump(mode="json", exclude_defaults=True)]
    receipt_id, payload_digest, previous = await receipt(cc, payload)
    row = await load_session(cc, create=card_id is None)
    if previous:
        return await card_result(cc, row, GROUP, ID, previous.response["card_id"],
                                 changed=previous.response.get("changed", []), replayed=True)
    accounts = await debit_accounts(cc.db, cc.user_id)
    state = copy_state(row)
    rejected: list[str] = []
    account_id = changes.set.account_id
    if account_id is not None and account_id not in {item["account_id"] for item in accounts}:
        if cc.actor == "user":
            raise TaskCardError("关联账户不在可选借记账户中", "ACCOUNT_INVALID", 422)
        rejected.append("关联借记账户")
        account_id = None
    if card_id is None:
        entry = {ID: uuid4().hex, "kind": KIND, "origin_request_id": cc.request_id, "action": "card_apply_virtual",
                 "account_id": account_id, "notice": None, "operation_id": None, "closed": False, "card_version": 0}
        state[GROUP] = (list(state.get(GROUP, [])) + [entry])[-MAX_TASKS:]
        changed = ["新建任务卡"]
    else:
        if changes.empty():
            raise TaskCardError("没有提供要修改的字段", "CARD_TASK_NO_CHANGE", 422)
        entry = find_kind_entry(state, card_id, KIND, LABEL)
        check_version(cc, entry, expected_version)
        operation = await operation_of(cc.db, cc.user_id, entry)
        if not card_view(entry, accounts, operation)["editable"]:
            raise TaskCardError("这张申请虚拟卡任务已确认或已结束，不能再修改", "TASK_NOT_EDITABLE", 409)
        changed = ["关联借记账户"] if account_id is not None and account_id != entry.get("account_id") else []
        if account_id is not None:
            entry["account_id"] = account_id
        entry["notice"] = None
    submit = changes.submit and not (rejected and cc.actor == "agent")
    if card_id is not None and not changed and not submit:
        result = await card_result(cc, row, GROUP, ID, card_id, changed=[], rejected=rejected,
                                   error="CARD_TASK_NO_CHANGE", message="卡片上已是这些内容，没有修改。")
        await cc.db.rollback()
        return result
    if card_id is not None and changed:
        from .card_common import cancel_open_preview
        await cancel_open_preview(cc, entry)
    bump(entry)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": entry[ID], "changed": changed, "rejected": rejected})
    await cc.db.commit()
    extra = {}
    if submit:
        async def _submit(item: dict) -> None:
            account = _account(item, accounts)
            if not account:
                raise TaskCardError("生成确认信息前请选择关联借记账户", "CARD_TASK_INCOMPLETE", 422)
            await open_operation(cc, item, action="card_apply_virtual", account_id=account)
        done = await submit_after_save(cc, entry[ID], KIND, LABEL, _submit)
        row = done.pop("row")
        extra = done
        if not extra:
            changed.append("生成确认信息")
    return await card_result(cc, row, GROUP, ID, entry[ID], changed=changed, rejected=rejected, **extra)


async def cancel(context: CardContext, *, card_id: str, expected_version: int | None) -> dict:
    return await close(context, card_id=card_id, expected_version=expected_version, kind=KIND, label=LABEL)


async def read(cc: CardContext, *, card_id: str | None) -> dict:
    return await read_cards(cc, "card_virtual", card_id, LABEL)


async def ground_agent_changes(cc: CardContext, changes: VirtualCardChanges) -> tuple[VirtualCardChanges, list[str]]:
    return changes, []


def reply(result: dict, rejected: list[str]) -> str:
    card = result.get("card") or {}
    rejected = [*rejected, *result.get("rejected", [])]
    if result.get("error") == "CARD_TASK_NO_CHANGE":
        text = "申请虚拟卡任务卡上已是这些内容，没有修改。"
    else:
        text = operation_reply(card, "申请虚拟卡") or ""
        if not text:
            account = (card.get("fields") or {}).get("account_label")
            text = "已在聊天中打开申请虚拟卡任务卡" + (f"（关联账户：{account}）" if account else "") + "，尚未生成确认信息"
            if result.get("submit_error"):
                text += "：" + result["submit_error"]["message"]
            if card.get("missing_fields"):
                text += "；还需补充：" + "、".join(card["missing_fields"])
            text += "。核对后生成确认信息，再由本人确认；NOVA 不能代为确认。"
    if rejected:
        text += "\n未能确认以下内容，未写入：" + "、".join(rejected) + "。"
    return text
