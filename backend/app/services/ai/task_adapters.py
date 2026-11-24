"""各业务任务卡的统一适配器。

每个业务实现两件事：
- records()：读出本会话的任务卡，转成统一记录 {id, type, status, completed, description}；
- state()：把记录映射成任务图使用的卡片状态（waiting_user / done / cancelled / failed）。

新增业务时写一个 TaskAdapter 子类并加入 ADAPTERS。
"""
from ...models.card import CardOperationORM
from ...models.nova_task import NovaSessionORM
from .nova_tools import ToolContext
from .collection_manager import per_payer_fen

WAITING, DONE, CANCELLED, FAILED = "waiting_user", "done", "cancelled", "failed"


async def _session_state(context: ToolContext) -> dict | None:
    """本会话保存的任务卡状态；会话不存在时返回 None。"""
    row = await context.db.get(NovaSessionORM, context.session_id)
    if row is None:
        return None
    if row.user_id != context.user_id:
        raise ValueError("CONVERSATION_OWNER_MISMATCH")
    return row.state or {}


class TaskAdapter:
    type: str          # 记录的 type 字段
    domain: str        # 任务图中的业务域
    view_key: str | None = None   # get_session() 返回的视图里对应的键；为空表示不从视图读取

    @property
    def draft_key(self) -> str:
        """卡片未提交表单在 task_flow input_drafts 中的键前缀。"""
        return self.type

    async def records(self, context: ToolContext, entries: list[dict] | None = None) -> list[dict]:
        """entries 来自会话视图；为 None 时自行从数据库读取。"""
        raise NotImplementedError

    def state(self, record: dict) -> str:
        return DONE if record["completed"] else WAITING


class TransferAdapter(TaskAdapter):
    type, domain, view_key = "execute", "transfer", "transfer_tasks"
    draft_key = "transfer"

    async def records(self, context, entries=None):
        if entries is None:
            from .nova_session_view import get_session
            from .transfer_manager import ManagerError
            try:
                entries = (await get_session(context.db, context.user_id, context.session_id))["transfer_tasks"]
            except ManagerError as error:
                if error.code != "SESSION_NOT_FOUND":
                    raise
                entries = []
        return [{"id": task["chat_task_id"], "type": self.type, "status": task["status"],
                 "completed": _transfer_chat_completed(task), "description": _transfer_description(task)}
                for task in entries]

    def state(self, record):
        if record["status"] == "CANCELLED":
            return CANCELLED
        if record["status"] == "FAILED":
            return FAILED
        return DONE if record["completed"] else WAITING


def _transfer_chat_completed(task: dict) -> bool:
    """A confirmed reservation finishes the chat workflow before bank execution."""
    status = task["status"]
    bank_task = task.get("task") or {}
    actions = bank_task.get("allowed_actions")
    return (status in {"CANCELLED", "SUCCEEDED", "FAILED"}
            or (bank_task.get("phase") == "WAITING_EXECUTION" and bool(bank_task.get("scheduled_at")))
            or (actions is not None and not any(action in actions for action in ("modify", "cancel"))))


def _transfer_description(task: dict) -> dict:
    form = task.get("form") or {}
    card = task.get("card")
    if card:
        # 模型看到的就是卡片上展示给本人的内容：字段、可选项（含付款账户）、缺失项和银行计划信息。
        return {key: card[key] for key in ("version", "fields", "options", "missing_fields", "bank_plan",
                                           "editable", "cancellable")}
    return {
        "recipient": task.get("recipient"),
        "card_masked": form.get("card_masked"),
        "phone_masked": form.get("phone_masked"),
        "amount_fen": task.get("amount_fen"),
        "payer_account_id": form.get("payer_account_id") or None,
        "note": form.get("note") or None,
        "execution_mode": form.get("execution_mode", "instant"),
        "scheduled_at": form.get("scheduled_at"),
        "missing_fields": task.get("missing_fields") or [],
    }


class CollectionAdapter(TaskAdapter):
    type, domain, view_key = "collection", "collection", "collection_cards"

    async def records(self, context, entries=None):
        if entries is None:
            state = await _session_state(context)
            if state is None:
                return []
            entries = state.get("collection_cards", [])
        return [{"id": card["collection_id"], "type": self.type, "status": card["status"],
                 "completed": card["status"] != "DRAFT",
                 "description": {"payer_names": card.get("requested_names", []),
                                 "payer_count": len(card.get("selected_payer_user_ids", [])),
                                 "amount_fen": card.get("amount_fen"),
                                 "split_equally": card.get("split_equally", False),
                                 # AA 时含本人均分后每位付款人应付（分）
                                 "per_payer_fen": per_payer_fen(card.get("amount_fen"), bool(card.get("split_equally")),
                                                                len(card.get("selected_payer_user_ids", [])))}}
                for card in entries]

    def state(self, record):
        if record["status"] == "CANCELLED":
            return CANCELLED
        return WAITING if record["status"] == "DRAFT" else DONE


class CardAdapter(TaskAdapter):
    type, domain, view_key = "card", "cards", "card_operations"

    async def records(self, context, entries=None):
        if entries is None:
            state = await _session_state(context)
            if state is None:
                return []
            entries = state.get("card_operations", [])
        records = []
        for entry in entries:
            operation = entry.get("operation")
            if operation is None and entry.get("operation_id"):
                operation = await context.db.get(CardOperationORM, entry["operation_id"])
                if operation is None or operation.user_id != context.user_id:
                    continue
            if entry.get("switched_to"):
                # 选卡卡在本人选定银行卡后结束，等待选卡的任务图节点随之完成。
                status, action, card_id = "COMPLETED", None, None
            elif operation is None:
                status, action, card_id = "FORM", None, None
            elif isinstance(operation, dict):
                status = operation.get("status")
                action = operation.get("action")
                card_id = operation.get("card_id")
            else:
                status, action, card_id = operation.status, operation.action, operation.card_id
            records.append({"id": entry.get("entry_id") or entry["operation_id"],
                            "type": self.type, "status": status,
                            # 确认单过期或被撤销后卡片可重新填写，仍是未完成任务；只有办理完成或关闭才算结束。
                            "completed": bool(entry.get("closed")) or status == "COMPLETED",
                            "description": {"action": entry.get("action") or action,
                                            "card_id": entry.get("card_id") or card_id,
                                            "prefill": entry.get("prefill") or {},
                                            "notice": entry.get("notice")}})
        return records

    def state(self, record):
        if record["status"] == "COMPLETED":
            return DONE
        if record["status"] == "FAILED":
            return FAILED
        return CANCELLED if record["completed"] else WAITING


class SubscriptionAdapter(TaskAdapter):
    type, domain, view_key = "subscription", "subscriptions", "subscription_tasks"

    async def records(self, context, entries=None):
        from_view = entries is not None
        if entries is None:
            state = await _session_state(context)
            if state is None:
                return []
            entries = state.get("subscription_tasks", [])
        if not entries:
            return []
        if not from_view:
            from .card_subscription_tools import subscription_rows
            subscriptions = {item["subscription_id"]: item for item in await subscription_rows(context)}
        records = []
        for entry in entries:
            subscription = entry.get("subscription") if from_view else subscriptions.get(entry.get("subscription_id"))
            status = subscription["status"] if subscription else "FORM"
            records.append({"id": entry["entry_id"], "type": self.type, "status": status,
                            "completed": bool(entry.get("closed")) or status == "CANCELLED",
                            "description": {"subscription_id": entry.get("subscription_id"),
                                            "merchant_name": subscription["merchant_name"] if subscription else
                                                             entry.get("merchant_name_hint")}})
        return records

    def state(self, record):
        if record["status"] == "CANCELLED":
            return DONE
        return CANCELLED if record["completed"] else WAITING


class CalendarAdapter(TaskAdapter):
    type, domain, view_key = "calendar", "calendar", "calendar_tasks"

    async def records(self, context, entries=None):
        if entries is None:
            state = await _session_state(context)
            if state is None:
                return []
            entries = state.get("calendar_tasks", [])
        return [{"id": entry["entry_id"], "type": self.type, "status": entry.get("status", "PENDING"),
                 "completed": entry.get("closed", False) or entry.get("status") == "COMPLETED",
                 "description": {"action": entry.get("action"), "targets": entry.get("targets", []),
                                 "changes": entry.get("changes", {})}}
                for entry in entries if entry.get("kind") == "mutation"]

    def state(self, record):
        if record["status"] == "COMPLETED":
            return DONE
        return CANCELLED if record["completed"] else WAITING


class ShopAdapter(TaskAdapter):
    type, domain, view_key = "shop", "shops", "shop_tasks"

    async def records(self, context, entries=None):
        from_view = entries is not None
        if entries is None:
            state = await _session_state(context)
            if state is None:
                return []
            entries = state.get("shop_tasks", [])
        records = []
        for entry in entries:
            order = entry.get("order") if from_view else None
            if not from_view and entry.get("shop") and entry.get("order_id"):
                from .. import shop_reads
                try:
                    order = (await shop_reads.orders(context.db, context.user_id, entry["shop"],
                                                    order_id=entry["order_id"]))[0]
                except shop_reads.ShopReadError:
                    pass
            status = order["status"] if order else "FORM"
            records.append({"id": entry["entry_id"], "type": self.type, "status": status,
                            "completed": bool(entry.get("closed")) or status in {
                                "COMPLETED", "PAYMENT_CLOSED", "REFUNDED", "PARTIALLY_REFUNDED"},
                            "description": {"shop": entry.get("shop"), "prefill": entry.get("prefill") or {},
                                            "order_id": entry.get("order_id") or (order or {}).get("order_id"),
                                            "product_name": order["product_name"] if order else None}})
        return records

    def state(self, record):
        if record["status"] in {"COMPLETED", "PARTIALLY_REFUNDED"}:
            return DONE
        return CANCELLED if record["completed"] else WAITING


class PaymentRequestAdapter(TaskAdapter):
    type, domain, view_key = "payment_request", "collection", "payment_request_tasks"

    async def records(self, context, entries=None):
        if entries is None:
            state = await _session_state(context)
            if state is None:
                return []
            from .payment_request_tools import chat_payment_request_tasks
            entries = await chat_payment_request_tasks(context.db, context.user_id, state)
        return [{"id": card["entry_id"], "type": self.type, "status": card["action"],
                 "completed": not any(request["status"] == "PENDING" if card["action"] == "cancel" else
                                      request["status"] in {"PENDING", "ACCEPTED"}
                                      for request in card["requests"]),
                 "description": {"action": card["action"], "request_count": len(card["requests"]),
                                 "request_ids": [request["payment_request_id"] for request in card["requests"]]}}
                for card in entries]


class ContactAdapter(TaskAdapter):
    type, domain, view_key = "contact", "contacts", "contact_tasks"

    async def records(self, context, entries=None):
        from .task_cards.contact import _status
        if entries is None:
            state = await _session_state(context)
            if state is None:
                return []
            entries = [{**entry, "status": _status(entry)} for entry in state.get("contact_tasks", [])]
        return [{"id": entry["entry_id"], "type": self.type, "status": entry["status"],
                 "completed": entry["status"] != "DRAFT",
                 "description": {"action": entry["action"]}} for entry in entries]

    def state(self, record):
        return {"COMPLETED": DONE, "CANCELLED": CANCELLED}.get(record["status"], WAITING)


class WealthAdapter(TaskAdapter):
    type, domain = "wealth", "wealth"

    async def records(self, context, entries=None):
        from .wealth_cards import task_records
        return await task_records(context)


# 顺序即各处列出任务卡的顺序。
ADAPTERS: tuple[TaskAdapter, ...] = (
    TransferAdapter(), CollectionAdapter(), CardAdapter(), SubscriptionAdapter(),
    CalendarAdapter(), ShopAdapter(), PaymentRequestAdapter(), ContactAdapter(), WealthAdapter(),
)
BY_TYPE: dict[str, TaskAdapter] = {adapter.type: adapter for adapter in ADAPTERS}


async def collect_records(context: ToolContext, view: dict | None = None) -> list[dict]:
    """全部业务的任务卡记录。view 中有对应键的业务直接使用视图数据，其余从数据库读取。"""
    view = view or {}
    records = []
    for adapter in ADAPTERS:
        entries = view.get(adapter.view_key) if adapter.view_key else None
        records.extend(await adapter.records(context, entries))
    return records


def record_state(record: dict) -> str:
    adapter = BY_TYPE.get(record["type"])
    if adapter is None:
        return DONE if record["completed"] else WAITING
    return adapter.state(record)
