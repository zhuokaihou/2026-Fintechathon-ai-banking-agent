"""Owner-scoped NOVA collection drafts; payment requests require a card action."""
import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import update

from ...models.nova_task import NovaSessionORM
from ..bank.collection_directory import collection_accounts as _accounts, collection_contacts as _contacts
from ..bank.payment_request_service import create_payment_request_batch


CLARIFICATIONS = {
    "payer_scope": "你说的“每个人”是指哪一组人？请说明是全部已保存联系人，还是点名具体联系人。",
    "target_draft": "有多张待填写收款卡，请说明第几张或原付款人，不能猜测目标。",
    "intent": "请说明是继续已有收款草稿，还是新建收款申请。",
}
FIELD_LABELS = {"receive_account": "收款账户"}


class PayerEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    change: Literal["set", "add", "remove"] = Field(
        description="set=指定/替换全部付款人；add=在原有付款人基础上添加；remove=从原有付款人中移除")
    scope: Literal["named", "all_saved_contacts"] = Field(
        description="named=用户点名的人；all_saved_contacts=本人已保存联系人全体（这是范围，不是姓名）")
    names: list[str] = Field(default_factory=list, max_length=20,
                             description="named 时填写每位付款人的姓名或备注名；all_saved_contacts 时为空")

    @model_validator(mode="after")
    def valid_scope(self):
        names = [name.strip() for name in self.names]
        if any(not name or len(name) > 100 for name in names):
            raise ValueError("付款人姓名不能为空且不能超过100字")
        self.names = list(dict.fromkeys(names))
        if self.scope == "named" and not self.names:
            raise ValueError("点名付款人时须提供姓名")
        if self.scope == "all_saved_contacts" and self.names:
            raise ValueError("全部已保存联系人是范围，不能同时填写姓名")
        return self


class CollectionError(Exception):
    def __init__(self, message: str, code: str = "COLLECTION_ERROR", status_code: int = 409):
        self.message, self.code, self.status_code = message, code, status_code
        super().__init__(message)


def _normalized_card(card: dict, contacts: list[dict]) -> dict:
    """Older drafts may predate target_scope; derive it from stored structure only."""
    result = dict(card)
    if not result.get("target_scope"):
        result["target_scope"] = "named" if result.get("requested_names") else "unspecified"
    return result


def _yuan(fen: int) -> str:
    return f"{fen // 100}.{fen % 100:02d}元"


def _apply_payers(card: dict, edit: PayerEdit, contacts: list[dict]) -> None:
    all_ids = list(dict.fromkeys(person["user_id"] for person in contacts))
    names = list(edit.names)
    selected, _, _ = _match(names, contacts)
    prior_names = list(card.get("requested_names", []))
    prior_ids = list(card.get("selected_payer_user_ids", []))
    if edit.scope == "all_saved_contacts":
        if edit.change == "remove":
            card.update(target_scope="unspecified", requested_names=[], selected_payer_user_ids=[])
        elif edit.change == "add":
            card.update(target_scope="named", selected_payer_user_ids=list(dict.fromkeys([*prior_ids, *all_ids])))
        else:
            card.update(target_scope="all_saved_contacts", requested_names=[], selected_payer_user_ids=all_ids)
        return
    if edit.change == "set":
        requested, ids = names, selected
    elif edit.change == "add":
        requested = list(dict.fromkeys([*prior_names, *names]))
        ids = list(dict.fromkeys([*prior_ids, *selected]))
    else:
        removed = set(selected)
        requested = [name for name in prior_names if name not in names and not any(
            person["user_id"] in removed and name in (person["name"], person["nickname"])
            for person in contacts)]
        ids = [user_id for user_id in prior_ids if user_id not in removed]
    card.update(target_scope="named" if requested or ids else "unspecified",
                requested_names=requested, selected_payer_user_ids=ids)


def _changes(before: dict, after: dict, contacts: list[dict], accounts: list[dict]) -> list[str]:
    """Describe what was actually written, from stored structure only."""
    label = {person["user_id"]: person["label"] for person in contacts}
    lines = []
    added = [user_id for user_id in after["selected_payer_user_ids"] if user_id not in before["selected_payer_user_ids"]]
    removed = [user_id for user_id in before["selected_payer_user_ids"] if user_id not in after["selected_payer_user_ids"]]
    if added:
        lines.append("添加付款人" + "、".join(label.get(user_id, "联系人") for user_id in added))
    if removed:
        lines.append("移除付款人" + "、".join(label.get(user_id, "联系人") for user_id in removed))
    new_names = [name for name in after["requested_names"] if name not in before["requested_names"]
                 and not any(name in (p["name"], p["nickname"]) for p in contacts)]
    if new_names:
        lines.append("待补全联系人" + "、".join(new_names))
    if after.get("amount_fen") != before.get("amount_fen") and after.get("amount_fen") is not None:
        lines.append("金额改为" + _yuan(after["amount_fen"]))
    if after.get("split_equally") != before.get("split_equally"):
        lines.append("改为AA均分" if after["split_equally"] else "改为每人分别收款")
    if after.get("note") != before.get("note"):
        lines.append("备注已清空" if not after["note"] else "备注已更新")
    if after.get("receive_account_id") != before.get("receive_account_id"):
        tail = next((item["card_masked"] for item in accounts
                     if item["account_id"] == after["receive_account_id"]), "")
        lines.append(f"收款账户改为尾号{tail}" if tail else "收款账户已更换")
    return lines


def per_payer_fen(amount_fen: int | None, split_equally: bool, payer_count: int) -> int | None:
    """每位付款人应付的金额（分）。AA 时总额由本人和全部付款人一起均分，本人也算一份；
    否则每人各付 amount_fen。总额无法精确均分到分、或还没有付款人时返回 None。"""
    if not amount_fen:
        return None
    if not split_equally:
        return amount_fen
    shares = payer_count + 1
    if not payer_count or amount_fen % shares:
        return None
    return amount_fen // shares


def _mode_line(card: dict) -> str:
    """The amount and split mode actually written, so replies describe the card, not the request."""
    amount = card.get("amount_fen")
    if card.get("split_equally"):
        if not amount:
            return "当前方式：AA 均分（含本人），总额待填写。"
        payers = len(card.get("selected_payer_user_ids", []))
        each = per_payer_fen(amount, True, payers)
        if each is not None:
            return f"当前方式：AA 均分总额{_yuan(amount)}，含本人共{payers + 1}人，每位付款人应付{_yuan(each)}。"
        return (f"当前方式：AA 均分总额{_yuan(amount)}（含本人），"
                + ("付款人待选择。" if not payers else f"含本人共{payers + 1}人时无法精确均分到分。"))
    return f"当前方式：每人各付{_yuan(amount)}。" if amount else "当前方式：按每人金额，金额待填写。"

def _match(names: list[str], contacts: list[dict]) -> tuple[list[str], list[str], list[str]]:
    selected, missing, ambiguous = [], [], []
    for name in names:
        matches = {item["user_id"] for item in contacts
                   if name in (item["name"], item["nickname"])}
        if len(matches) == 1:
            selected.extend(matches)
        elif matches:
            ambiguous.append(name)
        else:
            missing.append(name)
    return list(dict.fromkeys(selected)), missing, ambiguous


async def _card_view(db, user_id: str, card: dict) -> dict:
    from .task_cards.collection import card_view
    contacts = await _contacts(db, user_id)
    accounts = await _accounts(db, user_id)
    card = _normalized_card(card, contacts)
    matched, missing, ambiguous = _match(card["requested_names"], contacts)
    return {**card, "contacts": contacts, "accounts": accounts,
            "selected_payer_user_ids": card.get("selected_payer_user_ids", matched),
            "unknown_names": missing, "ambiguous_names": ambiguous,
            "card": card_view(card, contacts, accounts)}


async def collection_cards(db, user_id: str, session_id: str) -> list[dict]:
    row = await db.get(NovaSessionORM, session_id)
    if not row or row.user_id != user_id:
        return []
    return [await _card_view(db, user_id, card) for card in row.state.get("collection_cards", [])]


async def refresh_collection(db, *, user_id: str, session_id: str, collection_id: str) -> dict:
    """本人补全联系人后，按卡上点名的姓名重新匹配并勾选。"""
    row = await db.get(NovaSessionORM, session_id, with_for_update=True, populate_existing=True)
    if not row or row.user_id != user_id:
        raise CollectionError("收款草稿不存在", "COLLECTION_NOT_FOUND", 404)
    session_version = row.version
    state = json.loads(json.dumps(row.state))
    card = next((item for item in state.get("collection_cards", [])
                 if item["collection_id"] == collection_id), None)
    if not card or card["status"] != "DRAFT":
        raise CollectionError("收款草稿已结束", "COLLECTION_NOT_EDITABLE", 409)
    contacts = await _contacts(db, user_id)
    card = _normalized_card(card, contacts)
    state["collection_cards"] = [card if item["collection_id"] == card["collection_id"] else item
                                 for item in state["collection_cards"]]
    matched, _, _ = _match(card["requested_names"], contacts)
    card["selected_payer_user_ids"] = list(dict.fromkeys([
        *[item for item in card["selected_payer_user_ids"]
          if item in {contact["user_id"] for contact in contacts}], *matched,
    ]))
    card["card_version"] = card.get("card_version", 0) + 1
    changed = await db.execute(update(NovaSessionORM).where(
        NovaSessionORM.session_id == session_id, NovaSessionORM.version == session_version
    ).values(version=session_version + 1))
    if changed.rowcount != 1:
        raise CollectionError("会话已更新，请刷新后重试", "STALE_SESSION_VERSION")
    row.state, row.version = state, session_version + 1
    await db.commit()
    return {"session_id": session_id, "session_version": row.version,
            "collection_cards": await collection_cards(db, user_id, session_id)}


async def submit_collection(db, *, user_id: str, session_id: str, collection_id: str,
                            card_version: int | None = None) -> dict:
    """本人发出收款申请：只按卡上保存的付款人、金额、方式、备注和收款账户发送。"""
    # Hold the draft row through batch creation so a concurrent chat cancellation
    # cannot report "cancelled" while the request is being sent.
    row = await db.get(NovaSessionORM, session_id, with_for_update=True, populate_existing=True)
    if not row or row.user_id != user_id:
        raise CollectionError("收款草稿不存在", "COLLECTION_NOT_FOUND", 404)
    state = json.loads(json.dumps(row.state))
    card = next((item for item in state.get("collection_cards", [])
                 if item["collection_id"] == collection_id), None)
    if not card:
        raise CollectionError("收款草稿不存在", "COLLECTION_NOT_FOUND", 404)
    if card["status"] == "SENT":
        return {"session_id": session_id, "session_version": row.version,
                "collection_cards": await collection_cards(db, user_id, session_id)}
    if card["status"] != "DRAFT":
        raise CollectionError("这张收款草稿已撤销，不能发出申请", "COLLECTION_NOT_EDITABLE", 409)
    if card_version is not None and card_version != card.get("card_version", 0):
        raise CollectionError("收款卡已被更新，请核对最新内容后再发出", "STALE_CARD_VERSION")
    contacts = await _contacts(db, user_id)
    card = _normalized_card(card, contacts)
    state["collection_cards"] = [card if item["collection_id"] == card["collection_id"] else item
                                 for item in state["collection_cards"]]
    payer_user_ids = list(card.get("selected_payer_user_ids", []))
    receive_account_id = card.get("receive_account_id") or ""
    amount_fen = card.get("amount_fen")
    split_equally = bool(card.get("split_equally"))
    note = card.get("note") or ""
    _, unknown, ambiguous = _match(card["requested_names"], contacts)
    unresolved = [name for name in ambiguous if len({item["user_id"] for item in contacts
                  if name in (item["name"], item["nickname"])
                  and item["user_id"] in payer_user_ids}) != 1]
    if unknown or unresolved:
        raise CollectionError("请先补全或选择所有点名的联系人", "COLLECTION_CONTACTS_INCOMPLETE", 422)
    allowed = {item["user_id"] for item in contacts}
    if not payer_user_ids or len(payer_user_ids) != len(set(payer_user_ids)) or not set(payer_user_ids) <= allowed:
        raise CollectionError("请从已保存联系人中选择付款人", "COLLECTION_PAYERS_INVALID", 422)
    if receive_account_id not in {item["account_id"] for item in await _accounts(db, user_id)}:
        raise CollectionError("请选择本人可用的收款账户", "COLLECTION_ACCOUNT_INVALID", 422)
    if not amount_fen or amount_fen <= 0:
        raise CollectionError("请填写收款金额", "COLLECTION_AMOUNT_REQUIRED", 422)
    each_fen = per_payer_fen(amount_fen, split_equally, len(payer_user_ids))
    if each_fen is None:
        raise CollectionError("总金额含本人均分后无法精确到分，请调整金额", "COLLECTION_AMOUNT_INVALID", 422)
    if len(note) > 256:
        raise CollectionError("备注最多256字", "COLLECTION_NOTE_INVALID", 422)
    key = hashlib.sha256(f"collection:{user_id}:{collection_id}".encode()).hexdigest()
    requests = await create_payment_request_batch(
        requester_user_id=user_id, payer_user_ids=payer_user_ids,
        # AA 已在这里按“本人也算一份”算出每人应付，银行侧按每人各付发出。
        receive_account_id=receive_account_id, amount=each_fen / 100,
        split_equally=False, note=note or None, idempotency_key=key,
    )
    session_version = row.version
    changed = await db.execute(update(NovaSessionORM).where(
        NovaSessionORM.session_id == session_id, NovaSessionORM.version == session_version
    ).values(version=session_version + 1))
    if changed.rowcount != 1:
        raise CollectionError("申请已提交，请刷新卡片核对状态", "COLLECTION_SUBMIT_UNCERTAIN")
    card.update(status="SENT", payment_request_ids=[item["payment_request_id"] for item in requests],
                card_version=card.get("card_version", 0) + 1)
    row.state, row.version = state, session_version + 1
    await db.commit()
    return {"session_id": session_id, "session_version": row.version,
            "collection_cards": await collection_cards(db, user_id, session_id)}
