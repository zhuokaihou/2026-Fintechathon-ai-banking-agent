"""统一任务卡层：所有业务任务卡的读取、修改、勾选与取消。

一张任务卡只有一个数据源。本人在卡片上的操作（HTTP 接口，actor="user"）和 NOVA 模型的
manage_task_card 工具（actor="agent"）调用的是同一个业务处理器，因此两边的修改效果一致；
前端只按处理器返回的统一卡片视图（card_view）渲染。

接入新业务：在 CARD_TYPES 中注册处理器模块（提供 Changes 模型与 read / apply_changes / cancel / reply），
并在 ManageTaskCardArguments 中增加一个与 card_type 同名的修改字段。
"""
import json
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from types import ModuleType
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model, model_validator

from . import bill as bill_card
from . import calendar as calendar_card
from . import card_operation as card_operation_card
from . import card_select as card_select_card
from . import card_virtual as card_virtual_card
from . import collection as collection_card
from . import contact as contact_card
from . import payment_request as payment_request_card
from . import scheduled as scheduled_card
from . import shop as shop_card
from . import subscription as subscription_card
from . import transfer as transfer_card
from . import wealth as wealth_card
from .base import CardContext, TaskCardError


@dataclass(frozen=True)
class CardType:
    name: str
    label: str
    handler: ModuleType
    changes: type[BaseModel]
    guide: str  # 写入工具说明：该类卡片的用途与字段要点
    # 本人在卡上的操作会改变银行或业务系统状态（转账、下单、改卡等）时为 True：任务图中依赖准备这类卡的节点，
    # 要等卡片办完才运行。只读展示卡（本人在卡上只切换显示内容）为 False，卡片生成即算完成，不阻塞后续节点。
    blocking: bool = True


CARD_TYPES: dict[str, CardType] = {
    "transfer": CardType("transfer", "转账", transfer_card, transfer_card.TransferChanges, (
        "资金方向：本人 → 别人。本人主动从自己账户把钱付给他人，立即或定时人民币转账。"
        "要别人付钱给本人用 collection；支付别人已发来的收款申请用 payment_request，都不用本卡。"
        "新建时收款人、号码、金额、付款账户、备注都可留空；定时转账填 execution_mode=scheduled 和带时区的 scheduled_at，"
        "没给具体时间就只填 execution_mode。amount_fen 是整数分，按余额比例时用 options.payer_accounts 的 available_fen 计算。"
        "换付款账户时从 options.payer_accounts 中按用户所指（尾号、类型、另一张）选一个，把 option_id 填入 payer_account_id。"
        "收款人的手机号、银行卡号只由本人在卡片上填写，NOVA 不接收也不填写号码：缺号码时留在卡上由本人补填，不在对话中索要或复述号码。"
        "options.candidates 有候选时向用户列出并询问；用户明确选择后用 select 填 option_id，单独提交。")),
    "collection": CardType("collection", "收款", collection_card, collection_card.CollectionChanges, (
        "资金方向：别人 → 本人。新建收款申请，请别人把钱付给本人，钱进入本人收款账户，本人不出钱；"
        "本人主动给别人钱用 transfer。一张卡可有多个付款人但只有一个金额，付款人各自金额不同时分成多张卡。"
        "付款人用 payers 按姓名指定（change=set/add/remove；scope=all_saved_contacts 表示全部已保存联系人，范围词不能填成人名），"
        "或用 select/deselect 勾选、取消勾选卡片 options.payers 中的联系人；未保存的姓名会列为待补全联系人。"
        "amount_fen 是整数分，split_equally=true 表示总额由本人和付款人一起 AA 均分（本人也算一份）、false 表示每人各付；"
        "用户要求平摊总额时必须显式填 true，没提方式时不填。卡片 fields.per_payer_fen 是每位付款人实际应付，描述金额以它为准。"
        "收款账户从 options.receive_accounts 选。去掉或改变某项设置用 update，不再需要整张收款单才用 cancel。"
        "发出收款申请须本人在卡片上点击。")),
    "contact": CardType("contact", "联系人", contact_card, contact_card.ContactChanges, (
        "新增联系人、修改备注或删除本人已保存的联系人；只整理收款人资料，不转钱也不收钱（给某人转账用 transfer）。"
        "新建时 action 必填：add 把姓名和可选备注填入 set；手机号、银行卡号只由本人在卡片上填写，NOVA 不接收也不填写号码，"
        "姓名须与号码对应的银行户名一致，保存时由银行核验；rename/delete 用 target_name（姓名或备注名）或 contact_id 指定联系人，"
        "匹配项列在 options.contacts 上，唯一时自动勾选，多位时向本人列出并按本人所指用 select 勾选（rename 只能选一位，"
        "delete 可多选）；rename 的新备注填 nickname，要清除备注用 clear=[\"nickname\"]。"
        "备注与其他联系人重复时卡片 notice 会提示。保存、改备注和删除都只在本人点击卡上的“保存”或“确认删除”后生效，"
        "confirm 只由本人在卡上提交，NOVA 不能代为确认；关闭卡片用 cancel，联系人不变。")),
    "calendar": CardType("calendar", "日程", calendar_card, calendar_card.CalendarChanges, (
        "添加、修改或删除本人日程。新建时 action 必填：add 时把已知的事件名称、日期、时间、地点、备注填入 set，缺项留空由本人补；"
        "modify/delete 时用 targets 写筛选条件（名称、日期或范围、时间或范围、事件 ID），所有匹配项列在卡片 options.targets 上一起处理，"
        "modify 还要在 set 中填要改成的新值。已有卡片只能 update 日程字段，不能改 action 或 targets。"
        "日期按当前时间换算为 YYYY-MM-DD，时间为 HH:MM。真正写入日历须本人在卡片上确认。")),
    "shop": CardType("shop", "店铺订单", shop_card, shop_card.ShopChanges, (
        "在模拟鲜花店（flower）或蛋糕店（cake）下单。商品从卡片 options.products 中选，把 option_id 填入 product_id；"
        "未说出的店铺、商品或数量不填、不猜。只有本人明确要求下单或提交（如“下单吧”“就这样买”）时才 submit=true 提交订单，本人只说要买什么时只写入卡片——"
        "这只让店铺向银行发起付款申请，不扣款。用户指定付款卡时把 options.payment_accounts 的 option_id 填入 payment_account_id"
        "（下单后也可改）。付款须本人在卡片上确认并验证，NOVA 不能代为付款。")),
    "scheduled": CardType("scheduled", "定时任务", scheduled_card, scheduled_card.ScheduledChanges, (
        "让 NOVA 到某个时间再办理一件事的自定义定时任务（到时自动转账用 transfer 的定时模式，只在日历记安排用 calendar）。"
        "按语义填写任务内容、执行日期和时间（按当前时间换算），用户要求锁定资金时填 lock_amount_fen（整数分）和 "
        "options.lock_accounts 中的账户 option_id。只有本人明确要求创建或提交时才 submit=true（本人只说要办什么时只写入卡片），锁定金额会立刻从活期锁定，"
        "余额不足时不创建、原因写在卡片 notice 上。要处理已有任务时 create 并填 task_id 在聊天中打开它的卡片；"
        "开始执行、完成、取消须本人在卡片上点击。")),
    "subscription": CardType("subscription", "取消订阅", subscription_card, subscription_card.SubscriptionChanges, (
        "本人要取消某项订阅时打开的卡片，打开和修改都不会取消订阅。按名称时把与订阅列表一致的 merchant_name 填入 set，"
        "或把 options.subscriptions / 订阅列表中的 subscription_id 填入；同名多项时卡片只列出这些供本人选择，"
        "用户之后说明是哪一项再 update 填 subscription_id。用户没说是哪一项时不填，卡片列出全部生效订阅。"
        "关闭任务卡用 cancel，不会取消订阅；取消订阅只能由本人在卡片上查看银行返回的详情后确认。")),
    "payment_request": CardType("payment_request", "现有收款申请", payment_request_card, payment_request_card.PaymentRequestChanges, (
        "只处理已经存在的收款申请（新建向别人收款用 collection；对方没有发来申请、本人主动给钱用 transfer）。新建时 action 必填：cancel 取消本人发出的待处理申请，"
        "respond 支付或拒绝别人向本人发起的申请；filters 按对方姓名、整数分金额、带时区的创建时间范围或已查到的申请 ID 筛选，"
        "都不填时列出该方向全部可处理申请（相对日期先查当前时间）。卡上 options.requests 列出申请及勾选状态，"
        "用 select/deselect 勾选或取消勾选；respond 卡的付款账户从 options.payer_accounts 选，填入 set.payer_account_id。"
        "取消、支付、拒绝都须本人在卡片上点击；关闭卡片用 cancel，不会改变申请。")),
    "card_virtual": CardType("card_virtual", "申请虚拟卡", card_virtual_card, card_virtual_card.VirtualCardChanges, (
        "申请虚拟卡专用：从 options.accounts 选关联的本人借记账户填 account_id（不说时默认第一个）。只有本人明确要求生成确认信息或提交时才 submit=true（只说“要申请虚拟卡”时只打开并填好卡片），"
        "让银行生成确认信息（不执行）；确认只能本人在卡片上完成。")),
    "card_select": CardType("card_select", "选择银行卡", card_select_card, card_select_card.CardSelectChanges, (
        "本对话已有未完成的综合卡、用户又没指明别的卡时（如“我要锁卡”），这项操作默认属于那张综合卡：直接 update 那张 card_operation，"
        "不要新开选卡卡；用户明确说是另一张卡时才用本卡并填 other_card=true。"
        "要办理银行卡操作（申请虚拟卡除外：锁卡、解锁、挂失、补卡、注销虚拟卡、调整限额/额度/渠道）但用户没说清是哪张卡时 create："
        "不要猜卡，把用户原本要办的事填进 set（tab、status_action、限额、额度、渠道），卡上会显示“要办理”并只列出能办这件事的卡，"
        "由本人在下拉框选卡。用户之后说明是哪张卡时 update 填 card_id。选定后选卡卡结束，服务端为这张卡打开综合卡（card_operation）"
        "并带上原本要办的事，之后继续操作综合卡（返回结果中的 card_id）。可选的卡只有一张时直接打开综合卡。"
        "本人选卡前选卡卡未完成，任务规划中选卡后的修改和生成确认信息应放在依赖本节点的后续步骤。")),
    "card_operation": CardType("card_operation", "银行卡综合操作", card_operation_card, card_operation_card.CardOperationChanges, (
        "已确定是哪张银行卡时使用的综合卡：create 时 card_id 必填（取 list_cards 的 card_id，勿填卡号或尾号；不确定时用 card_select）；"
        "综合卡建好后不能换卡，同一张卡已有未结束的综合卡时沿用它。一张综合卡可同时记录多项修改：新的单笔/单日限额、信用额度"
        "（信用卡）、四个渠道开关，以及最多一项状态操作 status_action（锁卡、解锁、注销虚拟卡、挂失、补卡）。只填用户要改的项，"
        "未填的沿用卡片当前设置（current_card），金额单位元；与当前设置不同的项就是 pending_changes。锁卡/解锁可与设置类修改一起办理"
        "（先解锁、再改设置、最后锁卡），注销、挂失、补卡只能单独办理；不能办理的原因写在 blocking。tab 只切换卡上显示的栏目（横条）。"
        "本人说出要改什么时只写入卡片、不提交（submit=false），本人可能还要继续修改；只有本人明确说修改已经说完、要求生成确认信息"
        "或提交时才 submit=true：银行把全部待办修改生成一张确认信息（不执行），验证要求取其中最高的一项；"
        "银行要求调整时原因写在卡片 notice。确认和验证码只能本人在卡片上完成；关闭任务卡用 cancel，不改变银行卡设置。")),
    "bill": CardType("bill", "账单修改", bill_card, bill_card.BillChanges, (
        "用户明确要求修改账单整理或预测设置时生成15分钟有效的确认卡，尚不保存：标签完整替换、分类及商户规则、月度预算、"
        "异常核对、周期计划与预测开关、商户别名/归并/拆分/撤销、保存基准预测、刷新历史关联。不转账、不退款、不取消扣费。"
        "先查询取得真实对象、版本和异常指纹；归并/拆分先预览并原样传 digest；金额单位分；不明确则追问，不猜对象。"
        "修改内容放在 change；对未确认的卡用 update 整体替换 change（卡片版本加一、有效期重新计算），不再需要用 cancel。"
        "确认卡只能由本人点击确认保存，聊天中的“确认”不执行。")),
    "wealth_purchase": CardType("wealth_purchase", "理财推荐与申购", wealth_card.purchase, wealth_card.PurchaseChanges, (
        "目标产品推荐：用户指明了产品类别，或想买某只基金/某个名称或代码时 create，按类别 category 或名称 name_query 展示候选供本人在卡上选择；"
        "笼统地要理财推荐、没指明类别或产品时用 wealth_planning，不用本卡。items 记录本人明确指定的产品与各自金额（整数分），产品用 product_id 或卡片 "
        "options.candidates 的 candidate_index；selection 指明与已选产品的关系。本人明确要求推进时填 advance，回到已完成步骤填 "
        "back_to_step。只问产品信息时用只读理财工具。确认交易和验证只能本人在卡上完成。")),
    "wealth_planning": CardType("wealth_planning", "理财规划", wealth_card.planning, wealth_card.PlanningChanges, (
        "用户笼统地想理财、要理财推荐、想投资或问怎么配置，没有指明产品类别或具体产品时 create；规划卡依据本人风险评估与持仓，"
        "由资产配置模型分候选池推荐产品并给出配置比例。记录本人给出的规划金额 budget_fen 及含义 budget_field、选入的产品，"
        "推进到配置建议。缺少预算或产品也可 create，由本人在卡上补填。规划卡与推荐卡不能互相转换：本人改变办理方式时 cancel 原卡后 create 另一种卡。")),
    "wealth_redemption": CardType("wealth_redemption", "持仓赎回", wealth_card.redemption, wealth_card.RedemptionChanges, (
        "用户要赎回或减持时使用：指定持仓产品和数量（份额、市值或持仓比例）时直接填写，未指定时打开持仓卡由本人勾选；"
        "只是查看持仓用 get_wealth_positions。")),
    "wealth_risk": CardType("wealth_risk", "风险评估", wealth_card.risk, wealth_card.RiskChanges, (
        "打开或操作本人风险评估卡：create 时 step=open 查询当前等级或 reassess 打开问卷；update 时 step=answer 填入本轮明确回答的题目，"
        "submit 需九题完整且本人明确声明成年完全民事行为能力（adult_declared），confirm 需本人明确要求确认（confirm_requested）。"
        "不得猜答案或代用户声明。")),
    "wealth_returns": CardType("wealth_returns", "理财收益", wealth_card.returns, wealth_card.ReturnsChanges, (
        "create 打开可切换周期的整体收益卡；只需要收益数字时用 get_wealth_returns。"), blocking=False),
    "wealth_view": CardType("wealth_view", "产品查看", wealth_card.view, wealth_card.ViewChanges, (
        "create 打开产品详情（detail）或比较（compare）卡；从选品卡、持仓卡上查看时填 from_card_id，查看卡挂在原卡下，不改变原卡。"
        "只需要文字说明时用 get_wealth_product 或 compare_wealth_products。"), blocking=False),
}
CARD_TYPE_NAMES = tuple(CARD_TYPES)
NON_BLOCKING_CARD_TYPES = frozenset(name for name, item in CARD_TYPES.items() if not item.blocking)
# 每类任务卡所属的能力目录业务域：任务图节点只拿到其业务域内的卡片类型与字段定义。
CARD_TYPE_DOMAINS: dict[str, str] = {
    "transfer": "transfer", "collection": "collection", "payment_request": "collection", "contact": "contacts",
    "calendar": "calendar", "shop": "shops", "scheduled": "scheduled_tasks", "subscription": "subscriptions",
    "card_virtual": "cards", "card_select": "cards", "card_operation": "cards", "bill": "bills",
    **{name: "wealth" for name in CARD_TYPES if name.startswith("wealth_")},
}
if set(CARD_TYPE_DOMAINS) != set(CARD_TYPES):
    raise RuntimeError("CARD_TYPE_DOMAINS 须覆盖全部任务卡类型")
TOOL_NAME = "manage_task_card"


class _ArgumentsBase(BaseModel):
    """一次只操作一张任务卡。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["read", "create", "update", "cancel"] = Field(description=(
        "read 读取卡片当前内容（含本人在卡上的最新修改；省略 card_id 时列出该类未完成卡片）；"
        "create 新建一张卡；update 修改、清空字段或勾选候选；cancel 撤销整张卡"))
    card_id: str | None = Field(default=None, min_length=1, max_length=64, description=(
        "update/cancel 必填，取自可信未完成任务列表或卡片 card_id；create 时留空"))
    card_version: int | None = Field(default=None, ge=0, description=(
        "可选：读卡时看到的 version。填写后若卡片已被本人改过，服务端拒绝并提示重新读取"))

    @model_validator(mode="after")
    def consistent(self):
        payloads = {name: getattr(self, name) for name in CARD_TYPES}
        if any(value is not None for name, value in payloads.items() if name != self.card_type):
            raise ValueError("修改内容须放在与 card_type 同名的字段中")
        changes = payloads[self.card_type]
        if self.action == "create" and (self.card_id is not None or self.card_version is not None):
            raise ValueError("新建任务卡不能指定 card_id 或 card_version")
        if self.action in {"update", "cancel"} and self.card_id is None:
            raise ValueError("修改或取消时必须指定现有任务卡 card_id")
        if self.action in {"read", "cancel"} and changes is not None:
            raise ValueError("读取或取消时不能同时修改字段")
        return self

    def changes(self) -> BaseModel:
        value = getattr(self, self.card_type)
        if value is not None:
            return value
        try:
            return CARD_TYPES[self.card_type].changes()
        except ValidationError as error:
            raise TaskCardError("请在与 card_type 同名的字段中提供必要内容：" + str(error.errors()[0].get("msg", "")).removeprefix(
                "Value error, "), "INVALID_ARGUMENTS", 422) from error


# 参数按注册表生成：card_type 取值为全部已注册业务，每个业务一个同名的修改内容字段。
ManageTaskCardArguments = create_model(
    "ManageTaskCardArguments", __base__=_ArgumentsBase,
    card_type=(Literal[CARD_TYPE_NAMES], Field(description="任务卡业务类型：" + "；".join(
        f"{item.name} {item.label}" for item in CARD_TYPES.values()))),
    **{item.name: (item.changes | None, Field(default=None, description=(
        f"card_type={item.name} 时的修改内容；新建时可只填已知字段"))) for item in CARD_TYPES.values()},
)


TOOL_DESCRIPTION_HEAD = (
    "统一的任务卡工具：读取、新建、修改（写入或清空字段）、勾选候选和撤销各业务任务卡。"
    "本人在卡片上的修改与本工具写入的是同一张卡，改之前不确定卡上现状时先 action=read；"
    "读到的卡片与本人在卡上看到的一致：fields 当前值、options 中的全部可选项、missing_fields 缺失项及业务状态信息。"
    "一次调用只操作一张卡；多张卡分别调用。修改只填写要变更的字段，未填写的字段保持不变。"
    "本人能在卡上操作的控件（填写、勾选、下拉选项、栏目、换一批等）都有对应字段；用户要求在卡上做这些时用 update 写卡，"
    "不要只回复文字让本人自己去点。写卡只填写、选择、勾选，不替本人进入下一步：submit、advance 等推进或提交类字段"
    "只在本人本轮明确要求提交、生成确认信息、进入下一步时才填写，本人可能还要继续修改。"
    "确认交易、验证码、付款和最终执行只能由本人在卡片上完成，本工具不能代为确认。"
    "修改内容放在与 card_type 同名的字段中。各类卡片："
)
TOOL_DESCRIPTION = TOOL_DESCRIPTION_HEAD + "".join(f"【{item.name} {item.label}】{item.guide}" for item in CARD_TYPES.values())


class ReadTaskCardArguments(BaseModel):
    """manage_task_card 的只读形态：不办理写卡的节点（查询等）也能读到卡片的全部字段与可选项。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["read"] = Field(description="只能读取卡片当前内容；省略 card_id 时列出该类未完成卡片")
    card_type: Literal[CARD_TYPE_NAMES] = ManageTaskCardArguments.model_fields["card_type"]
    card_id: str | None = Field(default=None, min_length=1, max_length=64, description=(
        "要读取的卡片 card_id，取自可信未完成任务列表；省略时列出该类未完成卡片"))


READ_ONLY_SCHEMA = {"type": "function", "function": {
    "name": TOOL_NAME,
    "description": ("只读取任务卡：返回与本人在卡上看到的一致的内容——fields 各控件当前值、options 中各下拉框与候选的全部可选项、"
                    "missing_fields 缺失项及业务状态。回答卡上有什么、能选什么时先读卡；本节点不能新建、修改或撤销任务卡。"),
    "parameters": ReadTaskCardArguments.model_json_schema()}}


def _referenced_defs(value, defs: dict, found: set[str]) -> None:
    if isinstance(value, dict):
        ref = value.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            name = ref.rsplit("/", 1)[1]
            if name not in found:
                found.add(name)
                _referenced_defs(defs[name], defs, found)
        for item in value.values():
            _referenced_defs(item, defs, found)
    elif isinstance(value, list):
        for item in value:
            _referenced_defs(item, defs, found)


# 只由本人在卡片上填写的字段（完整手机号、银行卡号）：给模型的工具定义里不出现，模型提交了也会被丢弃。
USER_ONLY_FIELDS: dict[str, frozenset[str]] = {
    "TransferFieldValues": frozenset({"recipient_phone", "recipient_card"}),
    "ContactFieldValues": frozenset({"phone", "card_number"}),
}


def _model_parameters() -> dict:
    """ManageTaskCardArguments 的模型视图：去掉只由本人填写的号码字段。"""
    full = deepcopy(ManageTaskCardArguments.model_json_schema())
    for name, fields in USER_ONLY_FIELDS.items():
        definition = full.get("$defs", {}).get(name)
        if definition is None:
            raise RuntimeError(f"USER_ONLY_FIELDS 引用了不存在的定义 {name}")
        definition["properties"] = {key: value for key, value in definition["properties"].items() if key not in fields}
        if "required" in definition:
            definition["required"] = [key for key in definition["required"] if key not in fields]
    return full


@lru_cache(maxsize=64)
def _scoped_schema(card_types: tuple[str, ...]) -> dict:
    full = _model_parameters()
    properties = {key: value for key, value in full["properties"].items()
                  if key not in CARD_TYPES or key in card_types}
    properties["card_type"] = {**properties["card_type"], "enum": list(card_types), "description": (
        "任务卡业务类型：" + "；".join(f"{CARD_TYPES[name].name} {CARD_TYPES[name].label}" for name in card_types))}
    found: set[str] = set()
    _referenced_defs(properties, full.get("$defs", {}), found)
    parameters = {**full, "properties": properties}
    parameters.pop("$defs", None)
    if found:
        parameters["$defs"] = {name: full["$defs"][name] for name in sorted(found)}
    description = TOOL_DESCRIPTION_HEAD + "".join(
        f"【{CARD_TYPES[name].name} {CARD_TYPES[name].label}】{CARD_TYPES[name].guide}" for name in card_types)
    return {"type": "function", "function": {"name": TOOL_NAME, "description": description, "parameters": parameters}}


def scoped_schema(card_types) -> dict:
    """只含指定卡片类型的 manage_task_card 定义：card_type 选项、修改字段、字段定义和说明都只保留这些类型。

    任务图节点按其业务域取用，避免每次调用都带上全部业务的字段定义；参数格式与完整工具一致。
    """
    names = tuple(name for name in CARD_TYPES if name in set(card_types))
    if not names or len(names) == len(CARD_TYPES):
        return tool_registry()[TOOL_NAME]["schema"]
    return deepcopy(_scoped_schema(names))


def card_types_for_domains(domains) -> frozenset[str]:
    return frozenset(name for name, domain in CARD_TYPE_DOMAINS.items() if domain in set(domains))


def tool_registry() -> dict:
    return {TOOL_NAME: {
        "schema": {"type": "function", "function": {
            "name": TOOL_NAME, "description": TOOL_DESCRIPTION,
            "parameters": _model_parameters()}},
        "arguments": ManageTaskCardArguments,
        "execute": manage_task_card,
        "requires_identity": True,
    }}


def is_card_call(name: str, arguments: dict | str | None, card_type: str | None = None) -> bool:
    """按工具名与参数判断一次调用是否针对某类任务卡（用于运行时按业务区分）。"""
    if name != TOOL_NAME:
        return False
    if card_type is None:
        return True
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (ValueError, TypeError):
            return False
    return isinstance(arguments, dict) and arguments.get("card_type") == card_type


def card_operation_preview(tool: dict) -> str | None:
    """一次工具调用若为卡片操作卡生成了待确认单，返回其操作号。"""
    result = tool.get("result") or {}
    card = result.get("card") or {}
    if tool.get("name") != TOOL_NAME or result.get("error") or card.get("card_type") not in {"card_operation", "card_virtual"}:
        return None
    if "生成确认信息" not in (result.get("changed") or []):
        return None
    return (card.get("operation") or {}).get("operation_id")


def is_wealth_card_call(name: str, arguments: dict | str | None) -> bool:
    return any(is_card_call(name, arguments, card_type) for card_type in CARD_TYPES if card_type.startswith("wealth_"))


async def manage_task_card(arguments: ManageTaskCardArguments, context) -> dict:
    """模型侧入口：先核验依据，再交给与本人卡片操作相同的业务处理器。"""
    if not all((context.request_id, context.session_id)):
        return {"error": "TASK_CARD_CONTEXT_REQUIRED", "message": "缺少任务卡会话上下文"}
    if arguments.action != "read" and context.serial_focus_only and (
            arguments.action == "create" or arguments.card_id != context.active_entry_id):
        return {"error": "SERIAL_STEP_PENDING", "message": "当前只能补充队列正在办理的任务卡。"}
    from ....integrations.bank_api import get_bank_api
    card_type = CARD_TYPES[arguments.card_type]
    handler = card_type.handler
    cc = CardContext(db=context.db, bank=context.bank_api or get_bank_api(), user_id=context.user_id,
                     session_id=context.session_id, request_id=context.request_id, actor="agent",
                     original_message=context.original_message, page=context.page, tool_context=context,
                     reference_results=[*(context.current_tool_results or []), *(context.reference_results or [])])
    try:
        if arguments.action == "read":
            return await handler.read(cc, card_id=arguments.card_id)
        if arguments.action == "cancel":
            result = await handler.cancel(context=cc, card_id=arguments.card_id, expected_version=arguments.card_version)
            return {"reply": handler.reply(result, []), "mode": "model", "tool_calls": [], **result}
        changes, rejected = await handler.ground_agent_changes(cc, arguments.changes())
        if arguments.action == "update" and changes.empty():
            return {"error": "TASK_CARD_FIELDS_NOT_GROUNDED",
                    "message": "要修改的字段都未能确认（" + "、".join(rejected) + "），卡片未改动。" if rejected
                    else "没有提供要修改的字段，请补充具体内容。"}
        result = await handler.apply_changes(context=cc, card_id=arguments.card_id,
                                             expected_version=arguments.card_version, changes=changes)
        # rejected_fields：本次被丢弃、未写入卡片的字段，供节点同轮收尾核验，也让模型看到。
        return {"reply": handler.reply(result, rejected), "mode": "model", "tool_calls": [], **result,
                **({"rejected_fields": list(rejected)} if rejected else {})}
    except Exception as error:
        # 各业务的校验错误都带 code 与 message；其余异常照常上抛。
        if not (isinstance(getattr(error, "code", None), str) and isinstance(getattr(error, "message", None), str)):
            raise
        await context.db.rollback()
        return {"error": error.code, "message": error.message}


def parse_user_changes(card_type: str, raw: dict) -> BaseModel:
    """本人卡片操作的修改内容，按与模型相同的 Schema 校验；号码位置引用只供模型使用。"""
    if card_type not in CARD_TYPES:
        raise TaskCardError("不支持的任务卡类型", "TASK_CARD_TYPE_UNKNOWN", 404)
    try:
        changes = CARD_TYPES[card_type].changes.model_validate_json(json.dumps(raw, ensure_ascii=False))
    except ValidationError as error:
        first = error.errors()[0]
        raise TaskCardError("卡片内容不合法：" + str(first.get("msg", "")).removeprefix("Value error, "),
                            "FORM_INVALID", 422) from error
    return changes


async def _card_before(cc: CardContext, card_type: str, card_id: str) -> dict | None:
    """本人改卡前的卡片视图，用于记录改动；读不到时只是不记录，不影响修改本身。"""
    try:
        return (await CARD_TYPES[card_type].handler.read(cc, card_id=card_id)).get("card")
    except Exception:
        await cc.db.rollback()
        return None


async def user_change(cc: CardContext, card_type: str, card_id: str, card_version: int, raw: dict) -> dict:
    from .. import card_edits
    changes = parse_user_changes(card_type, raw)
    before = await _card_before(cc, card_type, card_id)
    result = await CARD_TYPES[card_type].handler.apply_changes(
        context=cc, card_id=card_id, expected_version=card_version, changes=changes)
    if before is not None and isinstance(result.get("card"), dict) and not result.get("replayed"):
        await card_edits.record(cc, card_type, card_id, before, result.get("card"))
    return result


async def user_cancel(cc: CardContext, card_type: str, card_id: str, card_version: int) -> dict:
    if card_type not in CARD_TYPES:
        raise TaskCardError("不支持的任务卡类型", "TASK_CARD_TYPE_UNKNOWN", 404)
    from .. import card_edits
    before = await _card_before(cc, card_type, card_id)
    result = await CARD_TYPES[card_type].handler.cancel(context=cc, card_id=card_id, expected_version=card_version)
    if before is not None and isinstance(result.get("card"), dict) and not result.get("replayed"):
        await card_edits.record(cc, card_type, card_id, before, result.get("card"), action="cancel")
    return result


async def user_read(cc: CardContext, card_type: str, card_id: str) -> dict:
    if card_type not in CARD_TYPES:
        raise TaskCardError("不支持的任务卡类型", "TASK_CARD_TYPE_UNKNOWN", 404)
    return await CARD_TYPES[card_type].handler.read(cc, card_id=card_id)


__all__ = ["CARD_TYPES", "CARD_TYPE_NAMES", "TOOL_NAME", "CardContext", "ManageTaskCardArguments", "card_operation_preview",
           "TaskCardError", "is_card_call", "is_wealth_card_call", "manage_task_card", "tool_registry",
           "user_cancel", "user_change", "user_read"]
