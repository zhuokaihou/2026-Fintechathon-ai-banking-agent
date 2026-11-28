# 固定基金池与旧 PostgreSQL 升级

## 当前范围

固定基金池收录 806 只基金，其中债券类 242 只、混合类 501 只、权益类 63 只。产品目录另含 19 个模拟银行产品定义。基金代码和分类见[固定基金清单](../../config/wealth/compact_pool.json)。

## 升级步骤

1. 更新源码，保留原部署的 `.env`、数据库卷和 Compose 覆盖配置。在仓库根目录运行 `start_bank.cmd`（Windows）或 `bash scripts/start_bank.sh`（Linux、macOS）。
2. 后端在改表前按基金池版本和数据库连接标识检查备份。首次为该组合升级时，PostgreSQL 使用 `pg_dump`，文件保存在 `.deps/upgrade_backups/<pool-version>-<connection-id>.dump`。已有 SQLite 文件通过 SQLite backup API 备份为同目录的 `.db`。同一组合再次启动时复用已有备份。
3. 后端校验并安装 `data/wealth/wealth-compact-806-v1.zip`。退役资料保存在 `.deps/upgrade_backups/retired_material/`。目录升级补齐产品、净值及规则，为已有有效借记账户绑定理财资料。
4. 启动器显示 `Ready` 后，用原账号登录，核对账户余额、卡片和理财持仓。在服务健康页确认 `portfolio_ready` 为 `true`。[部署说明](deployment.md)

Compose 默认启用 `WEALTH_CATALOG_AUTO_UPGRADE=true`。本机直接运行后端时需配置此开关，并安装与数据库兼容的备份工具。

Compose 模板默认设置 `BANK_LOCAL_TEST_MODE=true` 并放开两项问卷次数限制。在该模式下，可分别用 `WEALTH_TEST_DISABLE_ASSESSMENT_DAILY_LIMIT` 和 `WEALTH_TEST_DISABLE_ASSESSMENT_YEAR_LIMIT` 控制是否放开问卷次数。两项均为 `false` 时，每人按北京时间每个自然日最多提交 2 次评估，滚动 365 天内最多提交 8 次。

## 账务保护

- 目录升级在同一事务中校验受保护的既有业务数据。已有成交关联原产品版本，旧预览按新版本重新生成。
- 池外基金若关联既有持仓或成交，升级会报告相关代码并回滚目录事务。可按报告核对该库需要保留的产品。没有账务关联的池外基金从活动目录与配套资料中清理。
- 数据库备份、资料完整性或版本校验失败时，按后端日志核对连接、备份工具及资料包，再重新启动。

## 恢复与验证

停止前后端并保留原数据库卷、备份和日志。需要恢复时，将 PostgreSQL 备份用兼容版本的 `pg_restore` 还原到独立数据库，或从 SQLite 的完整 `.db` 副本启动。核对账户、余额、持仓和流水后再切换连接。旧 PostgreSQL 账本副本的升级与重复执行结果见[固定基金池升级验证](../validation/wealth_compact_upgrade_20261017.md)。
