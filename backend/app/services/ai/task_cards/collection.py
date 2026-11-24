"""收款草稿卡：本人向一位或多位联系人请求付款。

数据源是 NovaSessionORM.state["collection_cards"] 的条目。本人在卡上勾选付款人、改金额/AA 方式/备注/收款账户，
与模型 manage_task_card 修改，都只走 apply_changes()。发出收款申请只能由本人在卡片上点击，且只按卡上保存的内容发送。
"""
from __future__ import annotations

from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ...audit.spans import audited
from ...bank.collection_directory import collection_accounts, collection_contacts
from ..collection_manager import (PayerEdit, _apply_payers, _changes, _match, _mode_line, _normalized_card,
                                  per_payer_fen)
from ...bank.transfer_service import PAYER_TYPE_LABELS
from .base import (CardContext, TaskCardError, bump, card_result, check_version, copy_state, find_entry,
                   load_session, read_cards, receipt, record_receipt)

GROUP, ID, VIEW_GROUP, LABEL = "collection_cards", "collection_id", "collection_cards", "收款"
MAX_CARDS = 30

ClearableField = Literal["amount", "note"]


class CollectionFieldValues(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    amount_fen: int | None = Field(default=None, ge=1, le=2_000_000_000, description=(
        "整数分。split_equally=true 时是包括本人在内所有人合计的总额，false 时是每位付款人各付的金额"))
    split_equally: bool | None = Field(default=None, description=(
        "true：amount_fen 是总额，由本人和全部付款人一起 AA 均分（本人也算一份，付款人各付一份）；"
        "false：每位付款人各付 amount_fen。用户没提方式时省略"))
    note: str | None = Field(default=None, min_length=1, max_length=256, description="备注")
    receive_account_id: str | None = Field(default=None, min_length=1, max_length=32,
        description="收款账户：填卡片 options.receive_accounts 中的 option_id")


class CollectionChanges(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    payers: PayerEdit | None = Field(default=None, description=(
        "按姓名指定付款人：names 填用户点名的姓名/备注名，change=set/add/remove 表示替换、增加或移除；"
        "scope=all_saved_contacts 表示全部已保存联系人。未保存的姓名会列为待补全联系人"))
    select: list[str] = Field(default_factory=list, max_length=20, description=(
        "勾选付款人：填卡片 options.payers 中联系人的 option_id（与卡片上的复选框相同）"))
    deselect: list[str] = Field(default_factory=list, max_length=20, description="取消勾选的付款人 option_id")
    set: CollectionFieldValues = Field(default_factory=CollectionFieldValues, description="要写入的字段")
    clear: list[ClearableField] = Field(default_factory=list, max_length=2, description="要清空的字段：amount 金额、note 备注")

    @model_validator(mode="after")
    def consistent(self):
        if set(self.select) & set(self.deselect):
            raise ValueError("同一付款人不能同时勾选和取消勾选")
        written = {"amount" if key == "amount_fen" else key for key in self.set.model_dump(exclude_none=True)}
        if written & set(self.clear):
            raise ValueError("同一字段不能同时写入和清空")
        return self

    def empty(self) -> bool:
        return (self.payers is None and not self.select and not self.deselect
                and not self.set.model_dump(exclude_none=True) and not self.clear)


# --------------------------------------------------------------------------- 卡片视图

def _account_label(item: dict) -> str:
    return f"{PAYER_TYPE_LABELS.get(item['account_type'], item['account_type'])} · 尾号 {item['card_masked']}"


def card_view(card: dict, contacts: list[dict], accounts: list[dict]) -> dict:
    """卡上展示的全部内容：可勾选的联系人、收款账户选项、金额与方式、待补全或同名待选的联系人。"""
    card = _normalized_card(card, contacts)
    selected = card.get("selected_payer_user_ids", [])
    _, unknown, ambiguous = _match(card.get("requested_names", []), contacts)
    unresolved = [name for name in ambiguous if len({person["user_id"] for person in contacts
                  if name in (person["name"], person["nickname"]) and person["user_id"] in selected}) != 1]
    account = card.get("receive_account_id")
    missing = []
    if not selected:
        missing.append("付款人")
    if not card.get("amount_fen"):
        missing.append("金额")
    if not account:
        missing.append("收款账户")
    if unknown:
        missing.append("待补全联系人：" + "、".join(unknown))
    if unresolved:
        missing.append("同名联系人待选择：" + "、".join(unresolved))
    amount = card.get("amount_fen")
    split = bool(card.get("split_equally"))
    each = per_payer_fen(amount, split, len(selected))
    if amount and split and selected and each is None:
        missing.append("总金额含本人均分后无法精确到分")
    draft = card.get("status") == "DRAFT"
    return {
        "card_id": card[ID], "card_type": "collection", "version": card.get("card_version", 0), "status": card["status"],
        "fields": {"amount_fen": amount, "split_equally": split, "note": card.get("note") or None,
                   # 每位付款人应付（分）：AA 时含本人均分，卡上直接显示这个数。
                   "per_payer_fen": each, **({"split_people": len(selected) + 1} if split else {}),
                   "receive_account_id": account,
                   "receive_account_label": next((_account_label(item) for item in accounts
                                                  if item["account_id"] == account), None),
                   "payer_scope": card.get("target_scope"), "requested_names": card.get("requested_names", []),
                   "selected_payer_count": len(selected)},
        "options": {
            "payers": [{"option_id": person["user_id"], "label": person["label"], "name": person["name"],
                        "nickname": person.get("nickname"), "selected": person["user_id"] in selected}
                       for person in contacts],
            "receive_accounts": [{"option_id": item["account_id"], "label": _account_label(item),
                                  "selected": item["account_id"] == account} for item in accounts],
        },
        "unknown_names": unknown, "ambiguous_names": unresolved,
        "missing_fields": missing if draft else [],
        "summary": _mode_line(card),
        "sent_request_count": len(card.get("payment_request_ids", [])),
        "awaiting_user": ["等待本人在卡片上发出收款申请"] if draft and not missing else [],
        "editable": draft, "cancellable": draft,
        "agent_released": bool(card.get("agent_released")),
    }


# --------------------------------------------------------------------------- 写入

def _apply(card: dict, changes: CollectionChanges, contacts: list[dict]) -> None:
    if changes.payers is not None:
        _apply_payers(card, changes.payers, contacts)
    if changes.select or changes.deselect:
        ids = [user_id for user_id in card.get("selected_payer_user_ids", []) if user_id not in set(changes.deselect)]
        ids = list(dict.fromkeys([*ids, *changes.select]))
        card["selected_payer_user_ids"] = ids
        if changes.deselect:
            removed = {person["user_id"]: person for person in contacts if person["user_id"] in set(changes.deselect)}
            card["requested_names"] = [name for name in card.get("requested_names", []) if not any(
                name in (person["name"], person["nickname"]) for person in removed.values())]
        card["target_scope"] = "named" if ids or card.get("requested_names") else "unspecified"
    values = changes.set
    if "amount" in changes.clear:
        card["amount_fen"] = None
    if values.amount_fen is not None:
        card["amount_fen"] = values.amount_fen
    if values.split_equally is not None:
        card["split_equally"] = values.split_equally
    if "note" in changes.clear:
        card["note"] = ""
    if values.note is not None:
        card["note"] = values.note.strip()
    if values.receive_account_id is not None:
        card["receive_account_id"] = values.receive_account_id


def _validate(cc: CardContext, changes: CollectionChanges, contacts: list[dict],
              accounts: list[dict]) -> tuple[CollectionChanges, list[str]]:
    """勾选的付款人须是卡上列出的联系人，收款账户须在卡片选项中。

    按字段降级：模型给出的值不合格时只丢弃这一项并告知用户；本人提交的不合格值直接拒绝。
    """
    rejected: list[str] = []
    known = {person["user_id"] for person in contacts}
    unknown_ids = [item for item in [*changes.select, *changes.deselect] if item not in known]
    if unknown_ids:
        if cc.actor == "user":
            raise TaskCardError("请从卡片列出的已保存联系人中选择付款人", "COLLECTION_PAYERS_INVALID", 422)
        rejected.append("付款人勾选")
        changes = changes.model_copy(update={"select": [item for item in changes.select if item in known],
                                             "deselect": [item for item in changes.deselect if item in known]})
    account = changes.set.receive_account_id
    if account is not None and account not in {item["account_id"] for item in accounts}:
        if cc.actor == "user":
            raise TaskCardError("请选择本人可用的收款账户", "COLLECTION_ACCOUNT_INVALID", 422)
        rejected.append("收款账户")
        changes = changes.model_copy(update={"set": changes.set.model_copy(update={"receive_account_id": None})})
    return changes, rejected


@audited("transfer")
async def apply_changes(context: CardContext, *, card_id: str | None, expected_version: int | None,
                        changes: CollectionChanges) -> dict:
    """新建（card_id 为 None）或修改一张收款草稿卡。本人与模型都只走这里。"""
    cc = context
    payload = ["collection.changes", cc.session_id, card_id, expected_version,
               changes.model_dump(mode="json", exclude_defaults=True)]
    receipt_id, payload_digest, previous = await receipt(cc, payload)
    row = await load_session(cc, create=card_id is None)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, previous.response["card_id"],
                                 changed=previous.response.get("changed", []), replayed=True)
    contacts = await collection_contacts(cc.db, cc.user_id)
    accounts = await collection_accounts(cc.db, cc.user_id)
    changes, rejected = _validate(cc, changes, contacts, accounts)
    state = copy_state(row)
    if card_id is None:
        cards = state.setdefault(GROUP, [])
        if len(cards) >= MAX_CARDS:
            raise TaskCardError("当前对话的收款卡片已满，请新建对话", "COLLECTION_CARD_LIMIT", 409)
        card = {ID: uuid4().hex, "origin_request_id": cc.request_id, "status": "DRAFT",
                "target_scope": "unspecified", "requested_names": [], "selected_payer_user_ids": [],
                "receive_account_id": accounts[0]["account_id"] if accounts else "",
                "amount_fen": None, "split_equally": False, "note": "", "card_version": 0}
        if changes.payers is not None and changes.payers.change != "remove":
            changes = changes.model_copy(update={"payers": changes.payers.model_copy(update={"change": "set"})})
        cards.append(card)
        before = dict(card)
    else:
        if changes.empty():
            raise TaskCardError("没有提供要修改的字段", "COLLECTION_NO_CHANGE", 422)
        card = find_entry(state, GROUP, ID, card_id, LABEL)
        check_version(cc, card, expected_version)
        if card.get("status") != "DRAFT":
            raise TaskCardError("这张收款卡已发出或已撤销，不能再修改", "COLLECTION_NOT_EDITABLE", 409)
        card.update(_normalized_card(card, contacts))
        before = dict(card)
    _apply(card, changes, contacts)
    changed = _changes(before, card, contacts, accounts)
    if card_id is None:
        changed = ["新建任务卡", *changed]
    elif not changed:
        result = await card_result(cc, row, VIEW_GROUP, ID, card_id, changed=[], rejected=rejected,
                                   error="COLLECTION_NO_CHANGE", message="卡片上已是这些内容，没有修改。")
        await cc.db.rollback()
        return result
    bump(card)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": card[ID], "changed": changed, "rejected": rejected})
    await cc.db.commit()
    return await card_result(cc, row, VIEW_GROUP, ID, card[ID], changed=changed, rejected=rejected)


@audited("transfer")
async def cancel(context: CardContext, *, card_id: str, expected_version: int | None) -> dict:
    cc = context
    receipt_id, payload_digest, previous = await receipt(cc, ["collection.cancel", cc.session_id, card_id, expected_version])
    row = await load_session(cc)
    if previous:
        return await card_result(cc, row, VIEW_GROUP, ID, card_id, replayed=True)
    state = copy_state(row)
    card = find_entry(state, GROUP, ID, card_id, LABEL)
    check_version(cc, card, expected_version)
    if card.get("status") != "DRAFT":
        raise TaskCardError("这张收款卡已发出或已撤销", "TASK_NOT_CANCELLABLE", 409)
    card["status"] = "CANCELLED"
    bump(card)
    row.state = state
    record_receipt(cc, receipt_id, payload_digest, {"card_id": card_id})
    await cc.db.commit()
    return await card_result(cc, row, VIEW_GROUP, ID, card_id)


async def read(cc: CardContext, *, card_id: str | None) -> dict:
    result = await read_cards(cc, VIEW_GROUP, ID, card_id, LABEL)
    if "cards" in result:
        result["cards"] = [card for card in result["cards"] if card["status"] == "DRAFT"]
    return result


async def ground_agent_changes(cc: CardContext, changes: CollectionChanges) -> tuple[CollectionChanges, list[str]]:
    """付款人姓名、金额与方式由模型按用户意思填写；联系人与账户的核对在 apply_changes 中按字段进行。"""
    return changes, []


def reply(result: dict, rejected: list[str]) -> str:
    card = result.get("card") or {}
    if result.get("error") == "COLLECTION_NO_CHANGE":
        text = "没有识别到需要修改的内容，这张收款草稿保持不变。"
    elif card.get("status") == "CANCELLED":
        text = "已撤销这张收款草稿，尚未发出的申请不会发送。"
    else:
        changed = [item for item in result.get("changed", []) if item != "新建任务卡"]
        if "新建任务卡" in result.get("changed", []):
            text = ("请先补全未保存的联系人，再在收款卡片中核对并发出申请。" if card.get("unknown_names")
                    else "收款草稿已生成，请在卡片中核对付款人、金额和收款账户后发出申请。")
        else:
            text = "已更新这张收款草稿：" + "；".join(changed) + "。请在卡片中核对付款人、金额和收款账户。"
        text += card.get("summary", "")
    rejected = [*rejected, *result.get("rejected", [])]
    if rejected:
        text += "以下内容未通过业务核验，未作修改：" + "、".join(rejected) + "。请核对后重试。"
    return text
