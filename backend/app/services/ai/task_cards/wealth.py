"""理财任务卡：推荐与申购、整体规划、持仓赎回、风险评估、收益卡、产品查看。

数据源是理财卡片存储（WealthConversationORM，每张卡一行：command + view_context）。本人在理财卡上的选择、
填写与推进（/nova/wealth-sessions 接口）和模型 manage_task_card 写入的是同一行；模型侧仍交给 wealth_agent.manage()
统一写卡，它负责风险评估拦截、回退保护、金额与引用核验。卡片视图把本人在卡上看到的候选、已选产品与金额一并给模型。
"""
from __future__ import annotations

from types import ModuleType
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .base import CardContext, TaskCardError
from .. import wealth_card_tools as tools

KIND_TYPES = {"recommend": "wealth_purchase", "purchase": "wealth_purchase", "clarify": "wealth_purchase",
              "planning": "wealth_planning", "positions": "wealth_redemption", "redeem": "wealth_redemption",
              "assessment": "wealth_risk", "returns": "wealth_returns", "detail": "wealth_view", "compare": "wealth_view"}


STRICT = ConfigDict(extra="forbid", strict=True)


def _backtrack_alone(changes: BaseModel) -> None:
    if getattr(changes, "back_to_step", None) and set(changes.model_dump(exclude_defaults=True)) != {"back_to_step"}:
        raise ValueError("back_to_step 仅用于 update，且不能同时修改其他字段")


class PurchaseChanges(BaseModel):
    model_config = STRICT
    category: tools.CATEGORY | None = tools.PurchaseTaskArguments.model_fields["category"]
    name_query: str | None = tools.PurchaseTaskArguments.model_fields["name_query"]
    items: list[tools.PurchaseItem] = tools.PurchaseTaskArguments.model_fields["items"]
    selection: Literal["add", "replace", "remove"] = tools.PurchaseTaskArguments.model_fields["selection"]
    advance: Literal["none", "next_step", "preview", "next_batch"] = tools.PurchaseTaskArguments.model_fields["advance"]
    back_to_step: tools.PURCHASE_STEPS | None = tools.PurchaseTaskArguments.model_fields["back_to_step"]

    @model_validator(mode="after")
    def consistent(self):
        _backtrack_alone(self)
        if self.name_query and (self.category or self.items):
            raise ValueError("name_query 是名称检索，不能同时指定类别或已选产品")
        return self

    def empty(self) -> bool:
        return not self.model_dump(exclude_defaults=True)


class PlanningChanges(BaseModel):
    model_config = STRICT
    budget_field: Literal["reserve", "invest", "total"] | None = tools.PlanningTaskArguments.model_fields["budget_field"]
    budget_fen: int | None = tools.PlanningTaskArguments.model_fields["budget_fen"]
    products: list[tools.ProductRef] = tools.PlanningTaskArguments.model_fields["products"]
    selection: Literal["add", "replace", "remove"] = Field(default="add", description="products 与卡上已选产品的关系")
    advance: Literal["none", "next_step", "preview", "next_batch"] = Field(default="none", description=(
        "本人明确要求推进时填写：next_step 下一步，preview 生成核对预览，next_batch 换一批候选"))
    back_to_step: tools.PLANNING_STEPS | None = Field(default=None, description="本人明确要求回到已完成的步骤时填写")

    @model_validator(mode="after")
    def consistent(self):
        _backtrack_alone(self)
        if self.budget_field and self.budget_fen is None:
            raise ValueError("budget_field 需要同时给出 budget_fen")
        return self

    def empty(self) -> bool:
        return not self.model_dump(exclude_defaults=True)


class RedemptionChanges(BaseModel):
    model_config = STRICT
    product: tools.ProductRef | None = tools.RedemptionTaskArguments.model_fields["product"]
    quantity: tools.RedemptionQuantity | None = tools.RedemptionTaskArguments.model_fields["quantity"]
    mode: Literal["standard", "quick"] = tools.RedemptionTaskArguments.model_fields["mode"]
    advance: Literal["none", "next_step", "preview"] = Field(default="none", description=(
        "本人明确要求推进时填写：next_step 下一步，preview 生成核对预览"))
    back_to_step: tools.REDEMPTION_STEPS | None = Field(default=None, description="本人明确要求回到已完成的步骤时填写")

    @model_validator(mode="after")
    def consistent(self):
        _backtrack_alone(self)
        return self

    def empty(self) -> bool:
        return not self.model_dump(exclude_defaults=True)


class RiskChanges(BaseModel):
    model_config = STRICT
    step: Literal["open", "reassess", "answer", "submit", "confirm"] = Field(default="open", description=(
        "open 查询当前等级并显示是否重新评估；reassess 打开问卷；answer 填入本轮明确回答的题目；"
        "submit 九题完整且本人明确声明成年完全民事行为能力后提交；confirm 本人明确确认最新结果"))
    answers: dict[str, int] = Field(default_factory=dict, max_length=9, description=(
        "本人本轮明确回答的题目 ID 到选项编号（0至3）；未回答的题目不要猜"))
    adult_declared: bool = Field(default=False, description="仅 submit：本人本轮明确声明成年且具有完全民事行为能力")
    confirm_requested: bool = Field(default=False, description="仅 confirm：本人本轮明确要求确认最新结果")

    def empty(self) -> bool:
        return not self.model_dump(exclude_defaults=True)


class ReturnsChanges(BaseModel):
    model_config = STRICT
    period: Literal["day", "month", "year", "cumulative"] = tools.ReturnsCardArguments.model_fields["period"]

    def empty(self) -> bool:
        return False


class ViewChanges(BaseModel):
    model_config = STRICT
    view: Literal["detail", "compare"] = Field(default="detail", description="detail 查看1只产品资料；compare 比较2至4只产品")
    from_card_id: str | None = Field(default=None, min_length=1, max_length=64, description=(
        "从某张选品或持仓卡上查看时填写那张卡的 card_id，查看卡挂在原卡下，不影响原卡的选择"))
    products: list[tools.ProductRef] = Field(default_factory=list, max_length=4, description=(
        "要查看的产品；省略时使用 from_card_id 所指卡片上已选的产品"))

    @model_validator(mode="after")
    def consistent(self):
        if any(item.candidate_index is not None for item in self.products) and not self.from_card_id:
            raise ValueError("candidate_index 需要同时指定 from_card_id")
        if not self.products and not self.from_card_id:
            raise ValueError("请指定产品，或指定已选好产品的卡片 from_card_id")
        if self.view == "detail" and len(self.products) > 1:
            raise ValueError("detail 只查看一只产品")
        return self

    def empty(self) -> bool:
        return not self.model_dump(exclude_defaults=True)


# --------------------------------------------------------------------------- 卡片视图

def _products(items, amounts: dict | None = None) -> list[dict]:
    amounts = amounts or {}
    return [{"option_id": item.get("product_id"), "label": item.get("name"), "bucket": item.get("bucket"),
             **({"amount_yuan": amounts[item["product_id"]]} if item.get("product_id") in amounts else {})}
            for item in items or []]


def card_view(card: dict) -> dict:
    """卡上可见的内容：当前步骤、候选（显示序号即 candidate_index）、已选产品与金额、规划预算、赎回数量与状态。"""
    kind = (card.get("command") or {}).get("kind")
    command = card.get("command") or {}
    view = card.get("view_context") or {}
    selected = view["selected_products"] if "selected_products" in view else command.get("products", [])
    amounts = view.get("amounts_yuan") or {}
    if not amounts and command.get("amounts_yuan"):
        amounts = {item.get("product_id"): value for item, value in zip(selected, command["amounts_yuan"]) if value}
    status = "CANCELLED" if card.get("closed") else "PAUSED" if card.get("paused") else (
        "AWAITING_USER" if card.get("execution_plan_id") else "DRAFT")
    fields = {"kind": kind, "stage": tools._current_stage(card) if not card.get("parent_task_id") else None,
              "completed_stages": view.get("completed_stages", []), "selected_products": _products(selected, amounts),
              "execution_submitted": bool(card.get("execution_submitted"))}
    if kind == "planning":
        fields.update(cash_field=view.get("cash_field") or command.get("cash_field"),
                      cash_yuan=view.get("cash_yuan") or command.get("cash_yuan"))
    if kind in {"positions", "redeem"}:
        fields.update(redemption_input=command.get("redemption_input"), redemption_value=command.get("redemption_value"),
                      redemption_mode=command.get("redemption_mode"))
    if kind == "returns":
        fields["period"] = command.get("period")
    if kind in {"recommend", "purchase", "clarify"}:
        fields.update(category=view.get("search_category") or command.get("category"),
                      name_query=view.get("name_query") or command.get("name_query"))
    open_card = not card.get("closed")
    return {
        "card_id": card["task_id"], "card_type": KIND_TYPES.get(kind, "wealth_purchase"), "version": card.get("version", 0),
        "status": status, "fields": fields,
        "options": {"candidates": [{"candidate_index": index, **item}
                                   for index, item in enumerate(_products(view.get("visible_products")), 1)]},
        "parent_card_id": card.get("parent_task_id"),
        "pending_backtrack": card.get("pending_backtrack"),
        "missing_fields": [],
        "awaiting_user": ["等待本人在卡片上核对并确认交易"] if card.get("execution_plan_id") and open_card else [],
        "editable": open_card and not card.get("paused"), "cancellable": open_card,
        "agent_released": False,
    }


# --------------------------------------------------------------------------- 处理器

async def _cards(cc: CardContext) -> list[dict]:
    from ..wealth_cards import cards
    from ....integrations.wealth_authorization import WealthPolicyError
    try:
        return await cards(cc.db, cc.user_id, cc.session_id)
    except WealthPolicyError:
        return []


def _tool_context(cc: CardContext):
    if cc.actor != "agent" or cc.tool_context is None:
        raise TaskCardError("理财卡请直接在卡片上选择、填写和推进；本人操作与 NOVA 写入的是同一张卡", "WEALTH_CARD_USE_CARD_CONTROLS", 422)
    return cc.tool_context


async def _finish(cc: CardContext, before: set[str], result: dict, card_id: str | None) -> dict:
    if result.get("error"):
        raise TaskCardError(result.get("message") or "理财任务卡未能修改", result["error"], 409)
    cards = result.get("wealth_cards") or await _cards(cc)
    target = next((item for item in cards if item["task_id"] == card_id), None) if card_id else None
    if target is None:
        created = [item for item in cards if item["task_id"] not in before]
        target = created[-1] if created else None
    return {**result, "card_id": target["task_id"] if target else card_id,
            "card": card_view(target) if target else None, "wealth_cards": cards}


def make_handler(card_type: str, label: str, changes_model: type[BaseModel], call) -> ModuleType:
    """按理财卡种类生成与其他业务相同接口的处理器（read / apply_changes / cancel / reply）。"""

    async def apply_changes(context: CardContext, *, card_id: str | None, expected_version: int | None,
                            changes: BaseModel) -> dict:
        ctx = _tool_context(context)
        before = {item["task_id"] for item in await _cards(context)}
        if card_id is not None and expected_version is not None:
            card = next((item for item in await _cards(context) if item["task_id"] == card_id), None)
            if card is not None and card.get("version") != expected_version:
                raise TaskCardError("任务卡已被更新，请按最新内容核对后再修改", "STALE_CARD_VERSION", 409)
        try:
            result = await call(ctx, card_id, changes)
        except ValidationError as error:
            raise TaskCardError("理财参数组合不合法：" + str(error.errors()[0].get("msg", "")).removeprefix("Value error, "),
                                "INVALID_ARGUMENTS", 422) from error
        return await _finish(context, before, result, card_id)

    async def cancel(context: CardContext, *, card_id: str, expected_version: int | None) -> dict:
        ctx = _tool_context(context)
        card = next((item for item in await _cards(context) if item["task_id"] == card_id), None)
        if card is None or card.get("closed"):
            raise TaskCardError(f"指定的{label}任务卡不存在或已关闭", "TASK_CARD_NOT_FOUND", 404)
        if expected_version is not None and card.get("version") != expected_version:
            raise TaskCardError("任务卡已被更新，请按最新内容核对后再修改", "STALE_CARD_VERSION", 409)
        result = await tools._apply({"kind": "abandon", "task_id": card_id}, ctx)
        return await _finish(context, set(), result, card_id)

    async def read(cc: CardContext, *, card_id: str | None) -> dict:
        cards = [card_view(item) for item in await _cards(cc)]
        mine = [card for card in cards if card["card_type"] == card_type]
        if card_id is None:
            return {"cards": [card for card in mine if card["status"] != "CANCELLED"]}
        card = next((card for card in cards if card["card_id"] == card_id), None)
        if card is None:
            raise TaskCardError(f"指定的{label}任务卡不存在或不属于当前会话", "TASK_CARD_NOT_FOUND", 404)
        return {"card": card}

    async def ground_agent_changes(cc: CardContext, changes: BaseModel):
        return changes, []

    def reply(result: dict, rejected: list[str]) -> str:
        return result.get("reply") or result.get("message") or "请在理财任务卡上核对。"

    module = ModuleType(f"wealth_{card_type}")
    module.__dict__.update(apply_changes=apply_changes, cancel=cancel, read=read,
                           ground_agent_changes=ground_agent_changes, reply=reply, card_view=card_view)
    return module


def _action(card_id):
    return {"action": "update" if card_id else "create", "task_id": card_id}


async def _purchase(ctx, card_id, changes: PurchaseChanges):
    return await tools.purchase_task(tools.PurchaseTaskArguments(**_action(card_id), **dict(changes)), ctx)


async def _planning(ctx, card_id, changes: PlanningChanges):
    return await tools.planning_task(tools.PlanningTaskArguments(**_action(card_id), **dict(changes)), ctx)


async def _redemption(ctx, card_id, changes: RedemptionChanges):
    return await tools.redemption_task(tools.RedemptionTaskArguments(**_action(card_id), **dict(changes)), ctx)


async def _risk(ctx, card_id, changes: RiskChanges):
    from ....schemas.wealth_agent import WealthRiskArguments
    from ..wealth_risk import manage_risk
    return await manage_risk(WealthRiskArguments(action=changes.step, task_id=card_id, answers=changes.answers,
                                                 adult_declared=changes.adult_declared,
                                                 confirm_requested=changes.confirm_requested), ctx)


async def _returns(ctx, card_id, changes: ReturnsChanges):
    if card_id:
        raise TaskCardError("收益卡的周期请本人在卡上切换，或新建一张收益卡", "WEALTH_RETURNS_CREATE_ONLY", 422)
    return await tools.returns_card(tools.ReturnsCardArguments(period=changes.period), ctx)


async def _view(ctx, card_id, changes: ViewChanges):
    if card_id:
        raise TaskCardError("产品查看卡不能修改，请新建一张查看卡", "WEALTH_VIEW_CREATE_ONLY", 422)
    return await tools.product_view(tools.ProductViewArguments(
        view=changes.view, task_id=changes.from_card_id, products=changes.products), ctx)


purchase = make_handler("wealth_purchase", "理财推荐与申购", PurchaseChanges, _purchase)
planning = make_handler("wealth_planning", "理财规划", PlanningChanges, _planning)
redemption = make_handler("wealth_redemption", "持仓赎回", RedemptionChanges, _redemption)
risk = make_handler("wealth_risk", "风险评估", RiskChanges, _risk)
returns = make_handler("wealth_returns", "理财收益", ReturnsChanges, _returns)
view = make_handler("wealth_view", "产品查看", ViewChanges, _view)

__all__ = ["KIND_TYPES", "card_view", "purchase", "planning", "redemption", "risk", "returns", "view",
           "PurchaseChanges", "PlanningChanges", "RedemptionChanges", "RiskChanges", "ReturnsChanges", "ViewChanges"]
