"""理财任务卡上下拉框、切换按钮与候选池分组的全部可选项：唯一定义处。

本人在卡上看到的选项、模型读卡时 options 中的选项、模型写卡字段的取值范围都从这里生成，
三者因此始终一致。前端聊天卡从卡片数据的 form_options 读取同一份内容；
frontend/src/components/Wealth/formOptions.json 是聊天卡以外页面使用的同内容副本，由单元测试核对。
"""
from typing import Literal

# 每个控件：卡上显示的名称与全部可选项（值 → 卡上显示的文字），顺序即卡上的顺序。
CONTROLS: dict[str, tuple[str, dict[str, str]]] = {
    "search_mode": ("匹配方式", {"category": "按类别", "name": "按产品名称或代码"}),
    "category": ("产品类别", {"quick_redeem": "可快速赎回", "bank_wealth": "银行理财", "bond_fund": "债券基金",
                             "mixed_fund": "混合基金", "equity_fund": "权益基金"}),
    "budget_field": ("规划资金填写项", {"reserve": "保留现金金额", "invest": "本次投资金额", "total": "总投资金额"}),
    "pool": ("候选池", {"cash_management": "活钱", "stable": "稳健", "growth": "进取"}),
    "input_mode": ("输入方式", {"units": "按份额", "market_value": "按持仓市值（元）", "holding_ratio": "按持仓比例（%）"}),
    "redemption_mode": ("赎回方式", {"standard": "普通赎回", "quick": "快速赎回（须符合银行合同）"}),
    "period": ("收益统计", {"day": "昨日收益", "month": "近一月收益", "year": "近一年收益", "cumulative": "累计收益"}),
    "chart_period": ("净值观察范围", {"1m": "近一月", "3m": "近三月", "1y": "近一年"}),
}

# 各类卡片上出现的控件（command.kind → 控件）。
KIND_CONTROLS: dict[str, tuple[str, ...]] = {
    "recommend": ("search_mode", "category"),
    "purchase": ("search_mode", "category"),
    "clarify": ("search_mode", "category"),
    "planning": ("budget_field", "pool"),
    "positions": ("input_mode", "redemption_mode"),
    "redeem": ("input_mode", "redemption_mode"),
    "returns": ("period",),
    "detail": ("chart_period",),
}


def choices(control: str) -> dict[str, str]:
    return CONTROLS[control][1]


def literal(control: str):
    """写卡字段的取值范围：与卡上该控件的可选项相同。"""
    return Literal[tuple(choices(control))]


def describe(control: str) -> str:
    """字段说明里的取值清单，如“category 按类别、name 按产品名称或代码”。"""
    return "、".join(f"{value} {label}" for value, label in choices(control).items())


def pool_name(bucket: str) -> str:
    return choices("pool")[bucket] + "候选池"


def form_options(kind: str | None) -> dict:
    """这类卡片上全部控件的名称与可选项，读卡视图与前端聊天卡共用。"""
    return {control: {"label": CONTROLS[control][0],
                      "choices": [{"value": value, "label": label} for value, label in choices(control).items()]}
            for control in KIND_CONTROLS.get(kind or "", ())}


def all_options() -> dict:
    """全部控件，供与前端副本核对。"""
    return {control: {"label": label, "choices": [{"value": value, "label": text} for value, text in options.items()]}
            for control, (label, options) in CONTROLS.items()}
