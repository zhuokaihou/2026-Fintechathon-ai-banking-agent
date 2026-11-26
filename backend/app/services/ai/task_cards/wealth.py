"""理财任务卡：推荐与申购、整体规划、持仓赎回、风险评估、收益卡、产品查看。

数据源是理财卡片存储（WealthConversationORM，每张卡一行：command + view_context）。本人在理财卡上的选择、
填写与推进（/nova/wealth-sessions 接口）和模型 manage_task_card 写入的是同一行；模型侧仍交给 wealth_agent.manage()
统一写卡，它负责风险评估拦截、回退保护、金额与引用核验。卡片视图把本人在卡上看到的候选、已选产品与金额一并给模型。
"""
from __future__ import annotations

from types import ModuleType
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ....domain import wealth_card_form as form
from .base import CardContext, TaskCardError
from .. import wealth_card_tools as tools

# 写卡字段的取值范围与卡上控件的可选项同源（domain.wealth_card_form）。
SEARCH_MODE = form.literal("search_mode")
BUDGET_FIELD = form.literal("budget_field")
POOL = form.literal("pool")
INPUT_MODE = form.literal("input_mode")
RETURN_PERIOD = form.literal("period")
CHART_PERIOD = form.literal("chart_period")

KIND_TYPES = {"recommend": "wealth_purchase", "purchase": "wealth_purchase", "clarify": "wealth_purchase",
              "planning": "wealth_planning", "positions": "wealth_redemption", "redeem": "wealth_redemption",
              "assessment": "wealth_risk", "returns": "wealth_returns", "detail": "wealth_view", "compare": "wealth_view"}


STRICT = ConfigDict(extra="forbid", strict=True)


def _backtrack_alone(changes: BaseModel) -> None:
    if getattr(changes, "back_to_step", None) and set(changes.model_dump(exclude_defaults=True)) != {"back_to_step"}:
        raise ValueError("back_to_step 仅用于 update，且不能同时修改其他字段")


class PurchaseChanges(BaseModel):
    model_config = STRICT
    search_mode: SEARCH_MODE | None = Field(default=None, description=(
        "卡上“匹配方式”下拉框：" + form.describe("search_mode") + "。只切换方式、还没有类别或名称时也可单独填写"))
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
    budget_field: BUDGET_FIELD | None = tools.PlanningTaskArguments.model_fields["budget_field"]
    budget_fen: int | None = Field(default=None, ge=0, le=2_000_000_000)
    products: list[tools.ProductRef] = tools.PlanningTaskArguments.model_fields["products"]
    selection: Literal["add", "replace", "remove"] = Field(default="add", description="products 与卡上已选产品的关系")
    advance: Literal["none", "next_step", "preview", "next_batch"] = Field(default="none", description=(
        "本人明确要求推进时填写：next_step 下一步（在规划资金步骤即按已选产品和规划资金生成配置方案），preview 生成核对预览，"
        "next_batch 换一批候选"))
    batch_bucket: POOL | None = Field(default=None, description=(
        "advance=next_batch 时要换一批的候选池（" + form.describe("pool") + "）；不填时换当前步骤所在的候选池"))
    back_to_step: tools.PLANNING_STEPS | None = Field(default=None, description="本人明确要求回到已完成的步骤时填写")

    @model_validator(mode="after")
    def consistent(self):
        _backtrack_alone(self)
        if self.budget_field and self.budget_fen is None:
            raise ValueError("budget_field 需要同时给出 budget_fen")
        return self

    def empty(self) -> bool:
        return not self.model_dump(exclude_defaults=True)


class HoldingChange(BaseModel):
    """赎回卡上的一行持仓：勾选它，并可同时填写这只持仓的输入方式和数值（与“填写赎回数量”页一致）；赎回一律普通赎回。"""
    model_config = STRICT
    position_key: str | None = Field(default=None, min_length=1, max_length=200, description=(
        "卡片 options.candidates 中的 position_key（首选）"))
    candidate_index: int | None = Field(default=None, ge=1, le=60, description="或卡上持仓的显示序号，从1开始")
    product_id: str | None = Field(default=None, min_length=1, max_length=120, description=(
        "或产品代码（同一产品只有一笔持仓时可用）"))
    input_mode: INPUT_MODE | None = Field(default=None, description=(
        "卡上“输入方式”：" + form.describe("input_mode") + "（比例指本只持仓的比例）；"
        "“全部赎回”“赎回100%”用 holding_ratio 且 value=100"))
    value: str | None = Field(default=None, pattern=r"^\d+(\.\d{1,6})?$", description=(
        "与 input_mode 对应的数值：份额、元或百分比数字（100 表示 100%）"))

    @model_validator(mode="after")
    def one_reference(self):
        if sum(value is not None for value in (self.position_key, self.candidate_index, self.product_id)) != 1:
            raise ValueError("position_key、candidate_index、product_id 须且只能填写一个")
        return self


class RedemptionChanges(BaseModel):
    model_config = STRICT
    holdings: list[HoldingChange] = Field(default_factory=list, max_length=20, description=(
        "要勾选或填写的持仓；一次可写多只，每只可同时给出输入方式、数值和赎回方式。只填数值不会改动其他已勾选的持仓"))
    selection: Literal["add", "replace", "remove"] = Field(default="add", description=(
        "holdings 与已勾选持仓的关系：add 加入（已勾选的只更新输入），replace 只保留这些，remove 取消勾选"))
    advance: Literal["none", "next_step", "preview"] = Field(default="none", description=(
        "本人明确要求推进时填写：在勾选持仓步骤 next_step 进入填写赎回数量；在填写步骤 next_step/preview 生成核对预览"))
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
    period: RETURN_PERIOD = Field(default="day", description=(
        "卡上“收益统计”下拉框：" + form.describe("period") + "；update 时切换已有收益卡的周期"))

    def empty(self) -> bool:
        return False


class ViewChanges(BaseModel):
    model_config = STRICT
    view: Literal["detail", "compare"] = Field(default="detail", description="detail 查看1只产品资料；compare 比较2至4只产品")
    from_card_id: str | None = Field(default=None, min_length=1, max_length=64, description=(
        "从某张选品或持仓卡上查看时填写那张卡的 card_id，查看卡挂在原卡下，不影响原卡的选择"))
    products: list[tools.ProductRef] = Field(default_factory=list, max_length=4, description=(
        "要查看的产品；省略时使用 from_card_id 所指卡片上已选的产品"))
    chart_period: CHART_PERIOD | None = Field(default=None, description=(
        "产品详情卡上的“净值观察范围”：" + form.describe("chart_period") + "；update 时只填这一项即可切换"))

    @model_validator(mode="after")
    def consistent(self):
        if self.chart_period is not None and not self.products and not self.from_card_id:
            return self  # update 只切换观察范围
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



def _shares(item: dict) -> list[dict]:
    return [{"product_id": share["product_id"], "share_class": share.get("share_class"),
             **({"one_year_sharpe": share["one_year_sharpe"]} if "one_year_sharpe" in share else {})}
            for share in item.get("shares") or []]


def _products(items, amounts: dict | None = None) -> list[dict]:
    amounts = amounts or {}
    return [{"option_id": item.get("product_id"), "label": item.get("name"), "bucket": item.get("bucket"),
             **({"share_class": next((share.get("share_class") for share in item.get("shares") or []
                                      if share["product_id"] == item.get("product_id")), None)} if item.get("shares") else {}),
             **({"amount_yuan": amounts[item["product_id"]]} if item.get("product_id") in amounts else {})}
            for item in items or []]


def _candidates(visible: list[dict], selected: list[dict]) -> list[dict]:
    """卡上的候选卡片：一只基金一项，candidate_index 按卡上显示顺序，bucket_index 是在所属候选池里的序号；
    shares 列出这只基金可切换的份额，已选时 selected_share 是已选的那一种。"""
    chosen = {item.get("position_key") or item.get("family_id") or item["product_id"]: item["product_id"] for item in selected}
    per_bucket: dict = {}
    result = []
    for index, item in enumerate(visible or [], 1):
        bucket = item.get("bucket")
        per_bucket[bucket] = per_bucket.get(bucket, 0) + 1
        key = item.get("position_key") or item.get("family_id") or item["product_id"]
        share_ids = {share["product_id"] for share in item.get("shares") or []} or {item["product_id"]}
        picked = chosen.get(key) if key in chosen else next((pid for pid in chosen.values() if pid in share_ids), None)
        result.append({"candidate_index": index, "bucket_index": per_bucket[bucket], "option_id": item["product_id"],
                       "label": item.get("name"), "bucket": bucket,
                       # 卡上显示的近一年夏普比率；候选按它从高到低排列。
                       **({"one_year_sharpe": item["one_year_sharpe"]} if "one_year_sharpe" in item else {}),
                       **({"bucket_label": form.pool_name(bucket)} if bucket in form.choices("pool") else {}),
                       "shares": _shares(item),
                       "selected": picked is not None, **({"selected_share": picked} if picked else {}),
                       # 赎回卡上的一行持仓：持仓编号、持有与可赎份额。
                       **{key: item[key] for key in ("position_key", "units", "redeemable_units") if item.get(key)}})
    return result


def card_view(card: dict) -> dict:
    """卡上可见的内容：当前步骤、各控件的当前值与全部可选项、候选（显示序号即 candidate_index）、已选产品与金额、
    规划预算、赎回数量与状态。"""
    kind = (card.get("command") or {}).get("kind")
    command = card.get("command") or {}
    view = card.get("view_context") or {}
    selected = view["selected_products"] if "selected_products" in view else command.get("products", [])
    if kind in {"planning", "recommend", "purchase"}:
        from ..wealth_form import selection_with_pools
        selected = selection_with_pools(card.get("form") or {}, selected)
    amounts = view.get("amounts_yuan") or {}
    if not amounts and command.get("amounts_yuan"):
        amounts = {item.get("product_id"): value for item, value in zip(selected, command["amounts_yuan"]) if value}
    status = "CANCELLED" if card.get("closed") else "PAUSED" if card.get("paused") else (
        "AWAITING_USER" if card.get("execution_plan_id") else "DRAFT")
    fields = {"kind": kind, "stage": tools._current_stage(card) if not card.get("parent_task_id") else None,
              "completed_stages": view.get("completed_stages", []), "selected_products": _products(selected, amounts),
              "execution_submitted": bool(card.get("execution_submitted"))}
    missing: list[str] = []
    notice = None
    if kind == "planning":
        fields.update(cash_field=view.get("cash_field") or command.get("cash_field"),
                      cash_yuan=view.get("cash_yuan") or command.get("cash_yuan"))
        from ..wealth_form import card_extras
        extras = card_extras(card)
        # 有服务端规划基准时按卡上表单计算提示；否则沿用卡片保存的提示。
        hint = (extras.get("selection_hint") if (card.get("form") or {}).get("baseline") else None) \
            or view.get("selection_hint") or {}
        if extras.get("allocation"):
            view = {**view, "allocation": extras["allocation"]}
        if hint:
            # 与卡上候选池提示一致：还没选的候选池就是缺失项，警告文字作为提示。
            fields["selection_hint"] = hint.get("description")
            missing = [f"{form.pool_name(bucket)}至少选择一只产品" for bucket in hint.get("missing", [])]
            notice = hint.get("warning") or None
        if view.get("allocation"):
            fields["allocation"] = view["allocation"]
    if kind in {"positions", "redeem"}:
        fields.update(redemption_input=command.get("redemption_input"), redemption_value=command.get("redemption_value"))
        # “填写赎回数量”页上本人看到的各只持仓输入（输入方式、数值），与卡上一致；赎回方式已不在卡上。
        fields["holding_inputs"] = [{"position_key": key, **{k: v for k, v in value.items() if k != "redemption"}}
                                    for key, value in (view.get("redemption_inputs") or {}).items()]
        fields["selected_holdings"] = [item.get("position_key") for item in selected if item.get("position_key")]
    if kind == "returns":
        # 卡上“收益统计”下拉框与显示的收益数字。
        performance = card.get("read_result") or {}
        fields.update(period=command.get("period"), returns={key: performance.get(key) for key in (
            "start_date", "end_date", "amount_fen", "rate_percent", "notice") if key in performance})
    if kind == "detail":
        fields["chart_period"] = view.get("chart_period") or "1y"
    if kind == "assessment":
        # 问卷题目、选项与本人已选的答案，以及成年声明是否已勾选；提交、确认仍须本人明确表示。
        from ....domain.wealth_risk import QUESTIONS
        answers = view.get("risk_answers") or {}
        fields.update(risk_answers=answers, adult_declared_on_card=bool(view.get("risk_adult")),
                      questions=[{"id": qid, "title": title, "options": list(options), "answer": answers.get(qid)}
                                 for qid, title, options in QUESTIONS])
    if kind in {"recommend", "purchase", "clarify"}:
        name_query = view.get("name_query") or command.get("name_query")
        fields.update(search_mode=view.get("search_mode") or ("name" if name_query else "category"),
                      category=view.get("search_category") or command.get("category"), name_query=name_query)
        if (card.get("form") or {}).get("error"):
            notice = card["form"]["error"]
    open_card = not card.get("closed")
    return {
        "card_id": card["task_id"], "card_type": KIND_TYPES.get(kind, "wealth_purchase"), "version": card.get("version", 0),
        "status": status, "fields": fields,
        # options：卡上全部下拉框/切换按钮的可选项（与本人看到的相同）以及候选卡片。
        "options": {**form.form_options(kind), "candidates": _candidates(view.get("visible_products") or [], selected)},
        "parent_card_id": card.get("parent_task_id"),
        "pending_backtrack": card.get("pending_backtrack"),
        "missing_fields": missing if open_card else [],
        "notice": notice,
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
        from .. import wealth_form
        if context.actor == 'agent' and card_type == 'wealth_risk' and changes.step in {'submit', 'confirm'}:
            raise TaskCardError('请本人在风险评估卡片核对并提交、确认结果。', 'USER_CONFIRMATION_REQUIRED', 403)
        if card_id is not None and (card_type == "wealth_redemption"
                                    or context.actor == "user" and card_type in {"wealth_purchase", "wealth_planning"}):
            # 赎回卡的勾选与逐只输入，本人与模型都直接改卡片表单。
            return await wealth_form.apply_user(context, card_type, card_id, expected_version, changes)
        if card_id is not None and card_type in {"wealth_returns", "wealth_view"}:
            return await wealth_form.apply_display(context, card_type, card_id, expected_version, changes)
        ctx = _tool_context(context)
        form_only = {key: getattr(changes, key) for key in ("search_mode", "batch_bucket") if getattr(changes, key, None)}
        if form_only:
            changes = changes.model_copy(update={key: None for key in form_only})
        before = {item["task_id"] for item in await _cards(context)}
        if card_id is not None and expected_version is not None:
            card = next((item for item in await _cards(context) if item["task_id"] == card_id), None)
            if card is not None and card.get("version") != expected_version:
                raise TaskCardError("任务卡已被更新，请按最新内容核对后再修改", "STALE_CARD_VERSION", 409)
        try:
            result = await call(ctx, card_id, changes) if card_id is None or not changes.empty() else {}
        except ValidationError as error:
            raise TaskCardError("理财参数组合不合法：" + str(error.errors()[0].get("msg", "")).removeprefix("Value error, "),
                                "INVALID_ARGUMENTS", 422) from error
        if result.get("error"):
            raise TaskCardError(result.get("message") or "理财任务卡未能修改", result["error"], 409)
        # 模型写入后，按卡上表单补做检索、换一批或生成方案，结果写回卡片（与本人修改后相同）。
        await wealth_form.after_agent_write(context, card_id, form_only, before)
        if card_id is None and card_type == "wealth_redemption" and (changes.holdings or changes.advance != "none"):
            created = next((item["task_id"] for item in reversed(await _cards(context)) if item["task_id"] not in before), None)
            if created:
                card = next(item for item in await _cards(context) if item["task_id"] == created)
                return await wealth_form.apply_user(context, card_type, created, card.get("version"), changes)
        return await _finish(context, before, {**result, "wealth_cards": None}, card_id)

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
    values = {key: value for key, value in dict(changes).items() if key != "search_mode"}
    return await tools.purchase_task(tools.PurchaseTaskArguments(**_action(card_id), **values), ctx)


async def _planning(ctx, card_id, changes: PlanningChanges):
    values = {key: value for key, value in dict(changes).items() if key != "batch_bucket"}
    return await tools.planning_task(tools.PlanningTaskArguments(**_action(card_id), **values), ctx)


async def _redemption(ctx, card_id, changes: RedemptionChanges):
    """新建赎回卡；勾选与数量随后写进卡片表单（见 make_handler）。"""
    return await tools.redemption_task(tools.RedemptionTaskArguments(action="create"), ctx)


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
