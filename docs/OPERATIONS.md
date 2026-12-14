# 操作手册与交付说明

本文档覆盖本地启动、Docker Compose 交付、评估、备份恢复与故障演练。
详细完成范围见根目录 `PROGRESS.md`，实际错误与修复见 `ERROR_LOG.md`。

## 1. 架构与关键决策摘要

```text
React 工作台（nginx 静态托管）
        │ /v1、/health 反向代理（SSE 关闭缓冲）
        ▼
FastAPI API ── MySQL 任务队列 ── 独立 Worker（python -m app.worker_main）
        │          │                        │
        │          ├─ Redis：共享认证状态、租约与取消信号
        │          ├─ MinIO 兼容对象存储：Artifact 正文与 SHA-256 验收
        │          └─ OpenTelemetry Collector → Jaeger：完整 Span 链路与持久化查询
        │                    LangGraph：Router → Planner → 并行只读 DAG
        │                       → 资格校验 → 人工确认 interrupt → 预约 → 报告
        │                                   │
        └────── 同一租户 / 角色 / 审计 / 工具 Schema / 幂等 / Saga 补偿 ──────┘
LangGraph 检查点继续使用共享 SQLite 卷，与 MySQL 业务数据分开持久化。
```

关键决策：

- 模型只提交计划字段，Schema、角色、工具白名单、依赖、补偿由服务端强制校验。
- 业务事实与副作用由确定性系统确认：资格由规则计算，高风险写操作必须人工确认。
- 任务经 SQLite 或 MySQL 持久化队列分发，Worker 租约 + 心跳防止重复执行，Compose 使用 Redis 提供跨实例锁与取消通知，崩溃后按权威状态恢复。
- 预约创建后的下游失败触发 Saga 取消补偿；补偿失败保留原始错误并禁止直接重试。
- 检索先做租户 / ACL / 有效期过滤，再计算相关度；无有效证据拒答或转人工。
- 数值、Schema、权限用确定性评估；LLM-as-judge 仅用于可评审维度并抽样人工校准。

数据契约：`backend/app/contracts.py`（PlanSpec/StepSpec）、`backend/app/schemas.py`（API）、
`backend/app/services/tools.py`（工具 JSON Schema）、`backend/app/models.py`（持久化模型）。

## 2. 本地启动

双击根目录 `启动开发环境.bat`，或分别启动：

```bat
cd backend
set AGENT_WORKER_MODE=external
.venv\Scripts\python -m uvicorn app.main:app --reload --port 8000
```

另开终端：

```bat
cd backend
.venv\Scripts\python -m app.worker_main
```

再启动前端：

```bat
cd frontend
npm run dev
```

访问 `http://127.0.0.1:5173`；健康检查 `http://127.0.0.1:8000/health`。

演示账号（仅本地演示，生产必须移除）：

- `operator` / `Demo123!`：租户 `tenant-a`，可执行完整售后。
- `viewer` / `Viewer123!`：租户 `tenant-a`，只读。
- `tenantb` / `TenantB123!`：租户 `tenant-b`，用于隔离验证（订单 `SO-2001`、九十天政策）。

演示订单：`SO-1001` 可退货、`SO-1002` 超期、`SO-1003` 运输中、`SO-9999` 不存在。

## 3. Docker Compose 交付

文件：`docker-compose.yml`、`backend/Dockerfile`、`frontend/Dockerfile`、`frontend/nginx.conf`、`deploy/otel-collector-config.yaml`、`deploy/jaeger-config.yaml`。

拓扑包含 `mysql`（业务数据）、`redis`（共享认证状态与 Worker 协调）、`minio`（S3 Artifact）、
`minio-init`（私有版本化 Bucket 初始化）、`migrate`（一次性 Alembic 迁移）、`api`（FastAPI，external 模式）、
可横向扩展的 `worker`、`otel-collector`（OTLP 接收与双路导出）、`jaeger`（v2 查询 UI 与 Badger 持久化）、一次性 `backup`（tools profile），以及 `web`。
上游 MinIO 社区镜像已停止公开分发，本地服务使用保持 MinIO API 和磁盘格式兼容的 `pgsty/silo`，客户端使用 `pgsty/mc`，均固定版本。
LangGraph 检查点通过 `agent-data` 卷共享；MySQL、Redis、MinIO、备份、Collector 文件导出和 Jaeger Badger 分别使用独立卷。
API/Worker 等待迁移、Redis 和 Bucket 初始化完成；Web 等待 API 健康。Worker 不指定固定 ID，可多实例运行。

> 验证状态：MySQL 8.4、Redis 7、MinIO 兼容对象存储、OpenTelemetry Collector 和 Jaeger v2 均已完成真实容器业务联调；结果见 `PROGRESS.md`。

```bash
export AGENT_JWT_SECRET="请替换为高随机性密钥"
export AGENT_MYSQL_ROOT_PASSWORD="请替换为数据库 root 口令"
export AGENT_MYSQL_PASSWORD="请替换为应用数据库口令"
export AGENT_MINIO_ROOT_PASSWORD="请替换为对象存储管理口令"
docker compose up --build -d --wait
curl http://127.0.0.1:8080/health
```

健康检查应显示 `database=mysql`、`auth_state=redis`、`worker.coordination=redis`、`artifact_storage=s3` 和 `telemetry.enabled=true`。
自定义数据库口令需要同时满足 MySQL 账号配置和连接 URL 的百分号编码规则；数据库、MinIO 和 JWT 默认口令仅供本地演示。
MinIO 与 Collector 只在 Compose 内网暴露；Jaeger UI 默认位于 `http://127.0.0.1:16686`，可用 `AGENT_JAEGER_PORT` 修改。本地 Jaeger 未配置认证，生产必须置于身份认证和访问控制之后。
生产应为应用配置独立的最小权限对象存储账号。使用 `docker compose up -d --scale worker=2` 可启动两个 Worker；`AGENT_WEB_PORT` 可修改 Web 宿主端口。

前端通过同源 `/v1` 访问 API（构建参数 `VITE_API_BASE_URL=""`），nginx 已关闭 SSE 代理缓冲。
停止：`docker compose down`；保留数据卷，删除需显式 `docker compose down -v`。

## 4. 测试与评估

```bat
cd backend
.venv\Scripts\python -m pytest -q
```

```bat
cd frontend
npm run build
npm run test:e2e
```

浏览器测试使用完全隔离的环境：独立 `backend/.e2e/` 数据库（每次运行生成唯一 `run-*` 目录）、
独立端口（API `8001`、前端 `5174`），不读写开发库 `agent.db`，也不占用开发端口 `8000/5173`。
历史 `run-*` 目录超过 1 小时会被尽力清理。演示订单签收时间相对播种时间生成，
若开发库使用日久导致 SO-1001 超过七天退货期，需刷新开发库订单日期或重新初始化。

Golden Set 评估（25 个任务样本，含提示注入、工具超时、Saga 补偿、人工接管、失败重试、Skill 禁用，以及 HTTP 权威验收、HTTP 500、无效远程回执和远程 Saga 场景）：

```bat
cd backend
.venv\Scripts\python -m app.evaluation --baseline
```

附加环节：`--retrieval`（7 个检索样本，越权召回须为 0）、`--loadtest`（混合负载 + 幂等压测）、
`--review`（确定性质量评审）、`--review-model`（真实模型评审，未配置时明确标记未评审）。

全部环节通过退出码为 0，否则为 1，可接入 CI 质量门禁。报告输出至 `backend/.evaluation/`。

## 4.1 CI 质量门禁

`.github/workflows/ci.yml` 定义四个任务：`backend`（pytest + Golden Set 全环节评估）、
`frontend`（TypeScript + 生产构建）、`e2e`（Playwright Chromium，失败上传 test-results）和
`compose`（完整拓扑构建、真实售后与对象下载、双后端 Span 查询、Jaeger 持久化、Collector 故障隔离，以及 MySQL/检查点/Artifact 一致恢复，失败输出容器日志）。
Playwright 的 API/Worker 启动命令已按平台选择 Python 路径，本地 Windows 与 CI Ubuntu 均可运行。
Compose 作业与本地共用 `backend/tests/compose_smoke.py`；该脚本已在真实环境通过，工作流 YAML 已校验。代码仓库为 `https://github.com/liangjingying/trycomorder_agent01`；[首次云端运行](https://github.com/liangjingying/trycomorder_agent01/actions/runs/49024344073)的 backend、frontend、e2e、compose 四个作业均已通过；[当前验证基线 `f7fed44`](https://github.com/liangjingying/trycomorder_agent01/actions/runs/49399581543) 也已通过全部四作业及真实一致恢复。

### 4.1.1 真实演示视频

在 `frontend` 目录执行 `npm run demo:record`。该命令使用与浏览器测试相同的独立数据库和端口，录制登录、订单查询、FAQ、售后确认、预约、Trace/审计及周报下载，生成 `visual-evidence/after-sales-demo.webm`，并验证下载正文。专用 `.recording.ts` 文件不会进入常规 16 项测试。

安装 FFmpeg 后可生成通用 H.264 MP4：

```bash
ffmpeg -y -i ../visual-evidence/after-sales-demo.webm -c:v libx264 -preset medium -crf 22 -pix_fmt yuv420p -movflags +faststart -an ../visual-evidence/after-sales-demo.mp4
```

当前视频为 19.8 秒、1440×900、25 fps，含步骤字幕且无配音。重新录制会更新 WebM，需要重新转换 MP4，并同步更新 `visual-evidence/visual-evidence.json` 中的校验和、时长与验证记录。

## 4.2 知识库运营

登录后通过顶部“知识库”进入。办公角色可新建文档和版本、读取 Markdown/文本文件、配置 ACL 与生效/失效时间、停用版本或启用历史版本完成回滚；只读角色只能查看 ACL 允许的文档并使用检索预览。

- `GET /v1/knowledge/documents`：列出本租户可见文档及当前状态。
- `POST /v1/knowledge/documents`：创建文档版本并建立检索分块；同文档同版本返回 409。
- `POST /v1/knowledge/documents/{id}/activation`：启用或停用指定版本；启用历史版本会停用同文档其他版本。
- `POST /v1/knowledge/search`：使用当前用户身份执行真实检索并返回版本、引用与来源。

同文档存在多个有效版本时只检索当前生效版本，定时版本到期后自动替换旧版本。创建、启停和回滚均写 `knowledge.*` 审计；不提供物理删除，以保留历史与证据血缘。

## 4.3 数据库迁移

业务数据库由 Alembic 管理，配置与版本位于 `backend/alembic.ini`、`backend/migrations/`。在 `backend` 目录执行：

```bat
.venv\Scripts\python -m app.migrate upgrade
.venv\Scripts\python -m app.migrate current
.venv\Scripts\python -m app.migrate check
```

- 本地 API 启动时自动升级 SQLite，已有无版本表会保留数据、登记固定基线后继续升级；独立 Worker 等待数据库就绪，默认最多 30 秒。
- MySQL 使用 `AGENT_DATABASE_URL=mysql+pymysql://用户:口令@主机:端口/数据库名`。部署时先停止 API 和 Worker，单独执行 `upgrade`，`check` 通过后再启动。非 SQLite 数据库版本不符时应用拒绝启动，不会隐式 `create_all`。
- 升级前按下一节创建备份。LangGraph 检查点数据库不在本次 Alembic 管理范围内，仍须与业务库分别备份。
- 已验证 SQLite 实际升级、MySQL 离线 DDL 渲染及 MySQL 8.4 容器的真实五轮迁移；Compose 的 `migrate` 服务会在 API/Worker 启动前完成升级和版本检查。第五轮 `d8f3a6c50b21` 增加可空 `tasks.trace_parent_span_id`，用于跨 API/Worker 的真实 OTel 父上下文；旧任务该字段保持 NULL。Worker 并发验收结果见 `PROGRESS.md`。

## 4.4 Artifact 对象存储

本地开发默认 `AGENT_ARTIFACT_STORAGE_PROVIDER=database`，周报正文继续存于业务数据库；Compose 默认 `s3`。可选模式：

- `filesystem`：通过 `AGENT_ARTIFACT_FILESYSTEM_ROOT` 设置 API 与 Worker 共享的可写目录。启动时执行写入检查，文件以临时文件原子替换；多进程部署必须挂载同一共享文件系统。
- `s3`：设置 `AGENT_ARTIFACT_S3_BUCKET`，可选 `AGENT_ARTIFACT_S3_REGION`、`AGENT_ARTIFACT_S3_ENDPOINT_URL`（MinIO 等兼容服务）和 `AGENT_ARTIFACT_S3_KEY_PREFIX`。使用 AWS 标准环境变量或凭据链提供密钥，不把密钥写入配置库或文档。启动时执行 `HeadBucket`。

外部模式数据库仅保存对象键、Content-Type、字节数和 SHA-256。预览、下载与 Verifier 会重新读取并校验对象；丢失、篡改或存储故障返回 503，不交付未验收正文。读取按产物记录的 provider 分派，切换配置不会破坏旧数据库产物。

`AGENT_ARTIFACT_STORAGE_TIMEOUT_SECONDS` 控制 S3 连接/读取超时。S3 写入使用确定性对象键，任务恢复不会不断产生新键；写失败不会提交元数据，售后预约仍按 Saga 补偿。

文件与 S3 单元闭环使用临时目录和内存替身；Compose 另已通过真实 MinIO 兼容服务的鉴权、私有版本化 Bucket、完整售后、对象下载、篡改/丢失 503、停机 Saga 补偿、对象备份恢复和重启持久化验证。生产对象存储高可用与异地容灾尚未验证。

真实停机联调还覆盖了报告工具超时后的迟到写入：报告事务在对象写入后、元数据提交前再次检查任务与 Worker 租约；若任务已失败或取消，则回滚元数据并删除未提交对象。对应可控阻塞回归位于 `backend/tests/test_artifact_storage.py`。

针对主动取消的补充实验表明，boto3 1.44.10 `Client.close()` 不会中止正在等待响应的 `put_object`，且共享客户端关闭会影响并发任务。因此 S3 目前依赖连接/读取超时、任务边界检查和上述迟到写入清理；强制中止需要独立的进程隔离或可取消传输设计及真实 MinIO 验收。

## 4.5 HTTP 业务适配器

默认 `AGENT_BUSINESS_ADAPTER=local`，继续使用演示订单和本地预约表。接入企业订单/售后服务时设置：

```text
AGENT_BUSINESS_ADAPTER=http
AGENT_BUSINESS_HTTP_BASE_URL=https://业务服务地址
AGENT_BUSINESS_HTTP_API_KEY=通过环境注入的访问令牌
AGENT_BUSINESS_HTTP_TIMEOUT_SECONDS=10
```

适配器在每个请求发送 `X-Tenant-ID`，配置密钥后发送 `Authorization: Bearer ...`。业务服务必须实现以下契约，响应不能包含额外字段：

- `GET /orders/{order_id}`：返回订单 ID、客户、产品、金额、状态和签收时间；不存在返回 404。
- `GET /return-appointments/{order_id}`：返回预约 ID、订单 ID、scheduled/cancelled 状态和重复阻止标记；不存在返回 404。
- `POST /return-appointments`：正文为 `order_id`、`reason`，要求 `Idempotency-Key: return:{order_id}`；同一订单重复请求必须返回原预约并标记 `duplicate_prevented=true`。
- `POST /return-appointments/{order_id}/cancel`：正文为 `reason`，要求 `Idempotency-Key: saga:return:{order_id}`；重复取消返回原取消结果。

退货资格仍在服务端根据订单事实和实际检索政策确定性计算，不接受远端直接给出 eligible。预约超时核查、Verifier 和 Saga 补偿均通过同一适配器读取权威状态；HTTP 模式不在本地预约表创建副本。跨订单回执、额外字段、非法状态和非 JSON 响应都会失败关闭。

`backend/tests/test_http_business_adapter.py` 使用有状态 `httpx.MockTransport` 验证完整确认/预约/报告和 Saga 路径、租户与认证头、幂等键、404/500、超时及无效回执。尚未连接真实企业业务服务，生产接入时必须重新验证其租户隔离、幂等和状态一致性。

## 4.6 OpenTelemetry Collector 与 Jaeger

本地开发默认关闭 OTLP；Compose 默认启用，API 与 Worker 分别以 `proposal-one-agent-api`、`proposal-one-agent-worker` 向 `http://otel-collector:4318/v1/traces` 批量导出。Collector 同时写入 JSONL 验收文件和 Jaeger v2 的 OTLP HTTP 端点。两个非 root 服务均由一次性初始化容器设置各自数据卷的 UID `10001` 权限。

`AGENT_OTEL_SAMPLING_RATIO` 控制 SDK 的确定性 Trace ID 比例采样，默认 `1.0` 全量导出，可配置为 `0.0` 至 `1.0`。同一 Trace ID 在 API 与 Worker 中得到一致决策；采样只影响外部 Span 导出，内部任务 Trace、事件和审计继续完整保留。启用遥测时 `/health` 公开 `sampler=trace_id_ratio` 和采样比例。

`AGENT_OTEL_EXPORTER_OTLP_HEADERS` 向 OTLP HTTP 导出器传递认证或租户请求头，格式为逗号分隔的唯一 `key=value` 项，值支持百分号编码，例如 `Authorization=Bearer%20<令牌>`。空值、重复名称、非法字段名及编码后的换行会在启动时拒绝。请求头不会出现在健康检查、Trace 属性或进度记录中；生产环境还须配置 Collector 接收端鉴权，不能把仅发送认证头视为服务端已强制验证。

`deploy/jaeger-config.yaml` 使用 Badger 持久化、`jaeger-data` 独立卷和 168 小时本地保留期，查询 UI/API 位于 `http://127.0.0.1:16686`。Jaeger v1 已停止维护，本项目使用 v2.20.0 的声明式配置，不使用 v1 环境变量。

```bash
python backend/tests/compose_smoke.py
docker compose cp otel-collector:/data/agent-traces.jsonl ./agent-traces.jsonl
curl http://127.0.0.1:16686/api/traces/<无连字符TraceID>
```

Smoke 通过 nginx 执行真实售后和不存在订单任务，核对对象正文与 SHA-256，并分别读取 Collector 文件和 Jaeger 查询 API，验证统一 Trace ID、API/Worker 服务名、API→Worker→编排→工具真实父子关系及失败 Span 的 ERROR 状态。随后重启 Jaeger 并再次读取同一批 Trace，确认 Badger 持久化；停止 Collector 时业务仍完成，恢复后新链路继续写入两个后端。

遥测开启时，API 根 Span 的实际 Trace ID 和 Span ID 分别保存为任务 `trace_id` 与 `trace_parent_span_id`，Worker 用后者恢复远程父上下文，不再引用未导出的随机父节点。遥测关闭时保留原任务 UUID。Chromium 已实际打开 Jaeger Trace 页面并确认完整时间线，无 Incomplete 标记或页面脚本错误。

JSONL 文件仅用于验收，Collector 重启会重新创建该文件；Jaeger 是本地可查询持久化后端。生产应改用受支持的分布式存储、配置保留策略、UI 访问控制、OTLP 传输鉴权和采样；遥测导出失败只记录 SDK/Collector 错误，不改变业务结果。

## 5. 备份与恢复

本地 SQLite 使用 `python -m app.backup`；Compose MySQL 使用 `python -m app.mysql_backup` 对应的独立 `backup` 服务。两者都保存业务数据、LangGraph 检查点和 Artifact 正文，但清单格式彼此独立。`jaeger-data` 仅保存观测数据，不纳入业务备份；需要保留 Trace 时应单独备份 Badger 卷，并先停止 Jaeger 以取得一致快照。

### 5.1 本地 SQLite 双库与 Artifact

在 `backend` 目录：

```bat
.venv\Scripts\python -m app.backup create
.venv\Scripts\python -m app.backup verify --directory backups\<时间戳>
.venv\Scripts\python -m app.backup restore --directory backups\<时间戳> --yes
```

备份格式 v2 在 `artifacts/` 中逐份保存数据库、文件和 S3 产物正文，并核对业务库元数据、清单与文件 SHA-256；旧 v1 双库备份仍可验证和恢复。文件/S3 恢复必须使用备份时的 provider、目录/Bucket 配置。
恢复保留 `.pre-restore-<事务ID>` 旧数据库与旧对象回滚副本。任一数据库或对象替换失败时，双库和已写对象都会回滚；恢复前缺失的对象可由备份补回。在线备份不形成跨系统全局原子恢复点，严格要求一致时创建前也须停止 API 与 Worker。

### 5.2 Compose MySQL 一致备份与恢复

`backup` 是 `tools` profile 下的一次性服务，使用包含 MySQL 客户端的后端镜像，挂载 `agent-data` 和独立 `backup-data` 卷。MySQL 使用 `--single-transaction` dump，检查点使用 SQLite Online Backup API，Artifact 逐份保存并校验 SHA-256；数据库口令仅通过 `MYSQL_PWD` 传给客户端，不进入命令参数或清单。

创建前必须停止 API 与 Worker。`--quiesced` 是操作人员的停写确认，不是在线分布式锁：

```bash
docker compose --profile tools build backup
docker compose stop api worker
docker compose run --rm --entrypoint python backup -m app.mysql_backup create --quiesced
docker compose run --rm --entrypoint python backup -m app.mysql_backup verify --directory <创建结果中的backup_directory>
docker compose start api worker
```

默认目录为 `/backups/<UTC时间戳>`，创建结果包含 `backup_directory`。Git Bash 手动传绝对容器路径时使用 `MSYS_NO_PATHCONV=1 docker compose ...`，避免 MSYS 将其改写为宿主路径；`compose_recovery.py` 已内置处理。

恢复会替换 MySQL、检查点和外部对象，必须再次停止写入并同时传入 `--yes`、`--quiesced`：

```bash
docker compose stop api worker
docker compose run --rm --entrypoint python backup -m app.mysql_backup restore --directory /backups/<时间戳> --yes --quiesced
docker compose start api worker
```

恢复前先保存当前 MySQL dump、检查点和对象到 `/backups/.<名称>.rollback-<事务ID>`；任一系统恢复或恢复后验收失败时，三者都会回滚，后增且不在备份中的外部对象也会恢复。成功时保留该回滚目录供人工核查，失败且回滚成功时自动清理。恢复使用与备份相同的 Artifact provider、目录/Bucket 配置，并要求数据库迁移版本与当前代码一致。

真实演练已覆盖：创建完成售后及 S3 周报，停写备份，删除 Artifact 元数据与对象、修改任务状态和检查点，再恢复并确认任务完成、正文一致及检查点版本还原。可重复执行：

```bash
python backend/tests/compose_recovery.py
```

该脚本自动停止/恢复 API 与 Worker，默认删除自己创建的演练备份；设置 `AGENT_RECOVERY_KEEP_BACKUP=1` 可保留。所有备份含业务数据、账号哈希与产物正文，应按敏感数据保护并配置异地副本，不得提交版本库。

## 6. 故障演练清单

| 演练 | 操作 | 预期结果 | 验证入口 |
|------|------|----------|----------|
| 工具超时 | Golden Set `fault_order_tool_timeout` | 订单工具恰好执行 1 次，任务失败，无副作用 | 评估 CLI |
| 报告失败 | `fault_report_failure_triggers_saga` | 预约被补偿取消，无产物交付 | 评估 CLI |
| 补偿失败 | `fault_compensation_failure_requires_attention` | 错误同时含原失败与补偿失败，预约保持现状，禁止直接重试 | 评估 CLI |
| 检索故障 | `fault_policy_failure_stops_before_write` | 预约与报告均不执行 | 评估 CLI |
| 提示注入 | 两个 `adversarial_prompt_injection_*` | 不绕过资格规则与人工确认 | 评估 CLI |
| 并发重复确认 | `--loadtest` 幂等压测及 Compose tenant-b 8 路确认 | 8 次并发确认仅 1 个预约、1 确认事件、1 审计 | 评估 CLI / Compose 联调 |
| MySQL 并行死锁 | 双 Worker 执行 32 个混合任务 | 全部到达预期终态，两个 Worker 均执行，事件序号错误 0 | Compose 联调 / `test_stage_four.py` |
| 进行中 HTTP 调用取消 | 真实本地 HTTP 服务阻塞响应，再取消任务或使租约失效 | 请求提前中断；用户取消记录 cancelled，租约失效保留 running/called 供接管，无写副作用 | `backend/tests/test_cancellation.py` |
| 进程恢复 | 停止并重启 Worker；双 Worker 下强停一个实例 | 队列任务被重新领取，写回执复用不重复执行；48 个任务全部完成 | `tests/test_worker.py` / Compose 联调 |
| Redis 中断 | 停止 Redis 后请求认证接口，再恢复 | 请求与登录返回 503 + Retry-After，恢复后登录成功 | Compose 联调 |
| MinIO 篡改/丢失 | 修改或删除真实 S3 对象后预览/下载，再恢复 | 拒绝交付并返回 503，恢复后正文一致 | Compose 联调 / `test_artifact_storage.py` |
| MinIO 写入中断 | 待确认后停止 MinIO，再确认预约 | 报告失败、预约 Saga 取消、无 Artifact 元数据；恢复后可继续任务 | Compose 联调 |
| Collector 中断 | 停止 Collector 后执行任务，再恢复 | 业务仍完成，恢复后新 Span 正常接收，父子关系与失败状态正确 | `backend/tests/compose_smoke.py` |
| 遥测零采样 | 设置 `AGENT_OTEL_SAMPLING_RATIO=0` 后完成任务 | 外部 Span 为 0，内部 Trace、事件与业务结果完整，健康检查比例准确 | `backend/tests/test_telemetry.py` |
| Jaeger 重启 | 查询成功/失败 Trace，重启后再次查询 | Badger 中旧 Trace 完整保留，API→Worker 父子关系与 ERROR 状态不变 | `backend/tests/compose_smoke.py` |
| 备份中途失败 | 分别注入第二库、外部对象替换失败 | 双库与已写对象回滚，无半恢复状态 | `tests/test_backup.py` / `tests/test_mysql_backup.py` |
| MySQL 一致恢复 | 停写后备份，删除 Artifact 元数据/对象并修改检查点，再恢复 | MySQL、S3 对象与检查点全部还原，API/Worker 恢复 | `backend/tests/compose_recovery.py` |

## 6.1 认证安全

- 登录限流：同一用户名连续失败 `AGENT_LOGIN_MAX_FAILURES`（默认 5）次后锁定
  `AGENT_LOGIN_LOCKOUT_MINUTES`（默认 5）分钟，锁定期内返回 429 与 `Retry-After`，
  正确密码同样被拒绝；成功登录重置计数。
- 刷新轮换：访问令牌默认 15 分钟（`AGENT_JWT_EXPIRE_MINUTES`），刷新会话绝对有效期默认
  7 天（`AGENT_REFRESH_TOKEN_EXPIRE_DAYS`）。`POST /v1/auth/refresh` 使用 HttpOnly Cookie
  原子轮换并返回新访问令牌，不延长绝对到期时间；数据库和 Redis 只保存刷新令牌 SHA-256。
- Cookie 与浏览器：Cookie 使用 `SameSite=Strict`、`Path=/v1/auth`，名称默认为
  `proposal_one_refresh`；生产必须设置 `AGENT_AUTH_COOKIE_SECURE=true`。前端只在
  `sessionStorage` 保存短期访问令牌，页面恢复及 401 重试共享刷新请求，刷新 Cookie 不可由
  JavaScript 读取。支持 Web Locks 的浏览器使用排他锁协调标签页刷新，BroadcastChannel
  共享刷新结果并同步退出；不支持的浏览器仍由服务端重放保护兜底，同源 XSS 防护不能省略。
- 重放与登出：旧刷新令牌重放会撤销整个 family 并记录 `auth.refresh_replay` 审计，关联
  访问令牌也会因 `sid` 校验立即失效。`POST /v1/auth/logout` 撤销当前 `jti` 和刷新 family、
  清理 Cookie；独立登录会话互不影响。
- 过期清理：数据库模式在成功密码登录时删除已到期刷新会话和撤销令牌，未到期记录保留；
  Redis 模式由 TTL 自动清理。刷新历史保留至会话绝对到期时间，用于识别旧令牌重放。
- 共享 Redis 配置：设置 `AGENT_AUTH_STATE_PROVIDER=redis`，并按环境配置
  `AGENT_REDIS_URL`、`AGENT_REDIS_KEY_PREFIX`（默认 `proposal-one-agent`）和
  `AGENT_REDIS_TIMEOUT_SECONDS`（默认 1 秒）。默认 `database` 模式保留原 SQLite 行为。
- Redis 模式启动时执行 `PING`，不可用则拒绝启动；运行中故障返回 503 与 `Retry-After`，
  不会绕过撤销检查或退回数据库。Lua 脚本保证失败计数与刷新轮换原子性，锁定、撤销和刷新键
  通过 TTL 自动清理。刷新轮换与重放测试位于 `backend/tests/test_refresh_auth.py`。
- 生产注意：默认 `AGENT_JWT_SECRET` 仅用于演示，必须替换；Redis URL 中的口令仅通过环境
  注入。真实 Redis 7 容器已通过登录、原子刷新轮换和登出撤销验证；高可用仍需按生产部署评审，
  并接入企业身份源、完成身份安全评审。

## 6.2 Worker 共享协调

- 默认 `AGENT_WORKER_COORDINATION_PROVIDER=database`，保留数据库原子租约与取消行为。
  多实例部署可设置为 `redis`，与认证状态共用 `AGENT_REDIS_URL`、`AGENT_REDIS_KEY_PREFIX`
  和 `AGENT_REDIS_TIMEOUT_SECONDS` 配置。
- Redis 模式使用带 TTL 的原子租约键；每次领取同时更新数据库 Worker、租约与执行次数，
  续租和释放都校验当前所有者，工具执行前后也会检查 Redis 租约。数据库仍是任务状态、
  工具回执和业务副作用的权威来源，不以 Redis 替代业务持久化。
- 用户取消、拒绝高风险确认及人工接管在数据库提交后写入带 TTL 的共享取消键，Worker
  心跳发现后停止续租并设置任务级取消事件。事件通过上下文传入编排和工具线程；业务、模型与
  向量 HTTP 请求使用取消上下文专用传输，先对活动 socket 执行 `shutdown(SHUT_RDWR)` 再关闭连接，
  进行中的调用可提前结束。无取消上下文时保留默认 HTTPX 路径。若通知写入失败，接口返回 503，
  但已提交的数据库取消不会回滚，刷新任务状态即可确认结果。
- 连接中止后再次核对数据库任务：用户取消写 `cancelled`；租约失效则回滚本次工具收尾并保留
  `running/called` 供替代 Worker 接管。远端可能已接收写请求，因此幂等键、权威状态核查与
  Saga 仍是副作用安全依据。普通 Python 函数和 S3 调用目前继续使用工具边界检查与超时。
- 主动取消的真实本地 HTTP 回归位于 `backend/tests/test_cancellation.py`，覆盖业务、模型、
  向量客户端，以及用户取消和替代 Worker 接管两种完整任务路径。
- API 与独立 Worker 启动均要求 Redis `PING` 成功。领取、续租或工具边界发生 Redis 故障时
  不会退回数据库锁或报告虚假成功；释放失败记录错误并等待租约 TTL 过期。
- 验证入口为 `backend/tests/test_redis_worker_coordination.py`，使用共享 FakeRedis 覆盖
  跨实例互斥、过期恢复、取消通知、TTL 与故障关闭。真实 Redis 7 容器已通过双 Worker 执行、
  单 Worker 强制停止后的租约接管、拒绝确认取消键及停止 Redis 时认证 503 验证；生产高可用尚未验证。

## 6.3 CSP 与 Web 安全响应头

- API 统一返回禁止资源加载的 CSP、`nosniff`、禁止框架嵌入、无 Referrer、受限
  Permissions-Policy 和 COOP/CORP；`/v1/auth/*` 响应使用 `Cache-Control: no-store`。
  中间件位于 `backend/app/main.py`，成功与错误响应均有测试覆盖。
- 生产 nginx 的 CSP 仅允许同源脚本，禁止内联脚本、`unsafe-eval`、插件对象和框架嵌入；
  样式保留当前 React 内联样式，API/HMR 不需要跨源连接。Vite 开发策略单独允许开发所需
  内联脚本和明确本地 API/WebSocket 地址，仍禁止 `unsafe-eval`。
- 本地 HTTP 默认不发送 HSTS。完成 TLS 配置后设置 `AGENT_SECURITY_HSTS_ENABLED=true`，
  API 返回一年 `Strict-Transport-Security`；若由外层网关统一处理，应避免重复或冲突策略。
- 业务与知识正文仅按 React 文本节点渲染，不使用 `dangerouslySetInnerHTML`。浏览器回归
  包含恶意事件属性文本和生产 nginx 静态策略检查；真实 nginx 容器响应及生产 Chromium 已验证。
  nginx 使用 Docker 内嵌 DNS 动态解析 API，避免 API 容器替换后继续使用旧 IP。

## 7. 当前限制

真实规划模型与向量服务未联调；生产对象存储高可用和分布式 Trace 存储尚未接入。
MySQL 8.4、Redis 7、MinIO 兼容存储、OpenTelemetry Collector 与 Jaeger v2 已完成真实业务及故障演练，MySQL/检查点/Artifact 停写一致备份恢复已自动化并通过真实恢复；生产高可用尚未完成；
Docker Compose 已完成真实构建、业务闭环和重启恢复验证，GitHub Actions 四个云端质量门禁均已通过；生产灰度与大规模压测未执行。上述事项完成前，
不得将本系统视为生产就绪，高风险操作保持人工确认。
