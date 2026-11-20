"""Public, read-only description of the NOVA tools available in this deployment."""

from copy import deepcopy


# A capability is exposed only while its backing tool is registered.
# 本目录是业务工具元数据的唯一来源：
# - queries 下的工具只读；operations 下的工具打开或修改待本人确认的任务卡。
#   opens_task=True 标记虽列在 queries、但同样会生成任务卡的工具。
# - skill 是模型调用该工具时需要注入的业务 Skill 名称（skill_registry.load_skill）。
# 这两个字段只供服务端推导工具白名单和 Skill，不出现在给模型的目录里。
_CAPABILITIES = (
    {
        "domain": "accounts", "name": "账户与资产",
        "queries": [
            {"tool": "get_financial_overview", "description": "储蓄账户余额、可用资金、冻结资金及总资产概览"},
        ],
        "operations": [],
    },
    {
        "domain": "bills", "name": "账单与流水",
        "queries": [
            {"tool": "get_bill_analysis", "description": "月度和年度收支、分类、趋势、上期比较及待核对提示", "skill": "bills"},
            {"tool": "list_transactions", "description": "已完成流水列表及筛选结果"},
            {"tool": "get_transaction", "description": "单笔已完成流水详情"},
            {"tool": "get_bill_catalog", "description": "本人商户、标签、分类规则及商户整理历史", "skill": "bills"},
            {"tool": "list_bill_anomalies", "description": "账单异常及核对状态", "skill": "bills"},
            {"tool": "preview_bill_merchant_change", "description": "商户归并或拆分的只读范围预览", "skill": "bills"},
        ],
        "operations": [{"tool": "manage_task_card", "description": "card_type=bill：生成、替换或撤销待本人确认的账单修改确认卡", "skill": "bills"}],
    },
    {
        "domain": "planning", "name": "预算与现金流",
        "queries": [
            {"tool": "get_budget_status", "description": "总预算、分类预算、已用金额及剩余额度", "skill": "bills"},
            {"tool": "list_recurring_records", "description": "周期收入、支出及订阅计划", "skill": "bills"},
            {"tool": "list_forecast_reviews", "description": "已保存预测与实际收支的复盘", "skill": "bills"},
            {"tool": "project_cashflow", "description": "未来储蓄现金流和指定假设下的情景估计", "skill": "bills"},
        ],
        "operations": [],
    },
    {
        "domain": "contacts", "name": "联系人",
        "queries": [
            {"tool": "list_contacts", "description": "已保存联系人及历史转账人列表"},
            {"tool": "search_contacts", "description": "按姓名、备注名或已知号码搜索联系人"},
        ],
        "operations": [],
    },
    {
        "domain": "transfer", "name": "转账",
        "queries": [
            {"tool": "list_transactions", "description": "查询已完成转出流水和历史转账记录"},
        ],
        "operations": [
            {"tool": "manage_task_card", "description": "向别人付款的转账任务卡（card_type=transfer）：读取、新建、补充、修改、勾选候选或撤销单张立即或定时人民币转账", "skill": "transfer"},
        ],
    },
    {
        "domain": "collection", "name": "收款",
        "queries": [
            {"tool": "list_payment_requests", "description": "查看本人发出和收到的现有收款申请及其状态", "skill": "collection"},
        ],
        "operations": [
            {"tool": "manage_task_card", "description": "请求别人向本人付款：新建、补填、修改或撤销收款草稿，可选择每人金额或 AA 均分总额", "skill": "collection"},
            {"tool": "manage_task_card", "description": "card_type=payment_request：筛选现有收款申请打开任务卡，勾选要批量取消的本人发出申请，或支付/拒绝别人发来的申请", "skill": "collection"},
        ],
    },
    {
        "domain": "cards", "name": "银行卡片",
        "queries": [
            {"tool": "list_cards", "description": "卡片列表、状态、额度、限额及渠道设置"},
            {"tool": "get_card", "description": "单张卡片详情"},
            {"tool": "list_card_transactions", "description": "单张卡最近用卡授权记录及被拒绝原因"},
        ],
        "operations": [
            {"tool": "manage_task_card", "description": "card_type=card_virtual：申请虚拟卡任务卡，选择关联借记账户并生成确认信息", "skill": "card"},
            {"tool": "manage_task_card", "description": "card_type=card_select：没说清是哪张卡时打开选卡卡，记录原本要办的事，由本人选卡后转入综合卡", "skill": "card"},
            {"tool": "manage_task_card", "description": "card_type=card_operation：已确定银行卡时的综合卡，可同时修改限额、额度、渠道并办理锁卡/解锁，或单独挂失、补卡、注销虚拟卡，一次生成确认信息；确认与验证由本人完成", "skill": "card"},
        ],
    },
    {
        "domain": "subscriptions", "name": "订阅",
        "queries": [
            {"tool": "list_subscriptions", "description": "订阅列表、商户、预计周期费用及状态"},
            {"tool": "get_subscription", "description": "单项订阅的金额、周期、扣费账户和计划日期"},
            {"tool": "get_subscription_insights", "description": "订阅计划金额与实际扣费的核对"},
        ],
        "operations": [
            {"tool": "manage_task_card", "description": "card_type=subscription：按订阅名称或 ID 打开取消订阅任务卡、改选订阅，或关闭未完成的取消订阅卡", "skill": "subscription"},
        ],
    },
    {
        "domain": "calendar", "name": "日历",
        "queries": [
            {"tool": "list_calendar_events", "description": "指定日期或范围内的日程", "skill": "calendar_query"},
            {"tool": "search_calendar_events", "description": "按名称或地点搜索日程", "skill": "calendar_query"},
            {"tool": "get_calendar_event", "description": "单项日程及重复事件的实际发生时间", "skill": "calendar_query"},
        ],
        "operations": [
            {"tool": "manage_task_card", "description": "筛选日程并打开添加、批量修改或批量删除的待确认任务卡", "skill": "calendar"},
        ],
    },
    {
        "domain": "scheduled_tasks", "name": "定时任务",
        "queries": [
            {"tool": "list_scheduled_tasks", "description": "本人自定义定时任务和定时转账的时间、状态及锁定资金", "skill": "scheduled"},
        ],
        "operations": [
            {"tool": "manage_task_card", "description": "新建到时由 NOVA 办理的自定义定时任务（可锁定活期资金），或显示已有任务卡以便本人开始、完成或取消", "skill": "scheduled"},
        ],
    },
    {
        "domain": "shops", "name": "模拟鲜花店与蛋糕店",
        "queries": [
            {"tool": "list_shop_products", "description": "两家模拟店铺的商品目录和价格"},
            {"tool": "get_shop_product", "description": "商品详情及报价"},
            {"tool": "list_shop_orders", "description": "模拟店铺订单列表与付款状态"},
            {"tool": "get_shop_order", "description": "单笔模拟店铺订单详情"},
        ],
        "operations": [
            {"tool": "manage_task_card", "description": "选择商品并下单，或打开待填写订单表单", "skill": "shop"},
        ],
    },
    {
        "domain": "wealth", "name": "理财",
        "queries": [
            {"tool": "search_wealth_products", "description": "回答具体产品信息问题（有哪些、代码是什么、某只怎么样），只读不建卡；用户想理财、要推荐或想买时改用推荐与申购卡", "skill": "wealth"},
            {"tool": "get_wealth_product", "description": "单只产品的费率、规则和净值表现", "skill": "wealth"},
            {"tool": "compare_wealth_products", "description": "2至4只产品的规则与表现比较", "skill": "wealth"},
            {"tool": "get_wealth_positions", "description": "本人当前理财持仓、市值和浮动盈亏", "skill": "wealth"},
            {"tool": "get_wealth_returns", "description": "本人全部理财产品的整体收益", "skill": "wealth"},
            {"tool": "get_wealth_assets", "description": "本人可投资现金、持仓市值和理财总资产", "skill": "wealth"},
            {"tool": "get_wealth_risk_assessment", "description": "本人风险评估状态与等级", "skill": "wealth"},
            {"tool": "discuss_wealth_planning", "description": "解释理财规划知识；现有投资功能无法承接时介绍规划并邀请进入"},
        ],
        "operations": [
            {"tool": "manage_task_card", "description": "card_type=wealth_purchase 理财推荐与申购卡：用户想理财、要推荐或想买时打开，按类别或名称展示候选供本人选择，记录本人指定的产品和金额；没说类别或产品也可打开空白推荐表单", "skill": "wealth"},
            {"tool": "manage_task_card", "description": "card_type=wealth_planning：本人明确要求后新建、补充或放弃整体理财规划卡", "skill": "wealth"},
            {"tool": "manage_task_card", "description": "card_type=wealth_redemption：新建、补充或放弃持仓赎回卡", "skill": "wealth"},
            {"tool": "manage_task_card", "description": "card_type=wealth_risk：打开本人风险评估或重新评估问卷、填写答案、提交与确认", "skill": "wealth"},
            {"tool": "manage_task_card", "description": "card_type=wealth_returns：打开可切换周期的整体收益卡片；wealth_view：在聊天中打开产品详情或比较卡片", "skill": "wealth"},
        ],
    },
    {
        "domain": "time", "name": "当前时间",
        "queries": [
            {"tool": "get_current_time", "description": "现实当前时间及指定 IANA 时区的本地时间"},
        ],
        "operations": [],
    },
)


_INTERNAL_KEYS = ("skill", "opens_task")


def _public(entry: dict) -> dict:
    return {key: deepcopy(value) for key, value in entry.items() if key not in _INTERNAL_KEYS}


def _entries():
    for item in _CAPABILITIES:
        for kind in ("queries", "operations"):
            for entry in item[kind]:
                yield kind, entry


def describe_capabilities(registered_tools: set[str]) -> dict:
    businesses = []
    for item in _CAPABILITIES:
        queries = [_public(entry) for entry in item["queries"]
                   if entry["tool"] in registered_tools]
        operations = [_public(entry) for entry in item["operations"]
                      if entry["tool"] in registered_tools]
        if queries or operations:
            businesses.append({"domain": item["domain"], "name": item["name"],
                               "queries": queries, "operations": operations})
    return {"source": "bank_agent.capabilities", "data_kind": "service_catalog",
            "catalog_version": 2, "businesses": businesses}


def catalog_tools(registered_tools: set[str]) -> set[str]:
    """目录中已注册的全部业务工具；模型每轮只能从这里选择。"""
    return {entry["tool"] for _, entry in _entries()} & registered_tools


def task_tools() -> set[str]:
    """会打开或修改任务卡的工具。"""
    return {entry["tool"] for kind, entry in _entries()
            if kind == "operations" or entry.get("opens_task")}


def skill_tools() -> dict[str, set[str]]:
    """每个业务 Skill 对应的触发工具。"""
    result: dict[str, set[str]] = {}
    for _, entry in _entries():
        if entry.get("skill"):
            result.setdefault(entry["skill"], set()).add(entry["tool"])
    return result


def skill_domains() -> dict[str, set[str]]:
    """每个业务 Skill 所属的业务域；统一任务卡工具服务所有业务，选中它时按当前节点业务域决定加载哪些 Skill。"""
    result: dict[str, set[str]] = {}
    for item in _CAPABILITIES:
        for kind in ("queries", "operations"):
            for entry in item[kind]:
                if entry.get("skill"):
                    result.setdefault(entry["skill"], set()).add(item["domain"])
    return result
