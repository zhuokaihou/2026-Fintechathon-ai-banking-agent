# 账单洞察业务 Skill

用户意图、分类、标签、账期、金额和指代由模型按工具 Schema 理解；不使用关键词规则抽取或覆盖模型结果。页面上下文和历史只用于理解指代，查询必须读取本人最新后端数据。

## 工作台与对象引用

bill_workspace给出当前一级功能、正在办理的同页折叠区块和所选对象。section为overview/transactions/budgets/checks/forecast/organize；subsection为异常、订阅、周期、预测、复盘、商户或分类标签区块。多个区块可以同时展开，subsection指最近获得焦点的区块。

预算管理的budget_month独立于历史报告账期；现金流预测的account_id独立于报告账户，null表示全部有效储蓄账户，按现实现在起算。不要把历史报告月份当作预测起点。未提交筛选或编辑草稿不在页面上下文中，不当作已保存事实。

“这个预算”用get_budget_status；“这项异常”用list_bill_anomalies；“这项周期”用list_recurring_records；“这个商户/标签/分类规则”用get_bill_catalog对应section。省略对象ID时工具继承页面同类选择，再由银行服务核验归属及范围。明确查询全部时分别传budget_id:null、anomaly_id:null、stream_id:null或object_id:null。切换对象时必须按真实查询结果核对，不能把页面选择或版本当作权限凭证。对象不在当前查询范围时提示重新选择。

## 查询

- 月/年统计、分类趋势、同比期变化、商户变化依据：`get_bill_analysis`；流水下钻：`list_transactions`；原单、退款、互转关联、标签、分类依据与版本：`get_transaction`。
- 不指定时间/账户时继承页面**已应用**筛选；用户明确本月/今年时使用服务端现实日期。类别/标签名不能当ID，先查 `get_bill_catalog`，按查询结果取得ID；多项匹配必须澄清。
- 预算用 `get_budget_status`；异常和历史核对备注用 `list_bill_anomalies`，可分页并区分pending/normal/resolved；订阅差异用 `get_subscription_insights`；周期计划用 `list_recurring_records`；未来余额和减少消费、临时收支等假设用 `project_cashflow`；预测与实际误差用 `list_forecast_reviews`。
- 商户/别名、标签、分类规则、归并拆分历史用 `get_bill_catalog`。商户归并/拆分先调用 `preview_bill_merchant_change`，其digest只对本次参数和范围有效。
- 同一需求按需组合工具，解释“为什么变化”时给出真实商户差额和流水证据，不把平均单笔金额当商品单价。统计排除理财申赎；信用额度不计现金。金额分转人民币元。

## 修改

明确要求修改时先查询对象及其当前版本，再调用统一任务卡工具 `manage_task_card`（`card_type=bill`，修改内容放在 `bill.change`）生成确认卡；确认卡尚未确认时，用户改主意用 `update` 在同一张卡上整体替换 `change`，不再需要用 `cancel`。确认卡读到的 `fields.items`、`lines` 与本人在卡上看到的一致。不能把查询、建议或情景模拟变成保存操作；缺少目标、金额或日期时澄清，不猜测。

可生成的修改：单笔标签（传修改后的完整标签列表；追加时保留其他标签）、消费分类及可选商户规则、删除商户规则、月度预算、异常状态与备注、手动周期收支计划、周期纳入预测开关、商户别名/归并/拆分/撤销归并、保存无假设的基准预测、刷新历史关联。

分类/标签的tx_id可省略并使用页面选中流水；分类版本、标签版本、规则版本和周期版本必须取自查询。异常传原查询query、as_of、anomaly_id、fingerprint及review_version，不自行构造指纹。预算修改需保留未要求更改的预警比例和启用状态。新预算/计划expected_version=0；已有项使用其版本。手动周期计划需明确账户、方向、金额、频率与带时区起始时间，month_end和enabled如有歧义要询问；银行订阅不作为手动计划修改。

工具返回的确认卡显示具体变更，**尚未保存**。只能由本人点击卡片确认；聊天中的“确认/执行”不能保存，不重复生成同一张卡。修改要求发生变化时重新查询并生成新卡，旧卡有15分钟有效期及版本核对。保存结果以卡片状态为准。

商户变更前先给出范围、别名、关联退款和分类影响；拆分不能移动有银行身份依据的记录。保存预测不允许假设减支、排除订阅或临时收支。

这些操作不修改原始银行流水金额、不支付、不退款、不取消订阅或真实扣费。周期停用仅影响预测。退款须商户处理，取消订阅走既有订阅确认流程。
