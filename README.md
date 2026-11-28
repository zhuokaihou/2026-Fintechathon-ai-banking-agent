# NOVA · AI Banking Agent

NOVA 是面向银行 AI 智能体赛题的桌面 Web 工作台。用户可以用自然语言查账、发起转账、管理卡片和订阅，也可以把日程、购物和付款放在同一项任务中办理。

> 项目使用模拟银行账户、资金、交易、商户和短信通道。理财产品目录收录公开基金资料与净值，产品详情展示数据来源和日期。

![NOVA 概览页，左侧为业务导航，中间为快捷示例，底部为文字和语音输入区](docs/images/nova-home.png)

在「概览」选择“最近的钱花在哪里”或“帮我发起一笔转账”即可开始对话。左侧导航可直接进入「账单洞察」等业务工作台，办理结果可在「操作记录」中核对。首页中央的六个业务入口直接打开相应工作台。顶部「对话」菜单可以新建对话或查看历史对话。「人工客服」会在当前对话中显示带工号的模拟客服问候。

## 快速导航

- [部署说明](docs/setup/deployment.md) · 环境配置、启动命令与演示账号
- [NOVA 使用指南](docs/setup/nova_usage.md) · 对话、页面选择、业务卡片与人工接管
- [测试用例](docs/testing/test_cases.md) · 按业务场景列出的操作步骤和预期结果
- [自动化测试索引](docs/testing/automated_tests.md) · 测试环境、运行命令与用例位置
- [技术文档](技术文档.md) · 系统架构图、三板块组合求解、任务图与交易流程
- [安全自评报告](安全自评报告.md) · 五项安全机制、公开评测与仓库测试
- [第三方声明](THIRD_PARTY_NOTICES.md) · 组件来源、许可与数据说明

## 项目解决的问题

一项银行业务往往需要先查资料，再决定如何办理。例如，用户想知道最近的钱花在哪里，可以从消费占比查看商户和单笔流水，再核对其中的订阅扣费。用户准备转账时，可以先告诉 NOVA 收款人和金额，在任务卡补充信息，核对付款账户和收款人后确认。对话、业务工作台和操作记录围绕同一笔业务衔接。

## 场景与当前能力

| 赛题场景 | 当前可体验的能力 | 使用说明 |
|---|---|---|
| 智能转账 | 联系人转账、单次定时转账、AA 收款和收款申请 | 若语音把收款人姓名转成同音字，可在转账卡中从已保存的同音联系人里选定收款人。在确认卡上核对金额、收付款信息和备注。定时转账显示执行时间（北京时间），高风险转账需输入验证码。 |
| 账单分析 | 按月或年查看收支、消费占比和变化来源，追溯到商户及流水，核对异常、预算和订阅扣费 | 在「账单总览」按账期和账户查收支。在「周期与预测」从今天起比较未来 7、30 或 62 天的基准余额与假设情景，可保存基准供到期复盘。 |
| 理财操作 | 风险评估、整体配置、产品检索与比较、申购、赎回、持仓和收益查询 | 按类别、名称或代码查找产品，选择产品并填写金额，在交易预览中核对后完成本人确认与多因素验证（MFA）。 |
| 卡片管理 | 查询银行卡、申请虚拟卡、调整限额与交易渠道、锁卡、解锁、挂失及补卡 | 选择要管理的卡片，核对变更内容。临时锁卡可解锁，挂失后可继续办理补卡。 |
| 订阅／代扣 | 查看已有订阅、预计月费及关联扣费，取消订阅，体验模拟扣费与恢复 | 生效中的月度订阅到期后自动扣费，成功后更新下次扣费日。在「订阅」可核对计划日期与扣费流水，取消时由本人确认。 |
| 跨场景联动 | 多目标任务图、日历提醒、预算预留，以及模拟花店和蛋糕店的选购、下单与付款 | 以筹备生日礼物为例，先设置日程和预算，到点从日历继续办理。订单卡展示剩余预算，付款由本人授权，任务结束后释放未用金额。 |

体验账单时，登录演示账号张三，在「账单洞察」选择 **2026 年 11 月、全部账户**，即可查看七类消费、退款及订阅扣费。默认 Compose 部署在种子初始化时导入 353 笔演示流水。[账单演示数据与操作示例](docs/setup/bill_demo_history.md)

## 主要实现特点

- **按依赖办理多项任务。** NOVA 将请求拆成查询和业务准备等步骤。服务端按依赖推进任务图，遇到需要本人操作的步骤时，用户可点“继续办理”打开对应卡片，也可接管并继续填写草稿。
- **从消费占比查到流水。** NOVA 的账单结果卡保留查询时的快照。消费分类占比按消费原额计算，可切换圆环图和柱状图，点选分类查看对应流水。卡片底部的“到工作台查看最新数据”可打开当前账单。
- **从预测看到余额变化的原因。** 现金流预测结合已知收支计划和历史日常消费。历史样本充足时，系统用回测误差比较历史日均、近 14 天日均和按星期估计三种方法。用户可调整减支比例、在情景中排除指定订阅的扣费或添加临时收支，逐日比较预计余额。
- **按资金用途配置理财资产。** 配置模型结合风险承受能力、资金用途、投资偏好和已有持仓，通过凸优化和持仓约束计算活钱、稳健、进取三个板块的配置比例与金额。[理财规划原理](backend/app/knowledge/wealth_planning.md)
- **文字与语音共用业务对话。** 点击麦克风可将录音转为可编辑的文字。进入语音模式后，按住麦克风或空格说话，松开即可发送。配置阿里云百炼后可朗读 NOVA 回复。

## 安全设计原则与参考

NOVA 在对话入口使用 NeMo Guardrails 判断请求的业务范围。任务规划使用服务端登记的业务能力，执行器按当前步骤限定可调用的工具，并在调用前核验参数及引用对象的归属。回复中的金额和完成状态分别与业务数据、任务状态核对。

转账、理财申赎和卡片变更通过业务卡片取得本人授权。服务端按操作风险校验身份、版本和验证码，并记录操作编号与执行结果。响应中断后，可沿原操作编号核对流水和状态。

[安全自评报告](安全自评报告.md)按幻觉防护、注入防御、操作审计、异常熔断和沙箱环境说明实现，并列出 CaMeL、NeMo Guardrails 的设计参考、公开评测结果与复现方法。

## 安装与启动

1. 安装并启动 Docker，确认 `docker info` 和 `docker compose version` 可运行。
2. 首次部署时，在仓库根目录将 `.env.example` 复制为 `.env`。将 DeepSeek 密钥填入 `LLM_API_KEY`，为 `INTERNAL_BANK_TOKEN` 设置至少 32 个字符的独立随机密钥。需要朗读回复时，将可调用北京地域语音合成服务的阿里云百炼密钥填入 `DASHSCOPE_API_KEY`。
3. Windows 运行 `start_bank.cmd`，Linux 或 macOS 运行 `bash scripts/start_bank.sh`。启动器通过 Docker Compose 启动 PostgreSQL、后端、前端与 SenseVoice。首次构建和语音模型下载需要联网。
4. 看到 `Ready` 后，用电脑浏览器打开 [NOVA 首页](http://localhost:3000/)，窗口至少为 1101 × 600 像素。展开“演示账号帮助”登录，选择“查看我的账户与卡片”开始体验。

启动后，在服务健康页核对 `status` 为 `ok`、`portfolio_ready` 为 `true`，运行中的源码版本见 `source_revision`。[服务健康页](http://localhost:3000/health)

分平台配置、源码更新、本机运行及排障步骤见 [部署说明](docs/setup/deployment.md)。

## 产品资料与业务流程

固定资料包收录 **806 只基金**，包括债券类 242 只、混合类 501 只、权益类 63 只。产品目录另含 **19 个模拟银行产品定义**。后端启动时校验并安装随源码分发的资料包，按产品代码和版本关联产品规则、净值及持仓。[基金清单](config/wealth/compact_pool.json) · [固定资料与升级流程](docs/setup/wealth_compact_upgrade.md)

申购时选择产品并填写金额。赎回时从持仓选择产品，可按份额、市值或持仓比例填写。服务端按业务时点读取已公布的有效净值，核验风险匹配、持有期、交易窗口与额度。规划同时包含赎回和申购时，先核对并验证赎回，到账后按实际可用金额准备申购，再由本人确认和验证。成交结果可在持仓、资金流水和收益页面查看。

## 仓库结构

```text
README.md                        项目入口与使用导航
backend/app/routers/             银行、NOVA、语音及模拟商户 API
backend/app/services/ai/         能力目录、任务图、工具执行与回复核验
backend/app/services/bank/       账户、转账、账单、理财等银行业务
backend/app/security/            认证、验证码、完整性校验与熔断
frontend/                        桌面 Web 工作台、NOVA 对话与任务卡
services/sensevoice/             本地语音识别服务
config/wealth/                   产品目录、配置规则与数据来源
data/wealth/                     固定理财资料包
scripts/                         启动、资料安装与数据导入
tests/                           后端单元、集成、安全及浏览器测试
frontend/tests/                  前端逻辑测试
docs/setup/                      部署、语音与演示数据说明
docs/testing/                    手工用例与自动化测试索引
技术文档.md                      系统架构与业务算法
安全自评报告.md                  五项安全机制、公开评测与仓库测试
```

## 测试

首次体验可从三个用例开始。

- 登录演示账号，查询本人账户和卡片，再到工作台核对可用余额与卡片尾号。[C02 账户与卡片](docs/testing/test_cases.md#c02-绿色查询账户与卡片)
- 分别体验录音转为文字草稿、按住说话后松开发送，以及 NOVA 的回复朗读。[C03 语音输入与回复朗读](docs/testing/test_cases.md#c03-语音输入与回复朗读可选)
- 在「现金流预测」选择未来 7 天，仅填写每日额外开销 10 元，核对情景期末余额比基准少 70 元。恢复基准并保存后，到「预测复盘」查看记录。[C11a 现金流情景比较与预测复盘](docs/testing/test_cases.md#c11a-现金流情景比较与预测复盘)

开发者可按场景运行 pytest、Node.js 逻辑测试和 Playwright 浏览器脚本。索引列有测试文件、运行命令和按日期记录的结果。[自动化测试索引](docs/testing/automated_tests.md)

## 主要技术与第三方组件

| 组件／服务 | 本项目用途 | 官方来源 |
|---|---|---|
| React、TypeScript、Vite | 构建桌面工作台、对话界面与业务卡片 | [React](https://github.com/react/react) · [TypeScript](https://github.com/microsoft/TypeScript) · [Vite](https://github.com/vitejs/vite) |
| FastAPI、Pydantic | 提供后端接口，校验请求参数及结构化数据 | [FastAPI](https://github.com/fastapi/fastapi) · [Pydantic](https://github.com/pydantic/pydantic) |
| PostgreSQL、SQLAlchemy | 保存账户、交易、任务、会话与审计记录 | [PostgreSQL](https://www.postgresql.org/) · [SQLAlchemy](https://github.com/sqlalchemy/sqlalchemy) |
| DeepSeek API | 理解自然语言、规划任务、选择工具并生成回复 | [DeepSeek](https://www.deepseek.com/) |
| NeMo Guardrails 0.25.0 | 在对话入口执行请求范围检查 | [NeMo Guardrails](https://github.com/NVIDIA-NeMo/Guardrails) |
| ECharts | 绘制账单分类、现金流趋势和产品净值曲线 | [ECharts](https://github.com/apache/echarts) |
| react-markdown、remark-gfm | 渲染对话回复中的 Markdown、表格和列表 | [react-markdown](https://github.com/remarkjs/react-markdown) · [remark-gfm](https://github.com/remarkjs/remark-gfm) |
| SenseVoiceSmall | 在本地 CPU 上将用户录音转为文字 | [SenseVoice](https://github.com/QwenAudio/SenseVoice) |
| 阿里云百炼 Qwen-TTS | 将 NOVA 的回复合成为语音，支持流式播放 | [百炼语音合成](https://help.aliyun.com/zh/model-studio/tts-model/) |
| pypinyin | 为转账卡查找与收款人姓名同音的已保存联系人 | [python-pinyin](https://github.com/mozillazg/python-pinyin) |
| AKShare | 获取市场数据、准备理财资料 | [AKShare](https://github.com/akfamily/akshare) |
| Docker Compose、Nginx | 编排服务、托管前端静态资源并代理同源 API | [Compose](https://github.com/docker/compose) · [Nginx](https://nginx.org/) |

组件许可、模型来源与数据使用说明见 [第三方声明](THIRD_PARTY_NOTICES.md)。
