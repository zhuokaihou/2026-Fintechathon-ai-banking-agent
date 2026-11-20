# 给 GPT‑6.2 Sol High 的 NOVA 前端视觉与体验升级指南

本指南用于下一轮实施。基线为本地 `main` 的 `8a58b1d`，与本次核对时的 `origin/graph-based-agent` 跟踪记录一致。开始前读取 `AGENTS.md`、`git status --short --branch`、`git log -1 --oneline`，保留已有工作。若 HEAD 已前进，先核对本文点名的组件与新差异，在当前工作树继续。旧指南中的临时集成分支已过时。

**设计目标**是让空对话中最醒目的是光球，办理时最醒目的是对象、金额和下一步。工作台与 NOVA 应能辨认出同一笔业务。批准实施后按第 1 至 6 节完成，先验证两个试点，再做后续项目。交付范围是现有中文桌面 Web 应用的视觉精修和所列键盘体验。本地 Docker、现有 React/CSS、系统字体与资源足以实现。变更选择控件的交互类型，按用户要求另行确认。

## 1. 先留一组可比的基线

使用同一个隔离账户、业务夹具、浏览器、缩放、滚动位置和视口。记录提交号与所测服务。已有 `.deps/workspace-redesign/` 中的图可帮助找到入口；有的旧图还显示单选版「收益统计」，当前源码已使用居中页签。实施前重新取图，以当前入口为准。

| 画面 | 操作与取证 |
| --- | --- |
| 空对话、已有消息 | 1600 像素宽分别取侧栏和展开态。记录空对话示例、光球落点、顶栏。再取长对话滚动中、滚到底、语音反馈使输入栏变高三个画面。 |
| 受限的桌面空间 | 1280 像素宽、侧栏常驻。记录工作台转账的两处分段控件、理财四个二级菜单和规则入口。记录 NOVA 转账任务、历史面板长标题及独立删除按钮。2560 像素宽记录同一组展开、收起终态。 |
| 数据与办理 | 财务概览总资产及支出、账单预测、理财产品详情、银行卡综合操作的两项待办、带已填数量的理财赎回。截图用演示对象。录一小段展开与中途反向，静止截图无法证明连续性。 |

## 2. 两个材质试点

### 2.1 悬浮输入栏借鉴 Liquid Glass

改动入口为 `frontend/src/homeWorkspace.css` 和 `components/NovaChat.tsx`（下文组件路径均相对 `frontend/src/`）。优先检查样式表尾部和桌面媒体查询的最终计算样式。已有消息时，`.nova-composer-area` 负责定位和穿透，`.agent-compose` 承载输入及按钮，`.agent-body` 负责滚动。**只给表单外壳上一层乳白玻璃。** 上缘留细亮边，阴影短且向下。保留输入文字、麦克风、发送按钮的独立前景和焦点环。空对话可沿用同一轮廓，底色更稳。

先给出可独立使用的实色样式，再用 `@supports (backdrop-filter: blur(1px))` 增强。可从白色约 88% 不透明度、12px 的局部模糊和 1px 受光边开始，三项只是调样起点。先验是否还能读出后方第二行字，再决定是否增加底色遮盖。内层输入已有底色，观察外壳边缘是否透色即可。装饰层设 `pointer-events: none`。避免在整条页脚、滚动容器或输入子控件叠加滤镜。

保留 `ResizeObserver` 测得的 `--nova-composer-height`、末尾留白和贴底行为。保留 `showExamples` 对会话内容、加载及忙碌状态的判断。合并后的表单实际渲染输入框、`NovaVoiceInput` 和发送键。遗留的 `.nova-focus-hint` 样式不代表仍有「理财补充对象」入口，保持现有渲染结构。临时语音反馈按原计时消失，服务不可用时能看见重试，识别文字仍由用户决定发送。提示须在栏内完整换行。

**试点通过条件**：一张带金额的卡片从栏后滚过，边缘能看见色块移动，前景只读到一层清楚文字。滚到底后末条消息、卡片按钮均可见、可点。输入栏两侧空白仍可滚动；输入、语音和发送在侧栏及展开态均可操作。以模糊关闭后的同一画面验证实色回退。[Apple 材质](https://developer.apple.com/design/human-interface-guidelines/materials)

### 2.2 新建／历史对话面板借鉴 Acrylic

只处理展开的 `#nova-history.nova-conversation-nav`。给临时面板高不透明度底色、比输入栏更稳的磨砂面及一层柔影。保留顶部胶囊触发器。检查 `NovaChat.tsx` 的两条挂载路径：有 `headerControls` 时 portal 到顶栏，无挂载点时在聊天面板内。样式应匹配两条路径。长会话名可截断并保留可访问名称，删除键独立占位，当前项、悬停、焦点和忙碌禁用可区分。

现有结构是带会话按钮和删除按钮的 `nav`。沿用 Tab 顺序、Enter/空格和触发器的展开属性。在现有路径补齐历史面板的 Escape 关闭和焦点归还；当删除确认等弹层已打开，先由最上层消费 Escape。选择会话保留加载过程，删除保留原确认步骤。单纯打开或关闭历史面板不得切换会话、创建会话或清空输入。

**试点通过条件**：在卡片、深色块和渐变底上分别打开，菜单不被裁切，最末行及删除键可达；仅用键盘打开历史、进入删除确认、取消、退出历史后，焦点落在合理的原触发位置。在这两处试点验证通过后继续第 3 节。[Microsoft Acrylic](https://learn.microsoft.com/en-us/windows/apps/design/style/acrylic)

## 3. 同步外壳、控件、数据阅读面

| 表面或操作 | 实施决定及验收重点 |
| --- | --- |
| NOVA 背景与顶栏 | 借鉴 Mica 长驻背景的柔和层次，用现有不透明紫青渐变。沿用光球左上受光，顶栏下缘一条浅边，输入栏和浮层阴影向下。空对话保留光球最亮，办理中让阅读区背景均匀。使用现有 `NovaMascot` 单球及落点；全屏实时模糊、鼠标追光、动态折射和额外画布均超出本轮范围。[Microsoft Mica](https://learn.microsoft.com/zh-cn/windows/apps/design/style/mica) |
| 展开、收起和登录 | `App.tsx` 控制 `nova-mode-changing`、`nova-workbench-covered`，`homeWorkspace.css` 已有 380ms 面板过渡及约 100–140ms 标题过渡。沿用同一进度移动顶栏与背景边缘。展开时保留尚未被覆盖的工作台，收起时及时露出；中途反向连点时仍只有一份标题、一个光球。减少动态效果时直接到达可操作终态，登录光球转场独立回归。[Apple 动效](https://developer.apple.com/design/human-interface-guidelines/motion) |
| 菜单、按钮与焦点 | 左侧主导航用圆角矩形，主次动作沿用胶囊，图标按钮保留合适的圆形点击区。页签用文字、选中标记和场景色；保留 `WorkspaceTabs` 方向键、Home/End、跳过禁用项。逐一测未选、已选再悬停、按下、键盘焦点、禁用。重点看紫色理财页签和麦克风图标。用现有场景变量，限制样式作用域。 |
| 表单选择 | 付款账户、风险问卷、账单筛选、页大小和目标产品「匹配方式」沿用原生 select。只统一关闭态、高度、边框、箭头留白、错误及禁用。目标产品匹配方式和类别／名称字段在空间足够时并排。转账「手机号／银行卡号」和「立即／定时」均与各自标签同一行靠右，复用既有分段样式。赎回输入的份额／市值／比例用现有单选，圆点与文字中心对齐且整项可点。收益统计用居中页签。联系人、多选产品和持仓继续用已有专用选择器。原生选项面板交给浏览器。[Fluent Web 下拉控件](https://fluent2.microsoft.design/components/web/react/core/dropdown/usage) |
| 任务卡和弹窗 | 表单、交易核对、产品详情和风险问卷用实色。由 `NovaTaskPresentation` 的外壳统一留白，先检查内层背景、border、shadow 的叠加，避免出现贴着文字的第二道框；保留真实输入边界。短定义复用 `HelpTooltip` 的悬停和键盘焦点方式。多段统计口径复用 `ExplanationPopover` 的点击、再次点击、×、Escape。需要紧邻数字的短提示优先在侧面，边缘处检查裁切。长说明在屏内放得下时应完整展开。业务对话框用 `Modal`，保留允许关闭时的 ×、关闭期间禁用、焦点圈定及返回。背景、卡片、菜单、模态的层次用少量局部阴影表达。 |
| 工作台尺寸与刷新 | 保留 `WorkspaceScrollbar` 和已有业务区宽度约束。侧栏宽度在一级、二级菜单切换时稳定；理财四个菜单在 1280 桌面全部可见，规则入口允许另行右对齐。横向滚动只在宽表或图的内部发生。同一用户刷新同一数据时保留已有值、时间、卡高及滚动位置，标明刷新中；成功替换，失败标出旧值时间和重试。初次失败展示失败状态。登出或换身份沿用既有隔离。 |

**可访问性与性能**：普通文字对比度目标 4.5∶1，关键图标、控件边界及焦点指示目标 3∶1；在实际合成背景上检查。给 `forced-colors: active` 留系统色、可见轮廓与选中标记，并检查 `prefers-reduced-motion`。局部变量放在实际消费的两个表面或其公共祖先，考虑 portal 的真实祖先。`Modal` 自身也使用 `.home-workspace`；改这个选择器会影响弹窗。不要给 `body`、`#root`、整块 `.agent-panel` 或 portal 宿主加 filter/transform 以制造材质，避免改变层叠和定位。用相同夹具记录改前改后的长对话滚动、键入和反向切换；出现卡顿先缩小滤镜面积或提高底色遮盖。报告实测环境与差异。[Apple 布局](https://developer.apple.com/design/human-interface-guidelines/layout) · [Apple 字体排印](https://developer.apple.com/design/human-interface-guidelines/typography)

## 4. 合并后的业务映射决定哪些地方可以共用

**同一个对象在两端要能认出，同一笔待办只能继续一次。** 自然语言输入在 NOVA。工作台保留分区、宽表与直接办理；聊天可以把当前一步收紧。已有共享组件优先复用，业务动作、身份、版本和数据写入由现有实现负责。视觉工作集中在表面、排版、焦点与动效。以下是验收对照，不需要据此重写 Agent。

| 对照路径 | 给 Sol 的具体约束 |
| --- | --- |
| 任务图、队列、理财步骤 | `graph_runner.py` 执行计划。`NovaChat` 以助手消息 `request_id` 分组，`NovaTaskGraph` 单图或多图泳道只读，保留原生 details、局部横滚、依赖、节点详情、待本人确认／失败／取消等真实状态。队列「停止后续办理」维持业务动作。理财步骤依 `Wealth/stepFlow.ts`，只有已完成且可回退的步骤允许发起回退，保留 token 确认和受影响步骤说明。视觉上区分查看、导航和会重置输入的操作。历史任务图仍可回看，沿用已结束任务的模型摘要策略。[Fluent Responsible AI](https://fluent2.microsoft.design/responsible-AI) |
| 银行卡综合操作（926b7ef） | `NovaCardOperationCard.tsx` 的选卡、虚拟卡、综合操作各有入口。综合卡绑定一张银行卡，可跨栏目积累限额、渠道等多项修改，合为一次银行预览，由原权限决定确认及最高验证要求。工作台 `CardManagement/index.tsx` 接管时在目标卡行复用原任务。保留服务端可用栏目、`pending_changes`、版本、`operation_id`、`allowed_actions`、撤回／重试与结果。排版顺序为卡名与尾号 → 待办明细 → 核对与验证。不能把待办拆成多个独立提交按钮。 |
| 理财任务表单（ce02f30、33cd6df、f7de057） | `NovaWealthCard`、`Wealth/StructuredActionPanel`、`RedemptionDialog`、`ReturnsView` 和 `ProductDetail` 服务于多种入口。保留服务端表单版本、选中的产品和持仓、逐笔输入、任务引用、收益期间与观察窗口写回。计划分桶候选、目标推荐及申购、持仓赎回按各自步骤推进。赎回输入方式改变计量单位，沿用原清空／恢复规则；实时到账保留核对、本人确认和验证。不要重新出现「普通／快速赎回」选择。回退、旧版本和待核对结果继续用原恢复流程。 |
| 理财原任务接管（ab2305b） | `Wealth/continuationTarget.ts` 在 session 匹配、已有 task 且尚无执行计划时映射：planning → 理财规划，recommend/purchase → 目标产品推荐，positions/redeem → 持仓与收益。`ContinuedTask` 在该 session 读取并匹配 `task_id + context_id`，用 `inWorkspace` 展示原卡。已有 `execution_plan_id` 走 `RecoveredPlan`；收益、产品详情等沿用各自已有恢复入口。读取失败提供原任务重试。渲染和切页不能另建单，也不能用列表第一项代替丢失的目标。 |
| 转账、收款与生活服务付款 | `NovaTaskPresentation` → `services/manualPrefill.ts` → `App.tsx`/目标组件。草稿恢复账户、对象、金额、备注、定时日期；改收款人沿用重新核验。已生成待确认转账进入原 `task_id` 核对。多人收款保留成员和分摊，收款草稿打开发起页，订单付款及已接受申请定位原 `payment_request_id` 和关联付款任务。打开目的地不等于同意付款。 |
| 接管释放与焦点 | `novaHandoffCandidate.ts` 从当前会话可用项中优先选聚焦任务，否则取最后一项。保留 `NovaTaskPresentation` 同一请求的释放回执、结果不明时查询及重试；人工接管可能产生合法的 release 写入及停止后续任务。原卡摘要可再进入工作台。先选择正确子视图、展开或翻到目标对象，挂载后用 `utils/workspaceFocus.ts` 定位：短区尽量居中，高区从开头显示。装饰层不抢焦点；折叠、停靠、全屏间复用同一个任务宿主。 |
| 会话身份 | 已有内容的对话在**退出登录时**准备下一次空会话；空会话沿用，原历史可选。保留按用户隔离、失败后空白入口及现有登录行为。验收同时看历史切换、登出再登录与注册验证器弹层。 |

## 5. 逐场景做有限的视觉调整

| 场景 | 可见结果与要复验的操作 |
| --- | --- |
| 财务概览 | 保留深底资产卡，白色大金额落在深色区。账户卡与扣款各有就近入口；阅读顺序仍是资产、账户、支出与近期流水。对照资产／账单刷新、失败重试、分页、所有权和信用额度口径。 |
| 转账、卡片、订阅 | 保留宽行及所选对象内的核对位置。转账两组分段的结构、间距与选中态用 `transferTiming.css` 和当前桌面基线对照。卡片综合操作、选订阅问 NOVA、模拟扣费、取消预览及令牌、账单跳转订阅分别检查。费用、时效、不可撤销性在决定前可见。 |
| 账单洞察 | 六个稳定分区共用现有页签，选中线、焦点、局部操作使用账单场景色。金额同列右对齐、等宽数字、保留正负号和单位。实色绘图区，预测以线型和图例区分基准、假设和历史；不要只靠降低透明度区分。对照 `BillAnalysis/` 和 `NovaBillResultChart` 的同指标标签、范围、读数和下钻。账期、筛选、所选对象、异常依据和「问 NOVA」上下文须可恢复。[Apple 数据图表化](https://developer.apple.com/design/human-interface-guidelines/charting-data) · [Apple 图表](https://developer.apple.com/design/human-interface-guidelines/charts) |
| 理财工作台与 NOVA 理财卡 | 四个工作台目的地为理财规划、目标产品推荐、持仓与收益、产品查询与比较。资产分解居中纵排，风险评估入口靠资产右侧，评估用原问卷弹窗。候选卡标题及详情入口同排，申购、服务、赎回费同处阅读；表格和产品净值图留足宽度。走势近一月／三月／一年只改变相应区间指标；「近一年夏普比率」沿用 `oneYearSharpe.ts` 的有效已存值及按产品的快照回退，缺失按原显示，零与缺失分别处理。维持排序、缓存、增量采集与计算口径。界面无需解释存档实现。 |
| 日历、商店与商户 | 日历查看、新增、导入、删除及已有编辑操作保留；商品、订单与跳转付款的视觉动作靠近相应对象。商户角色入口独立，订单处理、退款、流水、审计依原范围展示。共享浮层只同步阴影、焦点与反馈。 |
| 定时任务、操作记录 | 任务状态、锁定金额、取消及退回靠在一起；保留本地时区与转账北京时间的明确区分。操作记录保留应用中的筛选、导出范围、更多记录和所选对象执行链路。资产、账单、收益与交易行均检查零、负数、长金额、空值、加载中与失败。 |

文案仅修实际妨碍理解的地方。手续费、到账时间、锁定与退回、风险和影响后续步骤的重置必须在相应决定前可见。短口径放侧提示，多段方法按需展开；实现细节、采集日志及重复免责语可移出界面。保留必要的模拟环境识别。避免批量删除 hint、notice 或含“确认”的句子。保留当前统一页头和局部业务对象标题。

## 6. 交付前用实际行为验收

1. **视觉与键盘**。在 1280、1600、2560 桌面宽度复验第 1 节画面。加测桌面门槛 1101 × 600，以及略低于宽／高任一限制和移动设备标识的白屏提示。检查桌面、登录、工作台及商户入口；无需手机业务布局。记录默认、键盘焦点、选中再悬停、减少动态、实色回退和强制颜色。打开模态时输入栏、光球及模拟滚动条不得盖住操作。拍前后同状态图和双向切换记录。
2. **三条必须跑的隔离业务路径**。① 转账草稿填人及金额 → 切换侧栏、打开再关闭历史 → 接管 → 修改 → 核对；另取一笔已生成任务，记录原 ID 和创建、执行次数。② 同一张银行卡备有「调整单笔限额」和「关闭境外渠道」→ 接管 → 目标卡行同显两项 → 一份预览和相应验证。③ 用已有的赎回夹具带 `5.0001` 份接管 → 落在「持仓与收益」原任务，仍是同一持仓及数量；有计划时恢复原计划。另测返回修改、读取失败及重试、至少一次多任务焦点选择。只有用户明确提交的交易在隔离夹具中预期执行一次。
3. **按用途计数**。记录读取、会话／视图保存、草稿 changes、release、prepare、confirm／执行的请求与标识。单纯材质展示、悬停、滚动不得产生业务写入。银行卡真实限额改动后的 blur、聊天中的收益期间／走势窗口写回、接管 release 均可能合法。断言操作前后的差值、所选对象和任务 ID。重试核对原消息、回执和版本，不用「全部请求数为零」代替资金安全断言。用同一 request 的多图、迟到的 GET 与流事件重叠验证状态不会倒退；若基线复现则单列给用户，不在改材质时顺手改后端。
4. **构建与回归**。在 `frontend` 运行 `npm run build`。从根目录运行 `node tests/browser/workspace_confirmation_layout.mjs`、`node tests/browser/nova_feedback_examples.mjs`、`node tests/browser/login_orb_transition.mjs`，按脚本提供本机的 `PORTFOLIO_PLAYWRIGHT_MODULE`、`PORTFOLIO_BROWSER_EXE`、`WORKSPACE_TEST_URL`。资产／卡刷新涉及测试页，`card_refresh_regression.mjs` 需指向能提供 `/tests/cardRefreshHarness.html` 的前端服务。`home_workspace_transition_check.js` 是给已认证独立实例的 Playwright run-code，不能当 Node 脚本或在业务账本上直接运行。账单、理财按改动追加仓库现有回归；`wealth_joint_check.mjs`、`wealth_real_paper_*.mjs` 先核对其固定端口和隔离数据。若涉及共享任务呈现或请求触发，追加对应的 `test_nova_task_graph.py`、`test_nova_cards_subscriptions.py`、`test_nova_wealth_form.py` 等隔离回归。遇到脚本依赖不满足，报告具体覆盖缺口。
5. **服务交付**。仅在实施改动影响运行应用、验证已通过且 Compose 正在运行时，从运行容器标签核对项目、工作目录及实际配置文件列表；读取实际 `DATABASE_URL` 时只核对并报告库名 `banking_agent`。按标签顺序沿用所有覆盖文件，从项目根目录执行 `docker compose [实际 -f 参数] up -d --build --wait --wait-timeout 300 backend frontend`（方括号是说明）。核实两服务健康，打开实际运行入口抽查两个材质试点和原任务接管。报告改动文件、构建与测试、夹具与运行服务各自覆盖的路径、前后图或录屏、实测不足；文档评估本身无需重建。

**收尾问题**：一张含收款人和金额的卡片滚过 NOVA 输入栏时，文字和操作是否清楚？用户随即接管，能否在工作台直接认出、修改并只提交这笔业务一次？还要让同卡两项设置和带数量的原赎回任务通过相同检查，才算覆盖合并后的实现。

### 参考资料的取舍

设计依据采用 Apple 材质、布局、动效、排版及图表指南和微软 Web 控件语义。Fluent 2 用于核对表面层次和操作状态；WinUI Gallery 用于比较同一控件各状态；UI UX Pro Max 只作一致性检查参考。项目保留本地依赖和已有 NOVA 品牌。[Fluent 2](https://fluent2.microsoft.design/) · [WinUI Gallery](https://github.com/microsoft/WinUI-Gallery) · [UI UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill/blob/main/README.zh.md)

当前交付为中文桌面 Web。新增局部样式可沿用逻辑方向属性，RTL 与移动原生套件不构成本轮页面改造。三份 Figma 社区文件未取得可核实的组件内容；知乎返回 403，掘金仅返回等待页。本文的具体样式参数属于 NOVA 的设计取舍。[Apple RTL](https://developer.apple.com/design/human-interface-guidelines/right-to-left) · [Fluent 官方设计资源](https://fluent2.microsoft.design/get-started/design)
