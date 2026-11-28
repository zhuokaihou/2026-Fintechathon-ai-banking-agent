# 当前源码部署说明

本项目是比赛模拟银行。资金、交易、商户与短信通道均为模拟；公开基金资料和NAV另有来源及日期。体验入口为 `http://localhost:3000/`。

第 1 至 4 节说明如何使用 Docker Compose 启动和维护服务。直接安装 PostgreSQL、Python、Node.js 和语音服务的步骤见[本机部署](#5-本机部署)。

## 1. 准备源码与配置

**Windows／macOS 使用者安装并启动 Docker Desktop 即可，无需另装 Compose、Python、Node.js 或 PostgreSQL。** Linux 可使用 Docker Engine 配合 Compose v2。请按 [Docker 官方安装说明](https://docs.docker.com/get-started/get-docker/)完成对应系统的运行环境准备；Windows 采用 WSL 2 后端时，需满足其虚拟化及 WSL 2 要求。使用源码 ZIP 无需安装 Git。首次构建需联网，完整 AI 功能另需有效的 DeepSeek API Key。

源码须包含 `backend/`、`frontend/`、`config/`、`scripts/`、`services/sensevoice/`、`tests/fixtures/wealth_portfolio_contract_v1/`、`data/wealth/wealth-compact-806-v1.zip`、`docker-compose.yml`、`.env.example`。默认启动包含SenseVoice CPU语音服务，首次需下载模型，详见 [语音部署](voice_input.md)。

在源码根目录首次复制 `.env.example` 为 `.env`。已有部署沿用原 `.env`、加密密钥和数据库卷。密钥和账本保存在部署环境中。

进入包含 `docker-compose.yml` 的目录，检查 Docker 和 Compose 是否就绪。

```text
docker --version
docker compose version
docker info
```

三条命令应正常返回。Windows 使用 Docker Desktop 的 Linux 容器模式。找不到 docker 命令时，安装后重新打开终端；连接守护进程失败时，先启动 Docker。

Windows PowerShell首次准备配置：

```powershell
if (!(Test-Path -LiteralPath '.env')) { Copy-Item -LiteralPath '.env.example' -Destination '.env' }
notepad .env
```

Linux／macOS终端首次准备配置：

```bash
test -f .env || cp .env.example .env
nano .env
```

用文本编辑器打开配置文件，填写下列两项密钥，其余配置可沿用模板。

```dotenv
LLM_MODE=auto
LLM_API_KEY=替换为你可用的DeepSeek密钥
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-flash
INTERNAL_BANK_TOKEN=替换为至少32字符的独立内部随机密钥
```

内部密钥可在PowerShell执行 `[guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')`，或在有OpenSSL的终端执行 `openssl rand -hex 32` 生成，再将输出填入 `INTERNAL_BANK_TOKEN`。DeepSeek 服务密钥单独填入 `LLM_API_KEY`。保存时核对完整文件名为 `.env`。

`LLM_MODEL` 使用当前服务预设，实际可用模型与权限须与服务商账户匹配；有需要按 [模型配置说明](model_configuration.md) 修改。完整体验NOVA自然语言理解、问答和任务规划需要可用DeepSeek API及到服务地址的网络。账户、卡片等工作台可从左侧导航直接进入。模型请求中断后，从原任务和操作记录核对办理结果。

Compose 默认启用 NOVA 对话入口的业务范围检查（`NOVA_SCOPE_GUARD_ENABLED=true`）。后端镜像按 [护栏依赖清单](../../backend/requirements-guardrails.txt) 安装 NeMo Guardrails 0.25.0。

语音输入使用本地 SenseVoice。要朗读回复，在后端使用的 `.env` 中取消 `DASHSCOPE_API_KEY` 一行的注释，填入可调用华北 2（北京）语音合成服务的阿里云百炼密钥。保存后重新执行启动器。使用原生部署时将同一项填入第 5 节的 `.env.native`，重启后端。

JWT／知识签名密钥留空时由服务端在受保护的持久目录生成；多实例需配置一致的强密钥。默认短信发送到本地模拟收件箱，点“查看模拟短信”可读取本次操作的验证码。数据库统一使用 PostgreSQL `banking_agent`。容器通过 Compose 网络访问 `postgres:5432`，宿主机上的数据库工具使用 `127.0.0.1:5432`。沿用旧覆盖文件时，核对最终端口绑定与数据库卷。

## 2. 启动

Windows 可双击源码根目录的 `start_bank.cmd`，或在该目录的 PowerShell 中运行 `.\start_bank.cmd`。也可以直接运行启动脚本。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/start_bank.ps1
```

Linux／macOS执行 `bash scripts/start_bank.sh`。启动器复用本机 `.deps/bank-runtime.override.yml`（若存在），构建前后端和 SenseVoice 语音服务并等待银行服务健康。后端启动时校验并安装固定资料。语音模型有独立的下载／加载就绪状态，需按下文单独确认。源码压缩包没有Git元数据时启动器使用 `source-archive` 标识。固定资料与升级说明见 [安装与旧库保护](wealth_compact_upgrade.md)。

首次构建会下载镜像和依赖。只启动银行服务时，可用下面的参数跳过语音构建。

```powershell
# Windows PowerShell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/start_bank.ps1 -SkipVoice
```

```bash
# Linux / macOS
bash scripts/start_bank.sh --skip-voice
```

需要启用语音时，用默认参数重新运行启动器。

更新源码或 `.env` 后重新执行启动器，以重建镜像并加载配置。手动运行 Compose 时，按现有容器的 `com.docker.compose.project.config_files` 标签沿用全部配置文件，连接原账本。

## 3. 确认启动结果并体验

1. 等启动器输出 `Ready: http://localhost:3000`。打开 [服务健康页](http://localhost:3000/health)，核对 `status` 为 `ok`、`portfolio_ready` 为 `true`，在 Git 工作目录运行 `git rev-parse --short HEAD`，与 `source_revision` 的提交号核对。构建时已跟踪文件含本地修改会附加 `-dirty`，源码压缩包显示 `source-archive`。
2. 用电脑浏览器打开 [NOVA 首页](http://localhost:3000/)，窗口至少为 1101 × 600 像素。全新种子库可展开“演示账号帮助”，点“填入演示账号”，再点“登录 NOVA”。张三的演示账号为 `13800000001 / password123`。已有账本使用原账号。
3. 在概览页选择“查看我的账户与卡片”。收到回复后，打开卡片工作台，对照本人卡片尾号和状态。这一步检查模型连接和银行查询。

按需检查语音功能，首次使用时允许浏览器访问麦克风。

| 功能 | 操作与就绪表现 |
|---|---|
| 录音转文字 | SenseVoice 首次启动会下载模型。打开 [SenseVoice 健康页](http://127.0.0.1:50000/health)，等 `ready` 为 `true`。在文字输入框旁点麦克风，说“查看我的账户余额”，再点一次结束。转写结果进入输入框，可以编辑后发送。 |
| 按住说话 | 点“开启语音模式”，按住麦克风说“查看我的卡片”，松开后查看本轮发送的文字与查询回复。也可按住并松开空格键。 |
| 回复朗读 | 填好百炼密钥后，在一条已生成的 NOVA 回复下点“朗读回复”，听到语音后可点“停止朗读”。 |

麦克风权限、模型下载与本地录音服务的排障步骤见 [语音说明](voice_input.md)。完整操作步骤见 [测试用例](../testing/test_cases.md)。

## 4. 常见问题与停止

| 现象 | 处理 |
|---|---|
| Docker不可用或3000／8000端口冲突 | 启动Docker，检查端口与Compose状态，不停止不相关进程 |
| 模型未启用 | 核对后端的 `LLM_API_KEY` 已填入服务商密钥、`LLM_MODE=auto`。保存后重新运行启动器 |
| 密钥认证、额度或网络错误 | 核对服务商账户、接口地址、模型权限和网络；不在日志或截图中暴露Key |
| 文字可用，录音提示初始化中 | 查看 SenseVoice 健康页和服务日志，等模型就绪后点“重试语音”。远程使用麦克风需 HTTPS。 |
| 可以转写，回复朗读提示服务未配置或暂不可用 | 核对后端读取的 `DASHSCOPE_API_KEY`、百炼北京地域模型权限及后端到百炼的网络，重新加载配置后再点“朗读回复”。 |
| 理财资料未就绪 | 查看backend启动日志和固定资料包完整性，沿用升级及备份指引，不删除卷 |
| 验证码错误或安全锁定 | 按页面要求使用当前操作的有效验证码。处于锁定状态时，按页面显示的解锁时间重试 |
| 请求中断或结果未知 | 按原操作编号查任务、流水和操作记录，核实是否已记账 |

全新部署且没有本机覆盖文件时，可在根目录排查及停止：

```text
docker compose -f docker-compose.yml ps
docker compose -f docker-compose.yml logs --tail 100 backend frontend
docker compose -f docker-compose.yml stop
```

若存在 `.deps/bank-runtime.override.yml`，每条命令均在 `-f docker-compose.yml` 后增加 `-f .deps/bank-runtime.override.yml`。既有运行环境若使用其他配置，先查容器 `com.docker.compose.project.config_files` 标签，沿用其全部配置。日志对外分享前先遮盖密钥和个人资料。

重新启动仍使用第2节启动器。停止服务时保留 PostgreSQL 数据卷、持久密钥、固定资料和升级备份。日常体验服务、独立开发预览和隔离测试环境应分开。逐步体验见 [评委操作用例](../testing/test_cases.md)，代码测试命令见 [开发者测试索引](../testing/automated_tests.md)。


## 5. 本机部署

在本机安装 PostgreSQL，并在独立终端分别运行 Python 后端、Vite 前端和 SenseVoice 服务。后端使用与 Compose 部署相同的固定理财资料包。

### 5.1 环境与数据库

与仓库镜像一致的本机版本组合为 Python 3.11、Node.js 22 和 PostgreSQL 15。安装 npm 和 PostgreSQL 客户端工具；本地语音另需 Git、FFmpeg 和 libsndfile（Windows 上可由 soundfile 提供相应库）。确认 `python --version`、`node --version`、`npm --version`、`psql --version`、`pg_dump --version` 和 `ffmpeg -version`可运行。Python安装须包含venv。Linux若依赖编译报错，安装系统编译工具及对应开发头文件。

PostgreSQL服务启动后，在管理员终端执行（用户名及口令可自定，并与配置保持一致）：

```text
createuser -U postgres -P bankuser
createdb -U postgres -O bankuser banking_agent
```

输入管理员认证及新用户口令。已有用户／数据库时跳过创建，先核对归属与备份，勿删除或重置已有账本。`pg_dump`须在后端进程PATH中且支持该服务端版本，资料升级会先执行受保护备份。

### 5.2 独立配置

从仓库根目录复制 `.env.example` 为 `.env.native`，使用编辑器修改；保留既有 `.env`。Windows使用 `Copy-Item .env.example .env.native`，Linux／macOS使用 `cp .env.example .env.native`，仅在目标文件不存在时执行。关键配置如下，口令特殊字符须按数据库URL规则编码：

```dotenv
DATABASE_URL=postgresql+asyncpg://bankuser:替换为数据库口令@127.0.0.1:5432/banking_agent
LLM_MODE=auto
LLM_API_KEY=替换为有效DeepSeek密钥
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-flash
INTERNAL_BANK_TOKEN=替换为至少32字符的独立随机密钥
BANK_API_BASE_URL=http://127.0.0.1:8000
WEALTH_CATALOG_AUTO_UPGRADE=true
SENSEVOICE_URL=http://127.0.0.1:50000
NOVA_SCOPE_GUARD_ENABLED=true
```

密钥生成、模型配置及可选的回复朗读密钥见第 1 节。`.env.native`包含私人凭据，只保留本机，不纳入源码提交或压缩包。现有账本须沿用原强密钥及安全目录。

### 5.3 后端（终端一，仓库根目录）

```text
python -m venv .venv-native
```

Windows PowerShell：

```powershell
.\.venv-native\Scripts\python.exe -m pip install -r backend/requirements.txt -r backend/requirements-market.txt -r backend/requirements-guardrails.txt
.\.venv-native\Scripts\python.exe -m uvicorn backend.app.main:app --env-file .env.native --host 127.0.0.1 --port 8000
```

Linux／macOS：

```bash
.venv-native/bin/python -m pip install -r backend/requirements.txt -r backend/requirements-market.txt -r backend/requirements-guardrails.txt
.venv-native/bin/python -m uvicorn backend.app.main:app --env-file .env.native --host 127.0.0.1 --port 8000
```

保持终端运行。后端启动流程负责数据库建表、演示种子、固定资料校验安装与目录升级，使用源码包中的 `data/wealth/wealth-compact-806-v1.zip`，并在 `.deps/`保存资料与升级备份。初始化失败时先读错误日志；已有库升级保护失败应停止排查，不通过删除数据绕过。

### 5.4 前端（终端二）

```text
cd frontend
npm ci
npm run dev -- --host 127.0.0.1
```

打开 `http://localhost:3000/`。Vite已将API与健康检查代理到本机8000端口；本方案使用本地开发服务器提供体验。3000或8000被Docker服务占用时，先停止本项目对应服务，勿停止无关进程，也不要同时运行两套连接同一账本的后端。

### 5.5 SenseVoice（终端三，仓库根目录）

使用独立虚拟环境隔离语音依赖，固定源码版本与Docker一致：

```text
git clone https://github.com/QwenAudio/SenseVoice.git .deps/sensevoice-source
git -C .deps/sensevoice-source checkout 586bbdb2b052f4fe19322581825228b6810a9fb3
python -m venv .venv-voice
```

已有目录时先核对版本，勿覆盖私人文件。Windows PowerShell：

```powershell
.\.venv-voice\Scripts\python.exe -m pip install torch==2.11.0 torchaudio==2.11.0 --index-url https://download.pytorch.org/whl/cpu
.\.venv-voice\Scripts\python.exe -m pip install -r services/sensevoice/requirements.txt
$env:OMP_NUM_THREADS='2'
$env:MKL_NUM_THREADS='2'
.\.venv-voice\Scripts\python.exe -m uvicorn services.sensevoice.server:app --app-dir .deps/sensevoice-source --host 127.0.0.1 --port 50000 --no-access-log
```

Linux／macOS：

```bash
.venv-voice/bin/python -m pip install torch==2.11.0 torchaudio==2.11.0 --index-url https://download.pytorch.org/whl/cpu
.venv-voice/bin/python -m pip install -r services/sensevoice/requirements.txt
OMP_NUM_THREADS=2 MKL_NUM_THREADS=2 .venv-voice/bin/python -m uvicorn services.sensevoice.server:app --app-dir .deps/sensevoice-source --host 127.0.0.1 --port 50000 --no-access-log
```

该CPU依赖组合与当前镜像一致；未提供相应wheel的操作系统／CPU架构须另行适配和验证。首次下载固定版本模型需网络。`http://127.0.0.1:50000/health`返回 `ready=true` 后，在NOVA中允许麦克风权限并检查录音转写。音频及模型许可说明见[语音输入说明](voice_input.md)。

### 5.6 验证、停止与更新

在 `http://localhost:3000/health` 核对 `status=ok` 和 `portfolio_ready=true`。直接运行后端且未设置 `SOURCE_REVISION` 时，`source_revision` 显示 `source-workspace`。按第 3 节登录并发起模型查询，再到 SenseVoice 健康页核对 `ready=true`、录制一段语音。[测试用例](../testing/test_cases.md)

停止时在三个服务终端分别按Ctrl+C；数据库由本机服务管理。更新代码后重启后端，依赖清单变化时重新安装对应环境；前端更新依赖后重新执行 `npm ci`。保留数据库、密钥、`.env.native`、资料及备份；虚拟环境、模型缓存和私人配置不随源码分发。
