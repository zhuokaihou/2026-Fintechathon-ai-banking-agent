"""Public, read-only description of the NOVA tools available in this deployment."""

from copy import deepcopy


# A capability is exposed only while its backing tool is registered.
# 本目录是业务工具元数据的唯一来源：
# - queries 下的工具只读；operations 下的工具打开或修改待本人确认的任务卡。
#   opens_task=True 标记虽列在 queries、但同样会生成任务卡的工具。
# - skill 是模型调用该工具时需要注入的业务 Skill 名称（skill_registry.load_skill）。
# 这两个字段只供服务端推导工具白名单和 Skill，不出现在给模型的目录里。
# - scope（可选）是业务边界说明，会随目录交给护栏和规划模型，用来区分容易混淆的业务（如转账与收款）。
_CAPABILITIES = (
    {
        "domain": "accounts", "name": "账户与资产",
        "queries": [
            {"tool": "get_financial_overview", "description": "储蓄账户余额、可用资金、冻结资金及总资产概览"},
        ],
        "operations": [],
    },
    {
        "domain": "bills", "name": "账单、预算与现金流",
        "queries": [
            {"tool": "get_bill_analysis", "description": "月度和年度收支、分类、趋势、上期比较及待核对提示", "skill": "bills"},
            {"tool": "list_transactions", "description": "已完成流水列表及筛选结果"},
            {"tool": "get_transaction", "description": "单笔已完成流水详情"},
            {"tool": "get_bill_catalog", "description": "本人商户、标签、分类规则及商户整理历史", "skill": "bills"},
            {"tool": "list_bill_anomalies", "description": "账单异常及核对状态", "skill": "bills"},
            {"tool": "preview_bill_merchant_change", "description": "商户归并或拆分的只读范围预览", "skill": "bills"},
            {"tool": "get_budget_status", "description": "总预算、分类预算、已用金额及剩余额度", "skill": "bills"},
            {"tool": "list_recurring_records", "description": "周期收入、支出及订阅计划", "skill": "bills"},
            {"tool": "list_forecast_reviews", "description": "已保存预测与实际收支的复盘", "skill": "bills"},
            {"tool": "project_cashflow", "description": "未来储蓄现金流和指定假设下的情景估计", "skill": "bills"},
        ],
        "operations": [{"tool": "manage_task_card", "description": (
            "card_type=bill：生成、替换或撤销待本人确认的账单修改确认卡，"
            "可修改流水标签与消费分类、分类规则、月度总预算与分类预算（含预警比例）、"
            "异常核对状态、周期收支计划及是否纳入预测、商户别名/归并/拆分，以及保存基准预测"), "skill": "bills"}],
    },
    {
        "domain": "contacts", "name": "联系人",
        "queries": [
            {"tool": "list_contacts", "description": "已保存联系人列表（含 contact_id、姓名、备注名、脱敏号码）"},
            {"tool": "search_contacts", "description": "按姓名、备注名或已知号码搜索联系人"},
        ],
        "operations": [
            {"tool": "manage_task_card", "description": "card_type=contact 联系人卡：新增联系人、修改备注或删除联系人；保存与删除须本人在卡上点击确认", "skill": "contact"},
        ],
        "scope": ("只整理本人保存的收款人资料：新增联系人、修改备注名、删除联系人，不转钱也不收钱。"
                  "给某人转账属于转账，向别人要钱属于收款；转账时按姓名或备注找收款人只需查询联系人，不用联系人卡。"),
    },
    {
        "domain": "transfer", "name": "转账",
        "queries": [
            {"tool": "verify_outgoing_transfer", "description": "精确核实本人向指定收款人、金额、日期范围的转出及银行处理状态", "skill": "transfer"},
            {"tool": "list_transactions", "description": "查询本人已完成的转出流水和历史转账记录"},
        ],
        "operations": [
            {"tool": "manage_task_card", "description": "card_type=transfer 转账卡：本人主动把钱付给别人，资金从本人账户流出；读取、新建、补充、修改、勾选候选或撤销单张立即或定时人民币转账", "skill": "transfer"},
        ],
        "scope": ("资金方向：本人 → 别人。由本人主动发起、本人出钱，钱从本人账户转到对方账户，"
                  "包括立即转账和到时自动执行的定时转账。"
                  "要别人把钱付给本人（要钱、催还款、AA 后让对方付份额）不属于转账，属于收款；"
                  "支付别人已经发来的收款申请也不新建转账卡，属于收款中的现有收款申请。"
                  "判断方向时看用户要办的动作以及由谁执行：本人要收款，钱流向本人；本人要转账、付款，钱流向别人；"
                  "本人要别人转账或付款给自己，钱流向本人。“给/向/跟/找某人”这类介词只表明对方是谁，"
                  "不能单凭它判断钱流向对方。"),
    },
    {
        "domain": "collection", "name": "收款",
        "queries": [
            {"tool": "list_payment_requests", "description": "查看已经存在的收款申请及状态：本人发给别人的（等对方付款）和别人发给本人的（等本人支付或拒绝）", "skill": "collection"},
        ],
        "operations": [
            {"tool": "manage_task_card", "description": "card_type=collection 收款卡：新建收款申请，请别人把钱付给本人，资金流入本人账户、本人不出钱；可设多个付款人，选择每人金额或 AA 均分总额，新建、补填、修改或撤销收款草稿", "skill": "collection"},
            {"tool": "manage_task_card", "description": "card_type=payment_request 现有收款申请卡：只处理已经存在的申请——勾选要批量取消的本人发出申请，或支付/拒绝别人发给本人的申请；不用于新建收款，也不用于本人主动转账", "skill": "collection"},
        ],
        "scope": ("资金方向：别人 → 本人。本人向别人要钱、请对方付款或还款、与别人分摊费用后让对方付自己那份，"
                  "都是新建收款申请（collection 卡），由对方付款，本人不出钱。"
                  "另一类是处理已经存在的收款申请（payment_request 卡）：取消本人发出的申请，"
                  "或回应别人向本人发起的申请（支付或拒绝）；支付这类申请虽然是本人出钱，但它是回应对方已有的申请，不是本人主动转账。"
                  "本人主动把钱给别人、对方事先没有发来申请时属于转账。"
                  "用户说本人要收款时，句中“给/向/跟/找某人”指的是付款人，钱仍流向本人。"),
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
            {"tool": "manage_task_card", "description": "新建到时由 NOVA 办理的自定义定时任务（可锁定活期资金；到时要办的事整体写入任务内容，本轮只建卡不办理），或显示已有任务卡以便本人开始、完成或取消", "skill": "scheduled"},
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
            {"tool": "search_wealth_products", "description": "回答具体产品信息问题（有哪些、代码是什么、某只怎么样），只读不建卡；笼统的理财推荐用规划卡，指明类别或产品时用推荐与申购卡", "skill": "wealth"},
            {"tool": "get_wealth_product", "description": "单只产品的费率、规则和净值表现；查到后聊天自动展示该产品的详情卡（含净值走势图）", "skill": "wealth"},
            {"tool": "compare_wealth_products", "description": "2至4只产品的规则与表现比较", "skill": "wealth"},
            {"tool": "get_wealth_positions", "description": "本人当前理财持仓、市值和浮动盈亏", "skill": "wealth"},
            {"tool": "get_wealth_returns", "description": "本人全部理财产品的整体收益", "skill": "wealth"},
            {"tool": "get_wealth_assets", "description": "本人可投资现金、持仓市值和理财总资产", "skill": "wealth"},
            {"tool": "get_wealth_risk_assessment", "description": "本人风险评估状态与等级", "skill": "wealth"},
            {"tool": "discuss_wealth_planning", "description": "只解释理财规划本身的作用、方法和理论依据，不建卡；用户要理财推荐时直接开规划卡"},
        ],
        "operations": [
            {"tool": "manage_task_card", "description": "card_type=wealth_purchase 目标产品推荐与申购卡：用户指明产品类别，或想买某只基金/某个名称或代码时打开，按类别或名称展示候选供本人选择，记录本人指定的产品和金额", "skill": "wealth"},
            {"tool": "manage_task_card", "description": "card_type=wealth_planning 理财规划卡：用户笼统地想理财、要理财推荐或问怎么配置（未指明类别或产品）时新建；依据风险评估与持仓分候选池推荐产品并给出配置比例；也用于补充或放弃", "skill": "wealth"},
            {"tool": "manage_task_card", "description": "card_type=wealth_redemption：新建、补充或放弃持仓赎回卡", "skill": "wealth"},
            {"tool": "manage_task_card", "description": "card_type=wealth_risk：打开本人风险评估或重新评估问卷、填写答案、提交与确认", "skill": "wealth"},
            {"tool": "manage_task_card", "description": "card_type=wealth_returns：打开可切换周期的整体收益卡片；wealth_view：在聊天中打开产品比较卡片（查看单只产品用 get_wealth_product，聊天会自动展示其详情卡）", "skill": "wealth"},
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
                               **({"scope": item["scope"]} if item.get("scope") else {}),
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
