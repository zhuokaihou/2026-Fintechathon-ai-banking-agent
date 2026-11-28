# 第三方声明

NOVA 的后端、前端与本地语音服务分别维护依赖。Python 后端的基础依赖、对话护栏、市场数据和知识检索各有清单。前端与语音服务按各自的锁文件安装。

- 后端：[基础依赖](backend/requirements.txt)、[对话护栏](backend/requirements-guardrails.txt)、[市场数据](backend/requirements-market.txt)、[知识检索](backend/requirements-knowledge.txt)
- 前端：[依赖清单](frontend/package.json)、[npm 锁文件](frontend/package-lock.json)
- 本地语音识别：[镜像构建](services/sensevoice/Dockerfile)、[依赖锁文件](services/sensevoice/requirements.lock)

| 组件／服务 | 固定版本 / 使用 | 许可与来源 |
|---|---|---|
| NeMo Guardrails | `0.25.0`，在 NOVA 对话入口运行请求范围检查 | Apache-2.0。[发行版本与许可](https://pypi.org/project/nemoguardrails/0.25.0/) |
| pypinyin | `>=0.53.0`，转账卡按读音查找联系人候选 | [项目许可](https://github.com/mozillazg/python-pinyin/blob/master/LICENSE.txt) |
| AKShare | 1.19.1，可选市场数据适配 | MIT；https://github.com/akfamily/akshare ，发行LICENSE需随再分发保留 |
| SenseVoice代码 | 固定提交 `586bbdb2b052f4fe19322581825228b6810a9fb3`，本地CPU语音识别实现 | [官方代码及该版本MIT许可](https://github.com/QwenAudio/SenseVoice/blob/586bbdb2b052f4fe19322581825228b6810a9fb3/LICENSE)。仓库保存[上游许可原文](services/sensevoice/UPSTREAM_LICENSE.txt) |
| SenseVoiceSmall模型 | `FunAudioLLM/SenseVoiceSmall`，固定版本 `3847d57b6bdf2dd8875cb1508d2af43d80a16bf7` | [该版本模型卡](https://huggingface.co/FunAudioLLM/SenseVoiceSmall/blob/3847d57b6bdf2dd8875cb1508d2af43d80a16bf7/README.md)标注独立[模型许可](https://github.com/modelscope/FunASR/blob/main/MODEL_LICENSE)。语音服务首次运行时下载权重 |
| llama-index-core | 0.14.25，可选TextNode；默认不启用embedding | MIT；https://github.com/run-llama/llama_index |
| DeepSeek兼容API | 模型名按部署配置，用于自然语言理解、任务规划及知识解释 | [服务来源](https://www.deepseek.com/)。使用部署方配置的模型与 API 密钥 |
| 阿里云百炼 Qwen-TTS | 回复朗读通过后端调用北京地域的 `qwen3-tts-flash-realtime`（WebSocket 流式音频）或 `qwen3-tts-flash`（HTTP 音频）。后端使用 `DASHSCOPE_API_KEY`，提交待朗读的回复文本 | 托管 API 服务。[百炼语音合成文档](https://help.aliyun.com/zh/model-studio/tts-model/) · [本项目语音接口](backend/app/routers/voice.py) |
| react-markdown | 10.1.0，NOVA回答Markdown渲染 | MIT；https://github.com/remarkjs/react-markdown |
| remark-gfm | 4.0.1，NOVA回答表格与列表支持 | MIT；https://github.com/remarkjs/remark-gfm |
| ECharts、echarts-for-react | ECharts 6.1.0 绘制消费占比、现金流趋势与产品净值图表，echarts-for-react 3.0.6 将图表挂载到 React 组件 | ECharts 使用 Apache-2.0，echarts-for-react 使用 MIT。[前端依赖锁文件](frontend/package-lock.json) |

## 基础框架与运行组件

下表列出应用框架、数据库与部署组件。各组件的发行包附有对应版本的许可文件。

| 组件 | 实际用途 | 官方来源／许可入口 |
|---|---|---|
| React、React DOM | 挂载和渲染Web应用与交互组件 | [React](https://github.com/react/react)、[许可](https://github.com/react/react/blob/main/LICENSE) |
| TypeScript、Vite | 类型检查、前端开发和构建 | [TypeScript](https://github.com/microsoft/TypeScript)、[Vite](https://github.com/vitejs/vite)；见各项目LICENSE |
| FastAPI、Pydantic、Uvicorn | HTTP接口、结构化数据校验、ASGI服务 | [FastAPI](https://github.com/fastapi/fastapi)、[Pydantic](https://github.com/pydantic/pydantic)、[Uvicorn](https://github.com/encode/uvicorn)；见各项目LICENSE |
| PostgreSQL、SQLAlchemy、asyncpg | 正式Compose数据库与异步访问 | [PostgreSQL许可](https://www.postgresql.org/about/licence/)、[SQLAlchemy](https://github.com/sqlalchemy/sqlalchemy)、[asyncpg](https://github.com/MagicStack/asyncpg) |
| Axios、HTTPX | 前端请求和后端HTTP客户端 | [Axios](https://github.com/axios/axios)、[HTTPX](https://github.com/encode/httpx)；见各项目LICENSE |
| Docker Compose、Nginx | 服务编排、静态页面和同源代理 | [Compose](https://github.com/docker/compose)、[Nginx](https://nginx.org/)，发行包及镜像内许可分别适用 |

## 安全评测工具与数据集

安全评测使用 Promptfoo、garak，以及 C-DNA、CNFinBench MT_Cog 和 FinSafetyBench 的公开题目。仓库还按 AgentDojo Banking 的风险维度组织了对应测试。工具版本、样本范围和数据来源见[安全自评报告第 4.1 节](安全自评报告.md#41-公开红队工具与公开数据集)。

## 基金资料与模拟业务数据

固定基金池及其分类见[基金清单](config/wealth/compact_pool.json)，模拟银行产品见[产品定义](config/wealth/portfolio_bank_supplement.json)。公开行情通过 AKShare 的东方财富接口取得，经济指标定义参考国家统计局、中国人民银行发布的资料。源站、字段和用途见[理财数据来源](docs/wealth/data_sources.md)与[知识资料说明](docs/wealth/knowledge.md)。演示账户的消费、退款和转账使用项目生成的[模拟账单数据](docs/setup/bill_demo_history.md)。

分发源码及组件时保留相应发行包的 LICENSE 和 NOTICE。基金资料与行情的使用、分发按各数据来源的条件办理。
