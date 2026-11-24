"""NOVA 理财工具的参数 Schema 与模型结构化意图。"""
from typing import Literal
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import model_validator


class EmptyArguments(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class WealthIntent(EmptyArguments):
    kind: Literal['assets','positions','returns','detail','compare','assessment',
                  'recommend','planning','purchase','redeem','resume','abandon','clarify'] = Field(
        description='本轮业务意图。笼统地想理财、要理财推荐或问怎么配置（未指明类别或产品）选planning；指明类别或具体产品选recommend；未提供预算或产品仍可选planning，不因此选clarify。')
    task_id: str | None = Field(default=None, max_length=64,
        description='根据本轮原话、历史和未关闭任务列表，修改或继续已有卡片时填写准确任务 ID；明确新开卡片时留空。多卡无法确定时选kind=clarify并说明问题，不猜ID。')
    product_queries: list[str] = Field(default_factory=list, max_length=4,
        description='已选候选、已有卡片的具体产品引用或详情/比较/赎回对象。新对话要买或投资某名称但尚未选择候选时用name_query搜索，不在这里把名称当作已选产品。')
    name_query: str | None = Field(default=None, min_length=1, max_length=120,
        description='目标产品名称搜索：按语义提取名称核心关键词、简称或代码，不把泛称类别并入名称，不补全、不猜产品。多个关键词用空格分隔；展示候选供本人选择。与product_queries、candidate_indices、category互斥。')
    candidate_indices: list[int] = Field(default_factory=list, max_length=4,
        description='用户所指卡片的候选序号，从1开始：第一个填[1]，第二个填[2]。不是从0开始的数组下标。')
    category: Literal['quick_redeem','bank_wealth','bond_fund','mixed_fund','equity_fund'] | None = Field(
        default=None,description='目标推荐的产品类别；用户未指定时留空并打开推荐表单，不能猜类别。')
    cash_field: Literal['reserve','invest','total'] | None = Field(default=None,
        description='规划预算含义：reserve 保留现金、invest 本次新增投资、total 总投资；不明确时留空。')
    cash_yuan: str | None = Field(default=None, max_length=24, pattern=r'^\d+(\.\d{1,2})?$',
        description='用户本轮明确给出的规划预算，人民币元。')
    amounts_yuan: list[str | None] = Field(default_factory=list, max_length=4,
        description='按 product_queries 或已选产品顺序填写本轮明确的单产品申购金额，人民币元。')
    redemption_input: Literal['units','market_value','holding_ratio'] = 'units'
    redemption_value: str | None = Field(default=None, max_length=24, pattern=r'^\d+(\.\d{1,6})?$',
        description='本轮明确给出的赎回份额、金额或比例，含义由 redemption_input 指定。')
    redemption_mode: Literal['standard','quick'] = 'standard'
    period: Literal['day','month','year','cumulative'] = Field(default='day',
        description='整体理财收益周期：day 昨日、month 近一月、year 近一年、cumulative 累计；未指定时为 day。')
    anchor_date: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')
    question: str = Field(default='', max_length=400)
    advance: Literal['none','continue','prepare','confirm','next_batch'] = Field(default='none',
        description='用户明确要求推进现有表单步骤或换批时填写；纯询问、否定或新建卡片时用 none。确认交易仅提示本人在卡片操作。')
    stage: str | None = Field(default=None,max_length=64,pattern=r'^[a-z_]+$',
        description='推进已有卡片时根据本轮表述及该卡片已保存状态选择当前步骤，如 match、candidates、cash_management、selected、budget、allocation、details、redemption_input；无法确定时留空。')
    selection_operation: Literal['keep','add','replace','remove'] = 'keep'
    edit_kind: Literal['correction','backtrack'] = 'correction'
    target_stage: Literal['match','cash_management','stable','growth','candidates','selected','budget','amounts','purchase_review','allocation','details','holdings','redemption_input','trade'] | None = None

    @model_validator(mode='after')
    def search_is_not_selection(self):
        if self.name_query and (self.kind not in {'recommend','purchase'} or self.product_queries or self.candidate_indices or self.category):
            raise ValueError('名称搜索只能用于目标推荐/申购候选，不能同时声明产品已选或类别筛选')
        return self


class IntentBatch(EmptyArguments):
    intents: list[WealthIntent] = Field(min_length=1, max_length=4)


class WealthPlanningArguments(WealthIntent):
    kind: Literal['planning','recommend','purchase','detail','compare'] = 'planning'


class WealthPlanningDiscussionArguments(EmptyArguments):
    mode: Literal['explain', 'offer'] = Field(
        description='explain 回答规划知识问题；offer 仅在现有理财功能均无法承接明确的投资办理需求时介绍规划并邀请进入。')


class WealthPositionsArguments(WealthIntent):
    kind: Literal['positions','redeem'] = Field(
        description='查询或筛选持仓用 positions；用户明确要赎回或调整持仓时用 redeem。')


class WealthReturnsArguments(WealthIntent):
    kind: Literal['returns'] = 'returns'


class WealthRiskArguments(EmptyArguments):
    action: Literal['open','reassess','answer','submit','confirm'] = 'open'
    task_id: str | None = Field(default=None,max_length=64)
    answers: dict[str,int] = Field(default_factory=dict,max_length=9,
        description='本人本轮明确回答的问卷题目 ID 到选项编号（0至3）的映射；未回答的题目不要猜。')
    adult_declared: bool = Field(default=False,
        description='仅提交时，本人本轮明确声明成年且具有完全民事行为能力才为 true。')
    confirm_requested: bool = Field(default=False,
        description='仅本人本轮明确要求确认最新风险评估结果才为 true。')


class AssessmentGateIntent(EmptyArguments):
    kind: Literal['assets','positions','returns','detail','compare','assessment',
                  'recommend','planning','purchase','redeem'] = Field(
        description='用户希望在完成本人风险评估后办理的理财类型；笼统的理财规划需求归为planning。')
