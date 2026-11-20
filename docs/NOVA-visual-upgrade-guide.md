# 给 GPT-6.2 Sol High 的 NOVA 桌面端视觉与体验升级指南

本稿基于 `codex/graph-agent-integration` 中的合并提交 `431a1a1` 及其验证修订。等用户确认启动后，在该集成分支实施。优先提升 NOVA 的空间层次和工作台的数据可读性。沿用现有中文、紫青品牌色、桌面门槛、场景导航与业务流程。

## 一、以合并后的业务链路为基线

| 入口 | 现有实现与实施边界 |
| --- | --- |
| 任务图 | `backend/app/services/ai/graph_runner.py` 按服务端计划执行。`NovaChat.tsx` 按助手消息的 `request_id` 将本轮一张或多张图交给 `NovaTaskGraph.tsx`。保留 `.nova-task-graph` 原生展开、横向滚动、节点详情以及真实状态。历史完成图在人类界面可查询，模型上下文只保留简要索引。 |
| 银行卡 | `NovaCardOperationCard.tsx` 按服务端返回的视图展示选卡、虚拟卡与综合操作。`CardManagement/index.tsx` 在人工接管时复用原任务卡，进入目标银行卡行。用排版区分当前设置、待办修改、银行预览和本人核对。保留全部设置、次序、版本、操作 ID 和 `allowed_actions`。 |
| 理财 | `NovaWealthCard.tsx` 持有任务和版本。共享的 `Wealth/StructuredActionPanel.tsx` 通过 `serverForm`、`redeemForm`、`displayForm` 读取及更新服务端卡片。工作台独立办理沿用自己的入口。保留原产品、份额、持仓、订单引用、回退确认和版本冲突恢复。收益期间和产品详情观察窗口在聊天卡中可写回服务端。 |
| 人工接管 | `NovaTaskPresentation.tsx` 按现有释放回执和草稿恢复流程进入工作台。用真实二级菜单和挂载后的目标定位验证。接管后原聊天卡留摘要及返回入口。展开、折叠和视觉转场保持表单挂载、已输入字段和最后焦点。 |

视觉升级以样式为主。卡片装饰层保持无交互，避免点击装饰时造成限额字段失焦写入。业务状态、重试身份和请求触发条件沿用服务端和现有客户端判断。

## 二、先做两个材质试点

**悬浮输入栏。** 在 `frontend/src/homeWorkspace.css` 中以 `.home-workspace .agent-panel.has-conversation .agent-compose` 为主，给白色表单外壳增加乳白底、局部背景模糊、左上细亮边和短阴影。保留输入内容、麦克风、发送的鲜明前景色。`.nova-composer-area` 继续负责定位及测量，在 `NovaChat.tsx` 保留 `ResizeObserver` 和 `.agent-body` 底部留白。空对话继续显示示例，有内容后的输入在悬浮层。滚过输入栏下方的文字只留模糊色块，滚到底能操作最后一条消息和末尾按钮。

**历史面板。** 给 `#nova-history.nova-conversation-nav` 应用高不透明度的 Acrylic 风格。只处理展开面板，沿用 `<nav>`、会话按钮和独立删除入口。测两种挂载路径，包括 `headerControls` 存在时的 portal 和面板内部。补齐键盘 Escape 关闭和触发按钮焦点归还。业务确认弹窗优先处理自己的 Escape。当前项、长会话名、悬停、删除焦点、禁用和选中再悬停均需清楚。

两处先提供实色基线，通过 `@supports` 增强。强制颜色模式使用系统色和可见边框，减少动态效果沿用现有设置。在业务浅色卡片、较深色块和密集文字上分别检查。普通文字目标 4.5:1，关键图标和焦点目标 3:1。出现可辨认重影或滚动卡顿时，提高底色不透明度、缩小模糊范围。材质受用途约束。可见玻璃用于浮动控件，云母的柔和底色用于长期背景，Acrylic 用于临时浮层。

## 三、两个试点通过后同步其余视觉

- **顶栏和背景**沿用紫青渐变，以现有光球的左上高光统一受光方向。顶栏比输入栏更轻，沿用 `--nova-panel-transition` 和淡入淡出。连点及中途反向时，工作台在面板真正覆盖前可见，标题完整且只出现一份。
- **任务卡和弹窗**保持实色阅读面。共享 `.nova-task-surface > .nova-task-body` 管理边界和留白，以标题、分组间距和局部分隔线组织对象、金额、状态和操作。保留 `Modal` 的关闭及焦点管理、`HelpTooltip` 的短提示和 `ExplanationPopover` 的点击说明。菜单、说明浮层和模态弹窗各按层级使用一致阴影。
- **下拉和分段选择**。统一原生 `<select>` 的关闭态边框、留白、箭头区、键盘焦点、错误和禁用状态。核对长账户名、尾号、余额、风险问卷及目标产品匹配方式。保留原生选项列表和现有单选、分段、多选、联系人与产品选择交互。将个别字段改换交互类型前，按用户要求单独确认。
- **金额与图表**。资产、账单、理财、转账核对的同类数值沿用等宽数字和列对齐。首页总资产卡沿用深色。账单现金流突出基准和假设，历史参考用更轻的线色与线型。保留实色绘图区、单位、提示、图例和下钻。产品详情切换观察窗口时保持「近一年夏普比率」标签和口径。
- **其余工作台与商户端**使用原布局和场景色，核对共用控件的焦点、对比度和遮挡。刷新同一账号的数据继续保留旧内容与尺寸，首次失败明确反馈。工作台宽度、桌面门槛、账号隔离和登录光球纳入回归。

## 四、按实际入口验证

1. 在同一集成版本、尺寸与夹具状态保存前后截图。至少覆盖 1280、1600、2560 像素桌面宽度、窄侧栏和展开态。重点对照转账卡滚过输入栏、历史面板、银行卡接管。桌面门槛以下只验证已有白屏提示。
2. 在隔离数据从 NOVA 选人填金额，依次切换宽度、打开历史、折叠任务，人工接管后查看原对象和金额。修改后进入核对，停在本人确认之前。统计读取、草稿保存、核对与执行请求。纯视觉动作不得新增业务写入。
3. 银行卡试多项设置并保留原关联。理财试带选中产品的推荐和带份额的赎回。模拟过期版本、失败重试、同一业务恢复和确认前返回，核对使用原编号。按真实业务输入导致的失焦同步单独计数。打开图节点只查看，已结束图可回看但无法从视觉控件触发续跑。增加延迟 GET 与流事件交叠的验证，记录是否看到图状态回退；若复现，单独处理数据时序。
4. 跑生产构建和现有 `workspace_confirmation_layout.mjs`、`nova_feedback_examples.mjs`、`login_orb_transition.mjs`，按实际变更加相关回归。旧脚本 `home_workspace_transition_check.js` 依赖已认证实例，优先采用拦截所有 API 的工作台回归中双向展开测试。使用隔离数据模拟删除、交易确认、退款、扣费或赎回。
5. 按仓库约定验证运行服务。核对实际运行的 Compose 文件标签与覆盖配置，仅报告数据库名 `banking_agent`。沿用配置构建，等 backend 和 frontend 健康后抽查。报告实际测试结果和未验证项。

参考 [Apple Materials](https://developer.apple.com/design/human-interface-guidelines/materials)、[Microsoft Mica](https://learn.microsoft.com/zh-cn/windows/apps/design/style/mica)、[Microsoft Acrylic](https://learn.microsoft.com/en-us/windows/apps/design/style/acrylic)、[Fluent Web Dropdown](https://fluent2.microsoft.design/components/web/react/core/dropdown/usage)、[Fluent Responsible AI](https://fluent2.microsoft.design/responsible-AI)。
