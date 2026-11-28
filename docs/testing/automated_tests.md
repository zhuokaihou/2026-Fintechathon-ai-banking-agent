# 开发者自动化测试与证据索引

从仓库根目录运行以下命令。按功能查找测试文件可使用下文的索引，界面操作步骤见 [手工测试用例](test_cases.md)。

## 环境与执行命令

后端使用 Python 3.11 和 pytest。在项目虚拟环境中安装基础依赖和对话入口护栏。多数业务用例使用夹具创建的 SQLite 库，PostgreSQL 并发用例使用各测试指定的独立测试库。模型协议与语音代理测试通过测试夹具隔离真实凭据，并模拟上游响应。

```bash
python -m pip install -r backend/requirements.txt -r backend/requirements-guardrails.txt
python -m pytest -q tests/unit/test_planning_knowledge.py tests/unit/test_nova_runtime.py
```

以下两组对应手工用例 C11a（现金流预测与复盘）和 C03（语音输入与回复朗读）。

```bash
python -m pytest -q tests/unit/test_bill_spending_model.py tests/integration/test_bill_enhancements.py tests/integration/test_bill_decisions.py
python -m pytest -q tests/unit/test_voice.py tests/unit/test_nova_voice_reply.py
```

前端在 `frontend` 目录执行 `npm ci` 和 `npm run build`。使用支持 TypeScript 类型擦除的 Node.js，从仓库根目录运行现金流曲线测试或全部前端逻辑测试。

```bash
node --experimental-strip-types --test frontend/tests/cashflowLines.test.ts
node --experimental-strip-types --test frontend/tests/*.test.ts
```

## 用例、人工步骤与预期

下表将界面操作对应到测试代码。涉及资金和状态变更的人工用例使用独立演示账户。

| 编号 | 步骤 | 预期／对应代码 |
|---|---|---|
| T01 登录与动效 | 错误密码登录，再用有效密码登录；观察球体及页面 | 失败恢复表单；成功球体约0.5秒移动，再约0.5秒淡入，淡入期间不可交互；`tests/browser/login_orb_transition.mjs`，全拦截API |
| T02 操作阶段 | 查看准备方案、确认、MFA及成交各阶段 | “待本人确认”“待验证码验证”“待提交”“已成交”区分，未知状态提示核对。按操作用例做浏览器验收，理财反馈逻辑见 `frontend/tests/wealthFeedback.test.ts` |
| T03 验证器与安全拒绝 | 测试首次绑定、已绑定状态、合法时间漂移、并发消费、错误验证码与安全锁定 | 首次绑定可完成，已绑定凭据保留，同一验证码只消费一次。见 `tests/security/test_totp_enrollment.py`、`tests/security/test_circuit_breaker.py`；并发项需配置独立 `BANK_TEST_DATABASE_URL` |
| T04 中断提示 | 在模拟网络中返回超时／500响应 | 按操作用例核对界面是否引导查询原操作。理财反馈逻辑见 `frontend/tests/wealthFeedback.test.ts`，丢失响应后的记账幂等见 `tests/integration/test_bank_readiness.py` |
| T05 跨场景示例 | 更多示例→账单与订阅一起看／日程与扣费一起看 | 在模拟 API 中核对界面发出的请求正文与所选示例一致。见 `tests/browser/nova_feedback_examples.mjs` |
| T06 规划知识问答 | 选取知识段落、请求规划入口、恢复已开始的规划 | 核对原文引用、来源拒绝、摘要校验、入口链接、继续办理时的状态提示和隐私字段脱敏。`tests/unit/test_planning_knowledge.py` |
| T07 产品检索与申购准备 | 类别／名称搜索、本人选品及逐只填金额 | 核对候选与已选清单、按产品恢复金额，以及申购准备后的待确认状态。`tests/integration/test_nova_product_name_search.py`、`frontend/tests/productSelection.test.ts` |
| T08 卡片状态刷新 | 修改未提交的日程、收款或银行卡表单，再刷新相同服务端资料 | 无关刷新不覆盖输入，真实字段更新仍应用；`tests/browser/card_refresh_regression.mjs`，全模拟API |
| T09 交易授权与幂等 | 复用银行授权相关隔离测试中的确认、验证码、同操作号重放 | 未授权不能执行，同操作号不重复记账；使用 `tests/security/` 及 `tests/integration/` 中的隔离账本夹具 |

## Agent能力与既有测试索引

同一单元格内的简写文件名沿用前一个文件的目录。

| 能力 | 既有测试文件（仓库相对路径） | 主要断言 |
|---|---|---|
| 能力目录、路由、模型协议 | `tests/unit/test_nova_capabilities.py`、`test_nova_runtime.py`、`test_llm_service.py` | 能力目录与模拟模型协议 |
| 多目标规划及顺序执行 | `tests/unit/test_nova_task_graph.py`、`tests/integration/test_nova_execution_queue.py` | 依赖、状态和执行队列 |
| 账户与基础查询 | `tests/integration/test_nova_reads.py` | 工具与隔离数据读路径 |
| 联系人、转账、收款与收款申请 | `tests/integration/test_nova_contacts.py`、`test_nova_transfer_manager.py`、`test_task_transfer_flow.py`、`test_nova_collection.py`；`tests/unit/test_nova_payment_requests.py` | 联系人识别、转账草稿、收款对象与收款申请 |
| 账单、整理确认及结果卡 | `tests/integration/test_nova_bill_insights.py`、`tests/unit/test_nova_bill_result_cards.py`、`tests/integration/test_bill_decision_api.py` | 统计、受控修改与展示数据 |
| 卡片与订阅 | `tests/integration/test_nova_cards_subscriptions.py`、`test_cards_controls.py`；`tests/unit/test_subscriptions.py` | 查询、任务与银行校验 |
| 日程 | `tests/integration/test_nova_calendar.py`、`tests/unit/test_calendar.py` | 日程查询／变更及归属等用例 |
| 模拟商户联动 | `tests/integration/test_nova_shops.py`、`test_flower_shop_payment_flow.py`、`test_cake_shop_payment_flow.py` | 商品、订单与模拟银行付款链 |
| 定时任务 | `tests/integration/test_scheduled_tasks.py` | 调度服务与时间转换 |
| 风险评估、推荐、持仓、收益及申赎任务 | `tests/integration/test_nova_wealth.py`、`test_nova_wealth_steps.py`、`test_nova_holdings_continuation.py`、`test_nova_product_name_search.py` | 任务及语义结果、候选引用与状态 |
| 配置计算与金额约束 | `tests/unit/test_wealth_portfolio_model.py`、`test_wealth_portfolio_differences.py`、`test_wealth_portfolio_acceptance.py` | 算法／约束测试及历史对照 |
| 本地知识问答与启动确认 | `tests/unit/test_planning_knowledge.py` | HTTP协议、知识原文、证据引用及阶段，使用模拟模型响应 |
| 人工接管、会话恢复与清理 | `tests/integration/test_nova_presentation.py`、`test_nova_conversation_history.py`、`test_nova_conversation_removal.py` | 本人归属、任务／输入与历史保存 |
| 安全与审计 | `tests/security/`、`tests/integration/test_operation_audit.py` | 隔离安全用例、模拟短信及记录 |

## 浏览器用例

浏览器脚本使用独立 Playwright 实例。`PORTFOLIO_PLAYWRIGHT_MODULE` 指向已安装的 Playwright 入口模块，`PORTFOLIO_BROWSER_EXE` 指向 Chrome、Edge 或 Chromium 可执行文件。以下脚本拦截业务 API 请求，可通过 `WORKSPACE_TEST_URL` 指定前端地址。

前端首页默认从 `http://127.0.0.1:3000/` 加载。以下三项分别检查示例与提示、登录交互、工作台的交易核对与验证界面。

```bash
node tests/browser/nova_feedback_examples.mjs
node tests/browser/login_orb_transition.mjs
node tests/browser/workspace_confirmation_layout.mjs
```

组件脚本默认从 3019 端口加载测试页。先在 `frontend` 运行 `npm run dev -- --host 127.0.0.1 --port 3019`，再从仓库根目录执行：

```bash
node tests/browser/card_refresh_regression.mjs
node tests/browser/nova_task_graph_links.mjs
```

## 当前竞赛核心回归

| 范围 | 测试入口 | 核对内容 |
|---|---|---|
| 现金流预测与复盘 | [消费模型](../../tests/unit/test_bill_spending_model.py)、[现金流与情景](../../tests/integration/test_bill_enhancements.py)、[预测记录](../../tests/integration/test_bill_decisions.py)、[前端曲线](../../frontend/tests/cashflowLines.test.ts) | 星期消费模式、近期消费变化、样本不足、额外开销的期末差额、基准保存、到期收支比较及趋势线的起止金额。 |
| 账单与订阅 | [账单演示数据](../../tests/integration/test_bill_demo_history.py)、[NOVA 结果卡](../../tests/unit/test_nova_bill_result_cards.py)、[订阅扣费](../../tests/unit/test_subscriptions.py) | 演示流水及导入结果、账单查询快照、月度订阅到期扣费、同一期只扣一次。 |
| 语音输入与朗读 | [语音代理](../../tests/unit/test_voice.py)、[语音回复](../../tests/unit/test_nova_voice_reply.py) | 登录后转写、识别超时与就绪状态、模拟上游的流式语音和语速参数、语音稿对应的业务卡片状态。实际麦克风与扬声器操作见 C03。 |
| 对话与任务图 | [会话历史](../../tests/integration/test_nova_conversation_history.py)、[任务图](../../tests/unit/test_nova_task_graph.py) | 按轮回查会话记录，核对任务依赖及状态。会话历史用例还核对模拟客服问候在恢复与重试后的内容和工号。 |
| 入口范围检查与回复核验 | [范围判断](../../tests/unit/test_scope_guard.py)、[范围审计](../../tests/integration/test_scope_guard_audit.py)、[回复数字](../../tests/unit/test_reply_numbers.py) | 业务范围判定、护栏运行异常、审计归属与回复数字的证据匹配。 |
| 转账授权 | [短信验证](../../tests/security/test_sms_2fa.py)、[工作台确认界面](../../tests/browser/workspace_confirmation_layout.mjs) | 短信挑战与当前操作的关联，以及确认信息、验证方式和业务卡片的展示。 |
| 理财成交与恢复 | [目标申购](../../tests/integration/test_wealth_target_purchase.py)、[刷新预览](../../tests/integration/test_wealth_review_refresh.py)、[分步执行](../../tests/integration/test_wealth_incremental_flow.py) | 申购金额、交易数量、余额及刷新后的操作状态。 |

公开工具、数据集和仓库安全用例的评测条件及结果见[安全自评报告第 4 节](../../安全自评报告.md#4-测试与评测结果)。

## 验证记录

- **2026-11-28，`main` 的 `87b7d5d`。** 定向回归共 72 项 pytest 通过，现金流曲线的 Node.js 测试 4 项通过。从仓库根目录可复跑同一组测试。

```bash
python -m pytest -q tests/unit/test_bill_spending_model.py tests/integration/test_bill_enhancements.py tests/integration/test_bill_decisions.py tests/integration/test_bill_demo_history.py tests/unit/test_nova_bill_result_cards.py tests/unit/test_nova_voice_reply.py tests/unit/test_subscriptions.py tests/integration/test_nova_conversation_history.py::test_support_button_preserves_the_greeting_in_history_and_on_retry
node --experimental-strip-types --test frontend/tests/cashflowLines.test.ts
```

- **2026-11-28，`main` 的 `a9ecaf7`。** 上述现金流与语音两组 pytest 命令覆盖的 5 个文件合计 70 项通过。现金流曲线的 Node.js 测试 4 项通过。后端使用隔离夹具，语音服务响应由测试模拟。
- **2026-10-30。** 当次前端 Node.js 测试 128 项通过，Docker 内 TypeScript 与 Vite 生产构建通过。`tests/browser/nova_feedback_examples.mjs` 使用模拟 API 核对了示例发送、结果未知时的提示和重试请求编号。
