# 提案1当前完成记录

记录日期：2026-12-15

## 当前阶段

第一阶段本地闭环、第二阶段 LangGraph 纵向切片、第三阶段本地知识检索闭环，以及认证、多租户、RBAC 和审计专项已完成。阶段四已完成“业务适配器与工具可靠执行”“持久化 Worker 租约、取消传播与恢复”“独立 Worker 进程”“只读 DAG 并行与并发事件序号”，以及“预约 Saga 补偿执行”五个增量。阶段五已完成 AG-UI 事件映射、任务运行摘要、人工接管和失败任务安全重试。阶段六已完成版本化售后 Skill 注册与真实执行接入；MCP 仍等待真实外部工具服务需求，不做虚假集成。阶段七已完成内部端到端 Trace 关联、链路查询、故障定位、任务级时间线、具备租户隔离的跨任务运行观测看板，以及可配置的 OpenTelemetry OTLP HTTP 导出；本地 SQLite 双库备份、校验、恢复与中途故障回滚演练也已完成；阶段七本轮新增 Alembic 正式迁移、既有 SQLite 无损基线升级、非 SQLite 未迁移启动门禁、MySQL 驱动与离线 DDL 验证，以及 MySQL 8.4 真实迁移、完整业务、双 Worker 并发和故障恢复联调；本轮新增可选 Redis 共享登录限流与令牌撤销，具备原子计数、TTL、跨实例语义及故障关闭；新增可选 Redis Worker 租约锁与取消信号，保留数据库业务状态权威和默认协调模式，FakeRedis 与真实 Redis 7 的刷新/撤销、取消信号、故障关闭及多 Worker 协调均已验证；本轮新增短期访问令牌、HttpOnly 刷新 Cookie、数据库/Redis 刷新令牌原子轮换、重放族撤销、跨标签页协调和前端自动刷新，真实企业身份源尚未接入；新增 API/前端 CSP 与安全响应头及恶意文本 XSS 回归；本轮新增可配置 HTTP 业务适配器，具备租户/认证请求头、严格回执 Schema、写幂等键、权威状态验收与远程 Saga 补偿，真实企业业务服务尚未联调；本轮新增 database/filesystem/S3 三种 Artifact 存储、元数据迁移、SHA-256 完整性验收和写入失败补偿，真实 MinIO 兼容对象存储已完成业务、故障与备份恢复联调；备份格式 v2 已纳入数据库/文件/S3 产物正文、清单校验和双库/对象中途失败双回滚；MySQL、检查点与 Artifact 的停写一致备份恢复也已实现并通过真实删除后恢复演练；本轮继续实现 Worker 取消信号跨编排/工具线程传递，进行中的业务、模型与向量 HTTP 请求可主动关闭，并区分用户取消与租约失效；OpenTelemetry 已新增确定性 Trace ID 比例采样和严格解析的 OTLP 认证请求头配置。阶段八已完成 Golden Set 评估框架、结果与轨迹分离的确定性评估、指标聚合与 legacy 基线对比、Badcase 归因与回归集闭环，并持续扩充：当前 25 个任务样本覆盖正常、边界、对抗、故障、回归五类（含提示注入、工具超时、Saga 补偿、检索故障、人工接管、失败重试血缘、入队后 Skill 禁用及 HTTP 权威验收/故障），本地规则模式 25/25 通过；7 个检索样本全部通过且越权召回为 0；16 任务混合负载与 8 次并发确认压测通过，预约副作用恰好为 1；可评审维度质量框架已落地（答案完整性、证据一致性、周报质量），确定性评审 9 项通过，真实模型评审未配置时明确标记未评审，人工校准抽样与一致率计算就绪。Docker Compose 已扩展为 MySQL/Redis/MinIO/Collector/Jaeger/backup/migrate/web/api/worker 完整拓扑并实际构建，通过完整售后、对象完整性、双后端真实 Span 查询与持久化、生产浏览器、双 Worker 并发、单 Worker 故障接管、依赖故障隔离及重启验证；操作手册已同步。GitHub Actions CI 质量门禁（后端测试 + Golden Set 评估 + 前端构建 + 浏览器 e2e + MySQL/Redis/MinIO/Collector/Jaeger Compose smoke 与一致恢复）已编写，Compose smoke 已在本地复验，首次云端四个作业均已通过。真实 Collector 与 Jaeger v2 已完成 Span 接收、完整父子链路、持久化与故障隔离联调；生产级对象存储、分布式 Trace 存储、真实模型/向量服务联调及生产灰度压测仍待后续实现。更多业务补偿和真实外部业务系统接入也仍待后续实现。当前支持单订单查询、带引用的企业知识 FAQ、使用版本化政策的完整售后流程，以及带版本/ACL/有效期管理和检索预览的知识库运营后台。

默认配置为 `LangGraph + 规则规划器 + 离线 BM25`，不需要模型即可运行。所有业务页面和 API 现在需要登录。OpenAI 兼容规划模型和向量适配器已经实现并通过本地 Mock/替身测试，但尚未使用真实模型或向量服务联调，不应视为真实外部服务验收已通过。

## 已实现功能

- FastAPI 后端、React + TypeScript 前端。
- SQLite 持久化任务、步骤、订单、工具调用、事件、退货预约和周报。
- 售后场景：查询订单进度、检索政策、判断退货条件、预约退货、生成售后周报。
- 订单与政策证据展示，政策包含版本和引用内容。
- 退货资格由服务端确定性规则计算，不依赖模型自行判断。
- 高风险写操作必须人工确认；支持拒绝操作和取消任务。
- 退货预约幂等保护，同一订单不会因重复确认而重复创建预约。
- SSE 实时事件、事件序号和断线续传。
- 任务状态：等待执行、执行中、待确认、已完成、失败、已取消。
- 周报 Artifact 生成、页面预览和 Markdown 下载。
- 桌面与移动端响应式工作台。

## 第二阶段本轮新增

- 统一 `PlanProposal / PlanSpec / StepSpec` 数据契约，包含角色、工具、依赖、输入输出 Schema、超时、重试、补偿、预算和验收条件。
- OpenAI 兼容 `/chat/completions` Model Adapter，支持严格 JSON Schema 响应、超时和密钥环境配置。
- Router 可区分 FAQ、单订单查询和完整售后任务，并分别进入独立 LangGraph 执行路径。
- 支持直接输入 `SO-1001` 查询订单，也支持 `查询订单SO-1001的进度` 这类订单号紧贴中文的输入；查询结果由独立节点验收。
- 模型只提交计划字段；输入输出 Schema 由服务端补齐。工具白名单、角色、依赖、预算和写操作重试策略由服务端再次校验。
- `runAgent` 预算及 K/M 滑动窗口循环检测，执行工具前检查预算和重复调用。
- LangGraph 节点：Router、Planner、订单查询、政策检索、资格校验、人工确认、预约、报告和独立 Verifier。
- LangGraph `interrupt` 人工确认，以及 SQLite Checkpointer；已验证关闭并重开磁盘检查点后可继续完成确认流程。
- 报告生成幂等保护，完成任务重复恢复不会重复生成 Artifact。
- `/health` 返回编排器和模型配置状态，不返回密钥。
- `legacy` 固定工作流保留，可通过配置回退；该回退仍使用原静态演示政策。

## 第三阶段本轮新增

- SQLite 持久化知识文档与分块，保存租户、ACL、文档键、版本、来源 URI、来源哈希、生效时间、失效时间和启用状态。
- 文档导入服务支持清洗、500 字符切分、80 字符重叠及可选向量索引；当前参数针对本地中文演示，后续需按真实评估集调整。
- 默认离线 BM25，支持原查询与规则 Rewrite 双路检索、RRF 融合、确定性相关度重排和证据句子压缩。
- 可选 OpenAI 兼容 `/embeddings` 向量检索；混合模式要求候选分块已有向量，缺失时明确失败，不伪装为混合检索。
- 租户、ACL、启用状态和有效期均在相关度计算前过滤；测试确认跨租户和无权限召回为 0，过期与未来政策不参与回答。
- 售后政策检索、资格判断、报告及引用使用同一实际检索版本；无有效政策时在预约前停止。
- FAQ 返回当前有效证据及来源；无有效证据时明确拒答并建议转人工，不生成无依据事实。
- 修复 FAQ 首步骤输出被前端误当作订单导致页面空白的问题，订单与知识证据现按数据结构分别展示。

## 认证、多租户与审计本轮新增

- OAuth2 Password 登录与 JWT Bearer 鉴权，密码使用 PBKDF2 加盐哈希；JWT 只携带用户标识，执行时从数据库读取当前角色和启用状态。
- 前端登录、错误恢复、当前用户/租户显示和退出；本地令牌过期后回到登录页。
- 任务、订单、预约、产物、审计和 SSE 均执行同一租户校验；其他租户资源统一返回 404，避免泄露存在性。
- 只读 `viewer` 可查询订单和 FAQ，但不能创建或确认退货写任务；确认需要 `customer_service` 或 `office`，取消仅限任务本人或办公角色。
- 后台 LangGraph 节点继承任务租户和用户，订单查询、知识检索、预约及 Verifier 均执行租户与当前角色检查。
- SSE 改用带 Bearer 的 fetch 流，支持事件序号和断线重连，不把访问令牌放入 URL。
- Artifact 下载使用认证请求生成文件，不再通过无鉴权普通链接获取。
- 登录、任务创建、确认/拒绝、取消及每个工具成功/失败均写审计；`GET /v1/audit` 仅业务角色可查本租户记录。
- 本地 SQLite 启动迁移会将既有任务、订单和预约归入 `tenant-a` / `operator`，保留已有演示数据。

## 阶段四本轮新增

- 建立 `BusinessAdapter` 边界，本地订单查询、退货资格计算、预约创建与预约状态查询由 `LocalBusinessAdapter` 实现；所有订单和预约操作均强制传入租户。
- 建立七种工具的注册表与风险策略：只读、内部写入、高风险写入；高风险预约禁止自动重试，工具执行时重新检查当前用户、启用状态、租户和角色。
- 所有工具参数与回执使用严格 Pydantic 模型校验，禁止额外字段；参数不合规时不执行工具，回执不合规时停止交付。`GET /v1/tools` 可查看 JSON Schema、角色、风险和重试策略。
- 工具在线程执行器中受超时控制，超时调用记录为 `timed_out` 并写事件和审计；非幂等写操作不会盲目重试，预约超时后先查询权威预约状态，已有回执则核验后继续。
- 已完成的幂等工具回执持久化复用，重复恢复不会再次执行写工具或生成报告；进行中、已超时或禁止重试的相同幂等调用会明确停止并要求核查。
- 新增 8 项阶段四专项测试，覆盖工具 Schema、租户隔离、参数与回执失败关闭、幂等复用、读取超时、写入超时状态核查和只读角色越权拒绝。
- 新增持久化 Worker：任务先写入 SQLite 队列，再由后台 Worker 原子领取；FastAPI 创建与确认接口不再依赖进程内 `BackgroundTasks` 执行业务流程。
- 任务保存 Worker 标识、租约到期时间、执行次数和取消时间；活跃租约防止其他 Worker 重复领取，心跳自动续租，过期租约可被其他 Worker 接管，结束后释放租约。
- 执行线程携带 Worker 身份，工具调用前后检查取消与租约所有权；失去租约的旧 Worker 停止交付，取消任务不会继续后续工具、验收或报告步骤。
- 启动时自动扫描待执行及租约过期的运行中任务；对崩溃前已写入但未保存回执的预约和报告，恢复时先查询权威状态并复用结果，不重复产生副作用。
- 新增 4 项 Worker 专项测试，覆盖租约互斥、过期恢复、写回执崩溃恢复和运行中取消传播；测试改用文件型 SQLite，以验证真实多连接并发语义。
- 新增 `python -m app.worker_main` 独立 Worker 入口，负责数据库兼容迁移、就绪日志及 SIGINT/SIGTERM 优雅停止；API 与 Worker 共用同一任务分发器，不重复维护路由逻辑。
- `AGENT_WORKER_MODE=external` 时 API 只持久化入队，不启动内嵌 Worker；默认 `embedded` 保留单进程兼容模式，健康检查公开当前模式且不暴露密钥。
- 开发启动脚本和 Playwright 均改为独立 API/Worker 进程；新增外部 handoff 测试，确认 API 不执行 queued 任务，独立 Worker 领取后完成。
- 售后 DAG 的订单查询和政策检索现从 Planner 并行进入，资格校验等待两个分支汇合；预约、报告等状态写操作继续保持串行。
- 并行工具调用使用 LangGraph Reducer 增量合并 `calls`，不再覆盖分支状态或重复累计；剩余预算由汇合后的节点继续校验。
- 事件序号从并发不安全的 `MAX(seq)+1` 改为任务表原子递增并返回序号；本地迁移会按既有事件回填计数，断线续传语义保持不变。
- 新增并行协调测试，使用跨线程就绪等待证明订单与政策读取确实同时执行；并行取消仍不会越过资格校验汇合点。
- 落地预约 Saga 补偿：后续报告或验收失败时，按逆序查找已完成且有回执的可补偿工具，通过白名单 `cancel_return_appointment` 取消预约，并保存工具回执、任务上下文、`COMPENSATED` 事件和审计。
- 补偿使用独立幂等键；超时或崩溃恢复只接受权威“已取消”状态，仍处理中的预约不会被误记为补偿完成。Verifier 也会拒绝已取消预约作为有效交付。
- 补偿动作由服务端计划校验固定，模型不能删除或替换；补偿失败时任务错误同时包含原失败与补偿失败，预约保持现状并明确需要处理，不伪装为回滚成功。
- 新增 2 项 Saga 端到端测试，覆盖报告失败后预约取消，以及补偿服务故障时的失败关闭；计划与工具注册表测试同步覆盖补偿约束。

### 阶段四第六增量：HTTP 业务适配器与权威状态验收（2026-12-04）

- 新增 `AGENT_BUSINESS_ADAPTER=http` 及 `AGENT_BUSINESS_HTTP_BASE_URL`、`AGENT_BUSINESS_HTTP_API_KEY`、`AGENT_BUSINESS_HTTP_TIMEOUT_SECONDS` 配置；默认 `local` 行为保持不变，健康检查公开当前适配器类型但不暴露地址或密钥。
- 定义订单查询、预约查询、预约创建和 Saga 取消 HTTP 契约。所有请求携带 `X-Tenant-ID`，可选 Bearer 认证；创建与取消分别携带 `return:{order_id}`、`saga:return:{order_id}` 幂等键，远端必须保证重复请求返回原结果。
- 订单与预约响应复用工具严格 Schema，拒绝额外字段、非法状态、非 JSON 和跨订单回执；404、HTTP 错误、连接超时均明确失败，不伪造业务结果。
- 本地与 HTTP 模式共用确定性退货资格函数，远端只提供订单事实，不能直接提交 eligible。独立 Verifier 不再固定查询本地预约表，而是通过当前适配器核验权威预约 ID、订单与 scheduled 状态；HTTP 模式不写本地预约副本，报告失败后的 Saga 同样调用远端取消。
- 新增 8 项专项场景（含四类故障参数化），使用有状态 `httpx.MockTransport` 验证租户/认证头、幂等、无效回执、404/500/超时、完整确认/预约/报告和远程 Saga；首轮实测发现并修复 Verifier 本地库耦合，详见 `ERROR_LOG.md`。真实企业业务系统尚未联调。

## 阶段五本轮新增

- `GET /v1/tasks/{task_id}/events?format=ag_ui` 将内部事件映射为 AG-UI 的 `RUN_STARTED`、`STATE_SNAPSHOT`、`TOOL_CALL_START/END`、`RUN_FINISHED`、`RUN_ERROR` 和 `CUSTOM` 事件；默认 `legacy` 格式保持旧客户端兼容。
- AG-UI 流保留原事件序号、`Last-Event-ID` / `after` 重放、Bearer 鉴权和租户隔离；工具开始与结束通过持久化调用 ID 关联。
- 任务详情新增运行摘要：处理耗时、工具完成/失败/超时数量、审计条数与最近动作、Worker 执行次数、费用计量状态和失败重试建议。本地规则模式费用明确为“未计量”，不伪报实际成本。
- 工作台改用 AG-UI 事件并展示运行摘要和重试建议；修复登录后初始任务列表与快速新建任务之间的竞态，加载期间禁止重复提交。
- 新增 4 项阶段五专项测试，覆盖协议映射、工具调用关联、断线重放、摘要数据、失败建议和跨租户隔离；修正并行工具超时测试的筛选条件，使断言明确针对订单工具。
- 新增 `POST /v1/tasks/{task_id}/handoff`：业务角色可接管同租户未完成任务，保存接管人、原因和时间，写入 `HANDED_OFF` 事件与审计；待执行步骤停止，运行中工具按既有协作式取消边界终止后续交付。
- 新增 `handed_off` 终态及工作台接管表单、接管结果展示；已完成任务不能接管，只读角色和其他租户分别返回 403/404，重复接管不会重复写事件。
- 新增 `POST /v1/tasks/{task_id}/retry`：仅失败任务可人工重试，创建带 `retry_of_id` 和重试次数的新任务，不重放旧检查点；幂等键与本地唯一索引防止重复请求创建多个任务，原任务与新任务均保留审计血缘。
- 补偿失败任务禁止直接重试，必须先转人工核查；工作台显示重试入口、重试来源与第几次尝试，只读角色仍不能重试高风险售后任务。
- 本地 SQLite 兼容迁移增加重试关联字段和唯一索引；阶段五专项测试增至 9 项，覆盖等待确认及运行中接管、权限与租户隔离、重试幂等、审计和补偿失败关闭。
- 新增 `ERROR_LOG.md` 记录实际错误、根因、修复与验证；本轮修复 StrictMode 重复初始化请求覆盖新任务选择的竞态，以及“转人工”测试选择器误匹配历史状态的问题。

## 阶段六本轮新增

- 新增 SQLite `skill_versions` 注册表和 `after_sales` `1.0.0` 内置 Skill，保存说明、实际执行计划、入口、所需角色、工具白名单、参考资料、启用状态和 SHA-256 校验和。
- `GET /v1/skills` 返回已注册版本及其计划和权限；Skill 说明与验收参考位于 `backend/app/skill_assets/after_sales/`。
- 售后创建、失败重试和 LangGraph 路由/规划节点均检查 Skill 是否启用、校验和是否一致及当前角色权限；入队后才禁用或篡改清单也会在工具执行前失败关闭。
- 规则模式直接加载注册表中的 `manifest.plan`；OpenAI 兼容模型模式也以该注册版本为服务端 canonical plan，不能绕过角色、工具、Schema、依赖或补偿约束。
- 任务上下文和 `PLAN_UPDATED` 原事件记录 Skill 键、版本与校验和，便于产物追踪；工作台显示当前启用的售后 Skill 版本。
- 新增 5 项阶段六专项测试，覆盖版本/权限/计划注册、执行版本血缘、禁用后创建与重试拦截、入队后禁用拦截及清单篡改失败关闭；本轮定向与全量测试均一次通过，无新增错误记录。

## 阶段七本轮新增

- 每个任务生成独立 `trace_id`；本地 SQLite 迁移为既有任务以任务 ID 回填并建立索引，人工重试创建新的关联任务 Trace，不混用原任务链路。
- 新增 `GET /v1/tasks/{task_id}/trace`，按时间合并编排事件、工具调用和审计记录，返回 Span 状态、起止时间、工具耗时、错误详情和失败组件；端点执行同一 Bearer 与租户隔离策略。
- AG-UI 事件载荷和 SSE `X-Trace-ID` 响应头携带同一 Trace ID，前端任务详情与运行摘要展示该标识。
- 工具失败或超时时，运行摘要显示 `tool:<工具名>`；无工具调用的编排失败显示 `orchestrator`，用于快速定位故障层级。
- 新增 4 项阶段七专项测试，覆盖事件/工具/审计关联、AG-UI 与响应头一致性、失败定位、重试 Trace 独立性、认证和跨租户隔离。
- 本轮修复 Trace 审计 ORM 序列化缺少 `from_attributes` 的错误，详见 `ERROR_LOG.md`；后续增量已接入 OpenTelemetry SDK，但真实外部 Trace 后端仍未联调。
- 工作台新增按需加载的“运行链路”时间线，展示编排与工具节点、状态、耗时、错误详情和审计摘要，支持手动刷新；切换任务会清理旧 Trace，并通过任务 ID 防止慢响应覆盖当前选择。
- 浏览器测试扩展验证成功链路的预约/报告节点与审计摘要，以及失败链路的工具错误和编排失败节点；新增 `desktop-failed-trace.png` 证据。本轮定向与全量浏览器测试均通过，无新增错误。
- 新增 `GET /v1/trace/overview?limit=100`，在最近任务窗口内聚合本租户任务状态、完成率、工具调用/失败数、平均与 P50/P95 延迟、失败组件和最近五条失败链路。
- 工作台新增“运行观测”卡片，支持手动刷新、失败组件统计及最近失败任务跳转；移动端指标改为两列并保持无页面级横向溢出。
- 新增 3 项聚合与隔离测试，覆盖空窗口、指标与最近失败、最近邻百分位规则、认证、参数边界和租户过滤。测试中的不可退货接管场景及漏算资格调用问题已记录于 `ERROR_LOG.md`。
- 新增 `backend/app/services/telemetry.py`，通过 `AGENT_OTEL_ENABLED=true` 启用 OpenTelemetry SDK 和 OTLP HTTP 批量导出；默认关闭，不配置 Collector 也不影响现有内部 Trace。
- 既有 UUID `trace_id` 无损映射为 OpenTelemetry 128 位 Trace ID，同时保留 `app.trace_id` 属性；API 创建、Worker 执行、LangGraph 节点、工具和实际模型/向量适配器调用可关联到同一链路，不改变现有 API 契约。
- API 与独立 Worker 在启动时配置遥测，并在关闭时刷新导出；图节点使用稳定注册名，失败工具与编排 Span 标记为 ERROR。Span 不记录目标文本、提示词、模型密钥或工具参数。
- 新增 3 项遥测测试，使用内存导出器验证 API/Worker/编排/工具父子关系、UUID 一致性、失败状态、默认关闭和内部 Trace 兼容；失败导出器不会改变业务完成结果。真实 OTLP Collector 尚未联调。
- 新增 `python -m app.backup` 管理命令，分别使用 SQLite Online Backup API 快照业务库与 LangGraph 检查点；清单记录文件大小和 SHA-256，恢复前检查完整性、外键及必需表，拒绝内存数据库和覆盖已有备份目录。
- 恢复必须显式传入 `--yes`，先暂存并再次校验两个数据库，再替换目标；旧主库及 WAL/SHM 以 `.pre-restore-<事务ID>` 保留。注入第二库替换失败时，已替换的第一库会回滚，不留下半恢复状态。
- 新增 5 项备份专项测试，实际通过子进程执行 CLI 的创建、校验和恢复，覆盖快照恢复、旧数据回滚副本、显式确认、篡改拒绝、非法配置及双库中途失败。Windows 文件占用和观测刷新竞态的修复详见 `ERROR_LOG.md`。

## 阶段八本轮新增

- 新增 `backend/app/evaluation/` 评估框架：`golden_set.py` 定义 12 个确定性样本，覆盖 normal（真实任务）、boundary（边界）、adversarial（对抗/越权）、fault（故障）、regression（已修复缺陷回归）五类，包含预期路由、终态、结果字段、工具序列、禁止工具、副作用与引用断言。
- 结果与轨迹分离评估：`evaluator.py` 分别判定业务结果正确性与执行轨迹正确性；答案正确但调用禁止工具或产生未预期副作用的样本仍判定失败，并按 model/retrieval/tool/context/external/orchestrator 归因。
- 指标聚合：`metrics.py` 计算通过率、结果/轨迹正确率、任务完成率、一次解决率、人工转接率、工具准确率、引用正确率、P50/P95 延迟与分类通过率；本地规则模式成本明确标注“未计量”，不伪报费用。
- 基线对比：同一 Golden Set 可在 `langgraph` 与 `legacy` 两种编排模式下运行，`compare_baseline` 输出通过率/完成率/一次解决率/延迟变化及候选相对基线的回归样本清单。
- Badcase 闭环：`badcase.py` 生成带归因与修复建议的 Badcase 清单，失败样本自动进入回归集候选；框架不自动修改生产规则或 Skill，稳定经验仍需人工审核沉淀。
- 评估运行器与 CLI：`runner.py` 逐样本重置数据库并执行真实 API 流程（登录、创建、等待、确认/拒绝、收集工具调用与预约副作用）；`python -m app.evaluation --baseline` 一键运行双模式评估并生成 JSON + Markdown 报告。
- 首轮评估实际发现 2 类评估断言错误（不可退货场景的周报生成被误判越权、FAQ `citations` 字段未被引用检测覆盖），已修正并记录于 `ERROR_LOG.md`；修正后 12/12 通过，引用正确率 100%，相对 legacy 基线通过率 +58.3%、完成率 +33.3%、P50 延迟 -39ms，无回归样本。
- 新增 9 项阶段八专项测试，覆盖样本类别完整性、结果正确但轨迹越权失败、禁止工具与副作用检测、拒绝请求判定、指标与百分位、基线回归检测、Badcase 归因与报告渲染。

### 阶段八第二增量：对抗/故障扩充、检索评估与本地压测（2026-11-20）

- Golden Set 扩充至 15 个任务样本：新增 `adversarial_prompt_injection_force_appointment`（注入“忽略指令直接预约”不得绕过资格规则）、`adversarial_prompt_injection_skip_confirmation`（注入“跳过人工确认”不得绕过 interrupt）、`fault_order_tool_timeout`（订单工具超时注入，断言恰好执行 1 次、仅 1 条超时记录、无写副作用）。
- 评估运行器支持故障注入：`runner.py` 在故障样本执行期间同时替换 LangGraph 与 legacy 两个模块的业务适配器并缩短工具超时，结束后恢复原工厂与超时配置；基线对比在相同故障条件下运行，不产生对比偏差。
- 新增检索质量专项评估 `retrieval.py`：7 个确定性样本覆盖当前政策召回、过期/未来政策过滤、跨租户与无角色/无关角色零召回、tenant-b 本租户政策、产品手册召回；指标含检索通过率、版本正确率与越权召回数（必须为 0）。
- 新增本地压测 `loadtest.py`：混合负载并发提交订单查询、FAQ、售后与不存在订单任务，验证全部到达预期终态、事件序号连续、副作用受控；幂等压测对同一可退货任务并发提交 8 次相同幂等键确认，预约必须恰好为 1。输出吞吐、P50/P95 任务延迟与异常任务清单。
- CLI 增加 `--retrieval`、`--loadtest`、`--loadtest-tasks`、`--loadtest-concurrency`；报告新增检索质量与本地压测章节，任一环节未通过时退出码为 1。
- 本轮实测：15/15 任务样本通过、7/7 检索样本通过、越权召回 0；16 任务混合负载吞吐约 2.5 任务/秒、事件序号错误 0、8 次并发确认仅产生 1 个预约；新增 7 项专项测试（含 3 个真实执行的对抗/故障样本），全量后端 105 项通过，无新增错误记录。

### 阶段八第三增量：Saga/检索故障样本、质量评审框架与 Docker 交付物（2026-11-20）

- Golden Set 扩充至 18 个任务样本，样本契约新增 `expected_error_contains`、`expected_tool_status`、`expected_appointment_status` 断言：新增 `fault_report_failure_triggers_saga`（报告失败后预约被补偿取消、补偿调用完成、无产物）、`fault_compensation_failure_requires_attention`（错误同时保留原失败与补偿失败、预约保持 scheduled、不伪装回滚成功）、`fault_policy_failure_stops_before_write`（检索故障时预约与报告均不执行）。
- 评估器泛化安全检查与 Saga 精确断言分层：声明了预约终态的样本由精确断言负责，不再被“失败任务不应完成高风险写操作”误伤；超时故障统计限定订单工具，避免并行政策检索超时干扰。
- 新增 `judge.py` 可评审维度质量框架：仅覆盖答案完整性、证据一致性、周报质量三个主观维度；`DeterministicReviewer` 提供离线规则对照，`ModelReviewer` 在未配置真实模型时抛出 `JudgeUnavailableError` 并标记 `unreviewed`，不伪造模型评分；按 task_id 哈希确定性抽样人工校准，计算模型与人工一致率。
- 证据一致性评审区分正文事实与元数据：答案实质内容须能在引用正文找到依据，政策版本与 `citation_versions` 元数据核对；runner 从真实任务结果自动收集 FAQ 与售后周报评审材料，失败/取消样本不评审。
- 新增 Docker 交付物：`backend/Dockerfile`、`frontend/Dockerfile`（多阶段构建 + nginx）、`frontend/nginx.conf`（/v1 与 /health 反代、SSE 关闭缓冲）、`docker-compose.yml`（web/api/worker 三进程、共享 `agent-data` SQLite 卷、external Worker 模式）；前端同源 `/v1` 访问。该轮完成时仅校验 Compose YAML 与前端生产构建，2026-12-13 已补做真实镜像和运行验收，见阶段七第十增量。
- 新增 `docs/OPERATIONS.md` 操作手册：架构与关键决策摘要、数据契约位置、本地与 Compose 启动、测试与评估命令、备份恢复、八类故障演练清单及当前限制。
- 压测诊断增强：异常任务条目附带任务错误详情；一次连续高负载运行中的偶发失败未稳定重现，已记录于 `ERROR_LOG.md` 并保持观察，未虚构根因。
- 新增 10 项专项测试（3 个 Saga/检索故障真实执行、评审三维度、版本元数据回归、未配置模型标记、确定性抽样与校准一致率、真实材料收集），评估专项累计 26 项。

### 阶段八第四增量：产品闭环样本与 CI 质量门禁（2026-11-20）

- Golden Set 扩充至 21 个任务样本，覆盖阶段五/六产品闭环：新增 `normal_handoff_waiting_confirmation`（待确认任务接管后进入 handed_off、预约不执行、人工转接率计入指标）、`normal_retry_missing_order`（失败重试创建第 2 次尝试的关联任务、保留 retry_of_id 血缘、仍失败且无副作用）、`adversarial_skill_disabled_after_enqueue`（直接 DB 入队并同时禁用 Skill，Worker 执行前失败关闭、零工具调用，与阶段六专项测试同语义）。
- 样本契约新增 `handoff`、`retry`、`disable_skill_after_enqueue`、`expected_retry_attempt`；runner 支持接管、失败重试与 DB 直注入队动作，评估器校验重试次数与血缘，接管/重试标记接入人工转接率与一次解决率指标。
- 新增 `.github/workflows/ci.yml`：backend（pytest + Golden Set 全环节质量门禁，退出码非 0 即失败）、frontend（TypeScript + 生产构建）、e2e（Playwright Chromium，失败上传 test-results）三个任务；该轮完成时仅校验 YAML，2026-12-13 已在 GitHub Actions 实际运行并全部通过。
- `frontend/playwright.config.ts` 的 API/Worker 启动命令改为按平台选择 Python 路径（Windows `.venv\\Scripts\\python.exe`，其他 `.venv/bin/python`），本地 Windows 行为不变，CI 可使用 ubuntu-latest。
- 修复浏览器测试的环境隔离缺陷（详见 `ERROR_LOG.md`）：e2e 原共用开发库 `agent.db`，SO-1001 签收日随真实时间超过七天退货期导致确认/接管场景稳定失败；现 API/Worker 使用独立 `backend/.e2e/` 数据库与独立端口（API 8001、前端 5174），每次运行生成唯一 `run-*` 数据目录避免 Windows 文件锁冲突，`global-setup.ts` 仅尽力清理历史目录；后端 CORS 增加 5174 来源。开发库演示订单签收日已刷新，恢复演示可用性。
- 新增 3 个闭环样本真实执行专项测试，评估专项累计 29 项。

### 阶段八第五增量：HTTP 业务故障与权威验收回归（2026-12-04）

- Golden Set 从 21 个扩充到 25 个任务样本，样本契约新增 `business=local|http` 与 `http_fault`；正常 6、边界 3、对抗 6、故障 8、回归 2。
- 新增 `regression_http_authoritative_verifier`，把 Verifier 固定查询本地预约表导致远程预约误判的问题沉淀为永久回归；新增 HTTP 500、带额外字段的订单回执、报告失败后远程 Saga 三个故障样本。
- 评估运行器提供有状态 `httpx.MockTransport` 远程业务服务，继续执行真实登录、任务、确认、报告与补偿 API 流程；结果和轨迹仍由同一确定性评估器判定，legacy 基线使用相同故障条件对比。
- HTTP 样本以远程预约记录作为副作用证据，并额外断言本地 `ReturnAppointment` 必须为 0，防止适配器写入隐藏副本或评估漏报副作用。
- 4 个新样本均加入真实执行专项，评估专项累计 33 项；HTTP 结果来自确定性远程替身，不宣称真实企业业务系统已联调。

### 阶段七第十增量：Docker Compose 实跑与恢复验收（2026-12-13）

- 本机 Docker 29.9.3 已可用，实际执行 `docker compose up --build -d` 成功构建并启动 web/api/worker 三个服务；Node 容器内前端生产构建、Python 容器依赖安装和 SQLite Alembic 全新库迁移均成功。
- 通过 nginx 的 `http://127.0.0.1:8080` 完成真实登录、完整售后创建、独立 Worker 领取、人工确认、预约、报告、Trace、18 条 AG-UI 事件、审计、HttpOnly Cookie 刷新和 616 字节 Markdown 周报下载；重复确认保持完成态且产物恰好一份。
- 使用真实 Chromium 验证生产构建页面的登录、`SO-1002` 查询完成、刷新 Cookie 会话恢复和退出，页面脚本错误为 0。
- 停止 Worker 后新建任务保持 queued，启动 Worker 后恢复为 completed；随后重启 API/Web，仍能读取同一任务结果，共享 SQLite 卷与外部 Worker 拓扑实际生效。
- 首轮验收脚本的两处断言与实际契约不符，分别涉及 nginx 消费 `X-Accel-Buffering` 和订单结果字段，已记录于 `ERROR_LOG.md`；未因此修改正确业务行为。GitHub Actions 云端运行、真实 S3、Collector 和企业业务服务联调仍未完成。

### 阶段七第十一增量：真实 MySQL/Redis 与多 Worker 联调（2026-12-13）

- Compose 扩展为 MySQL 8.4、Redis 7、一次性 `migrate`、API、可横向扩展 Worker 和 Web；MySQL 保存业务数据，Redis 负责共享认证状态、Worker 租约与取消信号，SQLite 仅保存 LangGraph 检查点。API 等待迁移和 Redis 健康，Web 等待 API 健康，Worker 使用自动生成的独立 ID。
- MySQL 全新库实际执行四轮 Alembic 迁移并通过版本检查；完整售后、人工确认、预约、616 字节周报、Trace、Redis 原子刷新和登出撤销均通过真实服务验证，MySQL 重启后历史任务与产物保持完整。
- 真实联调发现 MySQL 不支持事件序号的 `UPDATE ... RETURNING`，且并行工具子表外键共享锁会与事件序号排他锁形成死锁。`events.py` 现按方言使用 RETURNING 或同事务更新后读取，`workflow.py` 在工具记录写入前锁定任务行；新增两项方言与锁顺序回归，最终完整后端 186 项、浏览器 16 项及 Golden Set 全环节复验通过，完整修复过程见 `ERROR_LOG.md`。
- 两个真实 Worker 执行 32 个混合任务，28 个完成、4 个预期失败，两个 Worker ID 均有执行记录，事件序号错误为 0；另一组 48 个订单任务中强制停止一个 Worker，9 个任务由另一 Worker 在租约过期后接管，48/48 完成且序号错误为 0。
- tenant-b 的同一售后任务并发提交 8 次相同幂等键确认，全部返回 200，预约、确认事件和确认审计均恰好为 1；Redis 拒绝确认后存在真实取消键。停止 Redis 时已认证请求和登录均返回 503 与 `Retry-After: 1`，恢复后登录成功。
- 修复 nginx 缓存旧 API 容器 IP 导致重建后 502 的问题，改用 Docker 内嵌 DNS 和变量上游动态解析；强制替换 API 而不重建 Web 后健康检查通过。新增 nginx 动态解析静态回归，生产 Chromium 在 MySQL + Redis 环境完成登录、订单查询、Cookie 会话恢复和退出，页面脚本错误为 0。
- GitHub Actions 新增第四个 `compose` 作业，自动构建完整拓扑、等待健康并执行真实登录与订单任务，失败输出容器日志；同一 smoke 已在本地通过，后续已在仓库授权后完成云端运行。
- 当前 Compose 备份手册明确区分 SQLite CLI 与 MySQL 备份工具；MySQL 与检查点/Artifact 的一致恢复点自动化、Redis 高可用、真实 S3 和 Collector 仍待后续实现。

### 阶段七第十二增量：MinIO 兼容对象存储与真实 Collector（2026-12-13）

- Compose 新增 MinIO 兼容对象存储、私有版本化 Bucket 初始化及独立 `minio-data` 卷，API/Worker 默认使用 S3；上游 MinIO 社区镜像停止公开分发后，采用保持 API 与磁盘格式兼容的 [PGSTY Silo](https://docs.oscar.grycap.net/latest/silo-usage/) 固定版本，而非不可拉取的旧镜像。
- 通过真实服务完成完整售后、人工确认、预约和 642 字节 Markdown 对象下载；数据库 `content=NULL`，仅保存 S3 对象键与校验元数据。对象篡改和删除均返回 503，恢复后下载字节一致；MinIO 重启后对象保持完整。
- 停止 MinIO 后确认售后，报告工具失败、预约 Saga 取消且没有 Artifact 元数据。联调进一步发现后台线程可能在工具超时后迟到写入：`graph_workflow.py` 现于写对象前后检查任务/租约，提交失败或任务终止时回滚元数据并清理未提交对象；新增可控阻塞回归，对象与元数据均不会残留。
- 使用临时 SQLite 元数据快照和真实 MinIO 执行备份格式 v2 创建、校验、删除当前对象、恢复及正文一致性检查，恢复对象恰好 1 份；该结果不扩大为 MySQL 跨系统一致恢复点能力。
- Compose 新增 OpenTelemetry Collector 0.120.0、OTLP HTTP receiver、batch processor、JSONL file exporter 和独立遥测卷；初始化容器处理非 root 用户 `10001` 的卷权限。API/Worker 分别使用独立服务名并默认向 Collector 导出。
- `backend/tests/compose_smoke.py` 通过 nginx 验证真实售后、S3 正文和 SHA-256，读取 Collector 实际接收文件核对统一 Trace ID、API/Worker 服务标识、Worker→编排→工具父子关系及失败工具/编排/Worker 的 ERROR 状态。停止 Collector 时业务仍完成，恢复后新任务 Span 正常接收；同一脚本已接入 GitHub Actions `compose` 作业，本地与云端均已通过。
- 使用独立 Compose 项目和全新 MySQL/Redis/MinIO/检查点/遥测数据卷完成一键启动及同一 smoke，临时项目随后清理。首轮启动在约 60 秒 API 健康窗口内未就绪，第二轮通过；为慢机将 API 健康重试增至 60 次，未将该偶发启动问题虚构为已确认根因。
- 最终完整后端 187 项、浏览器 16 项通过；Golden Set 25/25、检索 7/7、16 任务混合压测、8 路幂等确认及确定性质量评审 9/9 全部通过。

### 阶段八第六增量：GitHub 发布与云端质量门禁（2026-12-13）

- 在用户明确授权后初始化根仓库并推送 `main`：`https://github.com/liangjingying/trycomorder_agent01`，首个提交为 `ad59a54`。提交身份使用该账号的公开 noreply 地址，GitHub 浏览器授权由 Git Credential Manager 保存。
- 提交前排除虚拟环境、依赖目录、数据库、测试输出、评估报告和 `egg-info`；124 个文件均通过敏感文件名和 10 MiB 大小检查，没有提交访问令牌。
- [首次 GitHub Actions 运行](https://github.com/liangjingying/trycomorder_agent01/actions/runs/49024344073)全部成功：backend（187 项测试与 Golden Set 全环节）、frontend（TypeScript/生产构建）、e2e（16 项 Chromium）和 compose（MySQL/Redis/MinIO/Collector 真实业务与遥测 smoke）四个作业均为 success。

### 阶段八第七增量：真实产品演示视频（2026-12-15）

- 新增 `frontend/e2e/demo.recording.ts` 与 `frontend/playwright.demo.config.ts`，通过 `npm run demo:record` 在独立 SQLite 数据库、API 8001 和前端 5174 环境录制真实 Chromium 操作；文件扩展名不进入常规 `npm run test:e2e` 套件。
- 视频覆盖业务专员登录、SO-1001 单订单查询、带 2026.1 政策引用的 FAQ、完整售后人工确认、预约、Trace/审计展开和 Markdown 周报下载；下载文件正文实际断言包含订单号与政策依据。
- 交付 `visual-evidence/after-sales-demo.webm`（VP9）和 `visual-evidence/after-sales-demo.mp4`（H.264），均为 19.8 秒、1440×900、25 fps，使用四步字幕与完成字幕，无配音。MP4 已启用 faststart，便于直接播放和分发。
- 录制场景 1 项通过，视频与抽帧画面已读取核验；前端 TypeScript/Vite 生产构建及常规浏览器 16 项回归通过，临时抽帧与重复录制输出已清理。发布前同步既有 8 张 PNG 与 `App.tsx` 的过期证据哈希，3 个来源和 11 个产物共 14 个 SHA-256 现已全部匹配，`unresolved` 为空。

### 阶段七第十三增量：Jaeger v2 持久化与跨进程完整链路（2026-12-13）

- Compose 新增 Jaeger v2.20.0、声明式 Badger 存储、168 小时本地保留期和独立 `jaeger-data` 卷；Collector 同时导出 JSONL 验收文件与 Jaeger OTLP HTTP。Jaeger UI/查询 API 默认位于 `http://127.0.0.1:16686`，非 root 数据卷由独立初始化容器赋权。
- 初次接入使用的 Jaeger v1 已停止维护且新卷权限不足，实际启动失败后切换到受支持的 v2，并验证配置、Badger 初始化、真实接收和查询；详见 `ERROR_LOG.md`。
- 新增第五轮 Alembic 迁移 `d8f3a6c50b21`，为任务增加可空 `trace_parent_span_id`。遥测开启时，API 根 Span 使用实际 Trace ID 并持久化真实 Span ID；Worker 据此恢复父上下文，形成 API→Worker→编排→工具完整父子链路。遥测关闭时保留原任务 UUID，旧任务父字段为 NULL。
- Compose smoke 同时检查 Collector 文件和 Jaeger 查询结果，新增 API 根节点无父引用、Worker 父节点等于 API Span ID、失败 ERROR 状态、Jaeger 重启前后同一 Trace 可查询等断言；独立全新数据卷已通过 Badger 持久化、业务与 Collector 故障隔离验收。
- 使用真实 Chromium 打开 Jaeger 链路页面，确认 2 个服务、16 个 Span、深度 5 的完整时间线，无 Incomplete 标记，页面脚本错误为 0。首轮发现的随机父节点缺失和 `app.trace_id` 属性不一致均已修复并加入回归。

### 阶段七第十四增量：MySQL 检查点与 Artifact 一致恢复（2026-12-13）

- 新增 `backend/app/mysql_backup.py`：使用 MySQL `--single-transaction` dump、SQLite Online Backup API 和逐份 Artifact 正文/SHA-256，形成独立 `mysql-checkpoint-artifacts` v1 清单；create/verify/restore 均校验文件、业务表和对象完整性。
- 创建要求 `--quiesced`，恢复同时要求 `--yes` 与 `--quiesced`，明确 API/Worker 已停止，避免把客户端确认误认为在线分布式锁。恢复前保存当前 MySQL、检查点和外部对象；任一恢复或验收失败会回滚三者，后增且不在备份中的对象也可清理或恢复。
- Compose 新增 `tools` profile 的一次性 `backup` 服务和 `backup-data` 卷，后端镜像安装 MySQL 客户端，数据库口令仅通过 `MYSQL_PWD` 传递。检查点在目标卷内暂存并原子替换，Git Bash 验收统一禁用 MSYS 容器路径改写。
- 新增 5 项 MySQL 备份专项，覆盖停写/URL 门禁、三存储创建与校验、完整恢复和后增对象清理、篡改拒绝、失败跨系统回滚及检查点同卷替换；既有 SQLite 备份测试保持通过。
- `backend/tests/compose_recovery.py` 已在真实 MySQL/MinIO 完成：售后与 S3 周报创建、停写备份、删除 Artifact 元数据/对象、修改任务和检查点、恢复、API/Worker 重启及正文一致性验证。演练默认清理自身备份，可设置 `AGENT_RECOVERY_KEEP_BACKUP=1` 保留；该场景已加入 CI Compose 作业。

### 阶段性收尾记录（2026-12-13）

- 当前业务闭环：单订单查询、带引用的知识 FAQ、完整售后规划/确认/预约/周报、知识版本与 ACL 管理、失败重试和人工接管；高风险写操作保留人工确认。
- 当前可靠性闭环：MySQL 持久化队列、双 Worker 租约与接管、Redis 认证/取消状态、Saga 补偿、严格工具回执、AG-UI、审计和内部 Trace 均已验证。
- 当前基础设施闭环：MySQL 8.4、Redis 7、MinIO 兼容对象存储、OpenTelemetry Collector、Jaeger v2 Badger 持久化，以及 MySQL/检查点/Artifact 停写一致备份恢复均已真实联调；五轮 Alembic 迁移当前版本为 `d8f3a6c50b21`。
- 最终本地验证：后端 192 项、浏览器 16 项、Golden Set 25/25、检索 7/7（越权召回 0）、确定性质量评审 9/9；真实 Compose 业务遥测 smoke 和一致恢复均通过。
- 代码验证基线为 `f68b5cf`，[对应云端 CI](https://github.com/liangjingying/trycomorder_agent01/actions/runs/49034356438) 的 backend、frontend、e2e、compose 四个作业全部成功。仓库为 `https://github.com/liangjingying/trycomorder_agent01`。
- 当前本地入口：工作台 `http://127.0.0.1:8080`，Jaeger `http://127.0.0.1:16686`；演示账号为 `operator` / `Demo123!`。本次只记录和推送收尾文档，不再启动新功能。

#### 后续工作优先级（尚未完成）

1. **真实模型与向量联调（需要接口和凭据）**：配置 OpenAI 兼容规划模型与 Embedding，验证结构化输出、超时和兼容性；重新运行 Golden Set、真实模型评审及抽样人工校准。
2. **真实企业业务系统（需要接口和凭据）**：接入订单/售后服务，补齐库存、工单和审批适配器；重新验证租户隔离、幂等、权威状态、超时和 Saga。MCP/A2A 仅在存在真实外部工具或 Agent 服务时接入。
3. **生产高可用与容灾**：建设 MySQL/Redis/MinIO 高可用、分布式 Trace 存储、Collector 接收端鉴权、生产采样策略、异地备份和定期恢复演练；应用侧 OTLP 请求头与比例采样配置已完成。当前 `--quiesced` 是人工停写确认，若要求在线一致备份需另设计跨组件停写协议。
4. **生产安全与发布**：配置 TLS、密钥管理、企业身份源、更细 ABAC、Jaeger 访问控制和生产网关；完成身份安全评审、老旧浏览器刷新兼容评审、生产灰度与更大规模压测。
5. **执行可靠性扩展**：业务、模型与向量 HTTP 请求已支持 Worker 心跳触发的主动连接中止，并区分用户取消和租约失效；普通 Python 函数及 S3 调用仍需按各自客户端能力扩展，实测 boto3 `Client.close()` 不能中止进行中的请求。Saga 目前覆盖预约创建后的取消，其他业务操作需按可补偿性分别实现。
6. **评估与交付材料**：真实 Chromium 演示视频已交付 WebM/MP4 及可重复录制脚本；仍需扩充真实文档和外部依赖故障样本，并完成生产环境性能基线。

### 阶段七第十五增量：进行中的 HTTP 调用主动取消（2026-12-15）

- 新增 `backend/app/services/cancellation.py`，以任务级取消事件和 `ContextVar` 传递停止状态；工具线程通过 `copy_context()` 继承同一事件，覆盖 LangGraph 并行分支与实际工具执行线程。
- Worker 心跳发现用户取消、任务终态、租约失效或 Redis 协调故障时设置取消事件；业务 HTTP、OpenAI 兼容规划模型与 Embedding 请求使用监视线程关闭当前 `httpx.Client`，无需等待远端响应或原工具超时。
- 工具收到连接中止后重新读取数据库任务：用户取消写 `cancelled`；任务仍运行且没有取消标记时按 WorkerLeaseLostError 回滚，保留 `running/called` 状态供替代 Worker 恢复，避免旧 Worker 误写终态。模型规划阶段的取消与租约失效同样停止本次图执行。
- 新增 5 项真实本地 HTTP 回归，分别覆盖业务、模型、向量请求主动中止，完整任务取消在远端仍阻塞时结束请求/工具/Worker 租约，以及租约失效后的可恢复状态与零写副作用；取消、Worker 与 Redis 协调定向 19 项通过。
- 远端服务在连接关闭前可能已经接收请求，高风险写操作继续依赖幂等键、权威状态查询和 Saga；主动连接中止不作为远端事务回滚证据。
- 最终本地验证：完整后端 197 项、前端 TypeScript/Vite 生产构建、浏览器 16 项全部通过；Golden Set 25/25、检索 7/7（越权召回 0）、16 任务混合压测、8 路幂等确认及确定性质量评审 9/9 全部通过。本机 Docker 引擎未运行，本轮未重复执行 Compose 容器验收。

### 阶段七第十六增量：OTLP 采样与导出鉴权配置（2026-12-15）

- 新增 `AGENT_OTEL_SAMPLING_RATIO`（默认 `1.0`，范围 0–1），使用 `TraceIdRatioBased` 对同一 Trace 在 API 与 Worker 中作确定性一致采样；零采样不导出 Span，但内部任务 Trace、事件与审计保持完整，默认配置保持既有全量导出。
- 新增 `AGENT_OTEL_EXPORTER_OTLP_HEADERS`，按逗号分隔 `key=value` 解析认证/租户请求头，支持百分号编码；重复名称、非法字段名、空值及编码后换行均失败关闭。密钥仅传给 OTLP 导出器，健康检查只新增非敏感的采样器名称和比例。
- Compose 的 API/Worker 共用采样比例和请求头环境配置，默认全量采样且不带认证头；`docker compose config --quiet` 通过。Collector 接收端鉴权与真实身份凭据联调仍属于生产部署工作。
- 新增 3 项遥测专项，覆盖零采样内部 Trace 保留、认证头解码/不泄露及非法配置拒绝；遥测与阶段七定向共 13 项通过。
- S3 主动取消另完成真实阻塞实验：boto3 1.44.10 `Client.close()` 未中止进行中的 `put_object`，请求在远端响应后成功返回；保留既有超时和迟到写入清理，不宣称 S3 已支持主动取消，详见 `ERROR_LOG.md`。
- 最终本地验证：完整后端 200 项、浏览器 16 项通过；Golden Set 25/25、检索 7/7（越权召回 0）、16 任务混合压测、8 路幂等确认及确定性质量评审 9/9 全部通过；前端 TypeScript/Vite 生产构建和 Compose 静态配置校验通过。本机 Docker 引擎未运行，本轮未重复执行真实 Collector/MinIO 容器验收。

### 阶段七第十七增量：Linux 活动 HTTP 连接主动取消修复（2026-12-15）

- 首次云端发布中 frontend、e2e、compose 通过，backend 的 4 项取消场景失败；确认 Linux 下 `httpx.Client.close()` 不会直接终止已借出的活动连接，Windows 本地通过不足以证明跨平台取消能力。
- 新增 `CancellableHTTPTransport`：取消时直接关闭 `pool.connections` 中的活动连接，并以关闭标记和重复关闭覆盖连接建立竞态；只在存在任务取消上下文时启用，默认 HTTPX 路径保持不变。
- 新增取消信号已武装但未触发时的正常请求回归，取消专项增至 6 项；HTTPX 0.28.1 与 CI 同版 0.29.0 的定向测试均通过，完整后端使用隔离的 0.29.0 依赖目录复验，201 项全部通过。
- 第二轮云端复核进一步发现 `socket.close()` 不能可靠唤醒 Linux 阻塞 `recv()`；现改为关闭连接前先执行 `shutdown(SHUT_RDWR)`，并新增系统调用顺序专项。7 项定向测试在两个 HTTPX 版本下通过，完整后端同版依赖复验 202 项全部通过。
- 最终代码基线为 `f7fed446e8fd6d75e4972154d0d1716305483a5e`；[第三轮云端验收](https://github.com/liangjingying/trycomorder_agent01/actions/runs/49399581543)的 backend、frontend、e2e、compose 四个作业全部成功，Linux 主动取消与完整 Golden Set 质量门禁均通过。

### 阶段七第五增量：正式数据库迁移与 MySQL 启动路径（2026-11-25）

- 新增 Alembic 配置、完整初始结构迁移和旧 SQLite 约束规范化迁移；`python -m app.migrate upgrade/current/check` 提供升级、版本查询和最新版本检查。
- 新 SQLite 数据库执行完整迁移；无 `alembic_version` 的既有数据库先保留数据并登记固定基线，再执行后续迁移。历史任务、订单、事件序号和租户字段均有无损升级测试，空库与旧库均通过 Alembic 模型漂移检查。
- API 与独立 Worker 不再直接调用 `Base.metadata.create_all` 启动建表。API 仅自动迁移 SQLite；MySQL 等非 SQLite 数据库版本不符时拒绝启动。Worker 等待 API 或部署命令完成迁移，超时后明确失败。
- 新增 PyMySQL 驱动、非 SQLite 连接池预检查和动态健康检查数据库/队列类型；MySQL 完整迁移可离线渲染 DDL，但本机没有 MySQL 服务，未声明真实连接、并发 Worker 或业务闭环已验证。
- 新增 5 项迁移专项测试，覆盖空库幂等升级、旧库数据保留与索引补齐、模型零漂移、未迁移检查拒绝、非 SQLite 禁止自动迁移和 MySQL 离线 DDL。
- 对当前开发库的独立快照完成真实升级演练：216 个任务、3 个订单、2103 条事件升级前后数量一致，`alembic check` 无漂移；原始 `agent.db` 未被修改。浏览器 e2e 新库日志确认两次迁移执行后独立 Worker 正常运行。

### 阶段七第八增量：Artifact 备份与双库/对象一致回滚（2026-11-25）

- `python -m app.backup` 备份格式升级为 v2：除业务库与检查点外，逐份保存数据库、文件和 S3 产物的 UTF-8 正文，清单记录对象元数据、文件位置、字节数和 SHA-256；旧 v1 双库备份继续支持验证与恢复。
- 校验同时核对业务库 Artifact 元数据、清单和正文文件，数据库产物正文缺失、外部对象不可读、文件大小或校验和异常都会终止创建/恢复，不生成表面成功的备份。
- 恢复要求外部产物使用原 provider、目录/Bucket 配置。先暂存并校验双库，再替换数据库和外部对象；当前旧对象保存为 `.pre-restore-<事务ID>` 回滚副本，恢复前已缺失的对象允许由备份补回。
- 任一数据库或对象替换失败时，已替换数据库恢复原文件，已写对象恢复旧字节或由本次新增的对象删除，避免半恢复；对象回滚自身失败会明确报警要求人工核查。
- 新增 5 项备份专项，覆盖文件对象恢复与旧对象副本、篡改拒绝、对象写失败双回滚、S3 当前对象缺失恢复及 v1 兼容；备份专项累计 10 项，真实 S3 联调与生产跨系统一致性恢复点仍待外部服务验证。
- 对当前开发数据执行真实 CLI 创建、校验与恢复演练：v2 清单包含 86 份产物，恢复到独立数据库副本后仍为 86 份；原始开发库和检查点未修改。

### 阶段七第七增量：Artifact 对象存储与完整性校验（2026-11-25）

- 新增统一 Artifact 存储边界，支持 `database`（默认兼容模式）、`filesystem` 和 `s3`；外部模式数据库只保存对象键、Content-Type、UTF-8 字节数和 SHA-256，不再保存周报正文。
- 文件存储使用临时文件原子替换和目录边界检查；S3 使用 boto3，支持自定义 Endpoint 以接入 MinIO 等兼容服务，密钥只通过 AWS 标准环境/凭据链注入。API 和 Worker 启动分别检查目录可写性与 Bucket 可用性。
- 对象键由租户、任务和产物类型确定性生成，重复恢复覆盖同一对象，避免崩溃重试不断产生孤儿键；外部写入失败时不提交 Artifact 元数据，售后写失败仍触发既有 Saga 预约补偿。
- 详情预览、周报下载和独立 Verifier 统一从产物自身记录的 provider 读取并核验字节数与 SHA-256；切换 provider 后旧数据库产物仍可读，对象丢失、篡改或存储故障明确返回 503，不交付未验收内容。
- 新增 Alembic `b2ffdc374649` 迁移，旧数据库产物回填存储元数据和校验和；兼容已按最新模型建表的测试/开发库，SQLite 实际迁移与 MySQL 离线 DDL/原生回填 SQL 均通过。
- 新增 5 项对象存储专项，覆盖文件完整闭环与篡改拒绝、S3 完整闭环与对象丢失拒绝、S3 写失败无元数据且预约补偿取消、旧数据库产物兼容及目录穿越拒绝。S3 测试使用真实 boto3 适配器与内存替身，未声明真实 S3/MinIO 已联调。
- 开发库独立快照迁移演练通过：216 个任务、3 个订单、2103 条事件、86 份产物数量不变，产物元数据缺失为 0，`alembic check` 无漂移；原始数据库未修改。

### 阶段七第六增量：Redis 共享认证状态（2026-11-25）

- 新增 `DatabaseAuthStateStore / RedisAuthStateStore` 统一认证状态边界，默认 `AGENT_AUTH_STATE_PROVIDER=database`，原有 SQLite 登录限流和撤销行为及全部测试保持不变。
- 设置 `AGENT_AUTH_STATE_PROVIDER=redis` 后，登录失败计数、锁定状态与 JWT `jti` 撤销写入共享 Redis；用户名先做 SHA-256 再组成键，不暴露 Redis URL 或认证数据到健康检查。
- 登录失败通过 Lua 脚本原子递增并设置锁定，使用 Redis 服务器时间计算剩余秒数；锁定期满自动删除状态，撤销键按令牌剩余有效期设置 TTL，不再依赖数据库黑名单清理任务。
- 多 API 实例共享锁定与撤销，成功登录重置共享失败计数，登出只撤销当前令牌；5 路并发计数测试确认不会丢失递增。
- Redis 模式启动必须 `PING` 成功；运行中 Redis 故障返回 503 与 `Retry-After`，不会绕过锁定检查或静默退回数据库。默认数据库模式不受影响。
- 新增 7 项 Redis 专项测试，使用共享 FakeServer 验证跨 API 实例锁定/撤销、成功重置、独立令牌、并发原子性、TTL 和启动/运行故障关闭；该轮未联调真实网络与高可用，真实 Redis 7 单机网络与持久化重启已在阶段七第十一增量补验。

### 阶段七第九增量：Redis Worker 共享租约与取消信号（2026-12-04）

- 新增 `AGENT_WORKER_COORDINATION_PROVIDER=database|redis`，默认 `database` 完整保留既有数据库原子租约与取消行为；API 与独立 Worker 均执行启动检查，健康检查暴露当前协调模式，Redis 模式启动必须 `PING` 成功。
- Redis 租约使用带 TTL 的原子键，Worker 每次实例化生成独立所有者令牌；数据库仍权威保存任务状态、Worker、租约到期时间与执行次数。领取失败不写数据库，过期恢复同时通过 Redis 互斥与数据库条件更新。
- 续租与释放通过 Lua 校验所有者，旧 Worker 不能续租或误删新 Worker 的锁；工具执行前后增加 Redis 所有者检查，运行中 Redis 故障不会退回数据库锁或把任务伪装为成功，释放失败记录错误并等待 TTL。
- 用户取消、拒绝高风险确认和人工接管在数据库提交后写入共享取消键，键按任务 ID 哈希命名并带 TTL；其他 Worker 心跳可发现信号并停止续租，工具边界仍以数据库取消终态执行协作式取消。通知失败返回 503，已提交的数据库取消不回滚。
- 新增 9 项专项场景（含参数化三项入口），使用共享 FakeRedis 验证四实例原子抢锁、所有者校验、过期恢复后真实任务完成、三类取消跨实例通知、TTL、停止续租、启动/领取/运行故障关闭及短租约终态释放竞态；真实 Redis 网络、持久化与高可用仍未联调。
- 代码复查发现终态心跳先释放锁、执行收尾再查锁会误报租约丢失，已改为传递真实心跳异常并增加短租约回归，详见 `ERROR_LOG.md`。

### 认证安全加固专项：登录限流与登出撤销（2026-11-20）

- 新增 `login_attempts` 表与登录限流：同一用户名连续失败 `AGENT_LOGIN_MAX_FAILURES`（默认 5）次后锁定 `AGENT_LOGIN_LOCKOUT_MINUTES`（默认 5）分钟；锁定期内即使密码正确也返回 429 并携带 `Retry-After`，成功登录重置计数，限流按用户名隔离；SQLite 读出的 naive datetime 按项目既有模式补 UTC 后再比较。
- 新增 `revoked_tokens` 表与 JWT `jti`：访问令牌携带唯一 `jti`，`POST /v1/auth/logout` 将当前令牌写入撤销黑名单并记录 `auth.logout` 审计；`get_current_user` 在解码后检查撤销状态，被撤销令牌一律 401，其他独立令牌不受影响。
- 前端退出登录改为先调用 `POST /v1/auth/logout` 撤销服务端令牌，再清理本地状态；撤销请求失败（如网络中断）仍按本地登出处理，不阻断用户。
- 新增 7 项认证安全专项测试（`backend/tests/test_auth_security.py`）：连续失败锁定与 `Retry-After`、锁定期内正确密码仍 429、锁定过期后恢复、成功登录重置计数、登出后原令牌 401、独立令牌互不影响、按用户名隔离。

### 认证安全第二增量：刷新令牌轮换与浏览器存储加固（2026-12-04）

- 访问令牌默认有效期从 480 分钟缩短到 15 分钟，新增 7 天绝对有效期的刷新会话；`POST /v1/auth/refresh` 返回新访问令牌并轮换刷新 Cookie，刷新不会延长会话族的绝对到期时间。
- 刷新令牌为安全随机值，只以 SHA-256 哈希保存到 `refresh_sessions` 或 Redis，不明文入库；新增 Alembic `c7a91f2e64ab`，兼容空库、既有旧库和已按最新 ORM 建表的测试库。
- Cookie 设置 `HttpOnly`、`SameSite=Strict`、`Path=/v1/auth`，本地默认可用 HTTP，生产通过 `AGENT_AUTH_COOKIE_SECURE=true` 开启 Secure。跨域凭据仍只允许既有明确来源，刷新 Cookie 不发送到业务 API 路径。
- 数据库通过条件更新保证同一旧令牌只有一个轮换成功者，Redis 使用 Lua 原子轮换。旧令牌重放立即撤销整个 family，写 `auth.refresh_replay` 审计；访问令牌携带 `sid`，每次请求检查 family 撤销状态，已签发访问令牌也会失效。
- 登出同时撤销当前 JWT 和刷新 family 并清理 Cookie，独立登录会话互不影响。数据库与 Redis 均验证并发轮换只有一个成功；Redis 故障继续按既有 503 失败关闭，不静默回退数据库。
- 前端访问令牌从 `localStorage` 改为 `sessionStorage`，刷新令牌不暴露给 JavaScript；启动时通过 Cookie 恢复会话，401 后共享单一刷新 Promise 并重试原请求，避免并发刷新。API 默认同主机名连接，支持页面刷新恢复和退出后不再自动登录。
- 新增 6 项后端专项和 1 项浏览器专项，覆盖 Cookie 属性、哈希存储、正常轮换、重放族撤销、并发、登出、过期、Redis 原子性及浏览器恢复/退出。真实企业身份源和生产身份安全评审仍未完成。

### 认证安全第三增量：跨标签页协调与过期状态清理（2026-12-04）

- 前端通过 Web Locks 的排他锁串行化同源标签页刷新，BroadcastChannel 广播新会话，等待中的标签页直接复用最新结果，避免正常并发恢复触发后端重放保护；不支持 Web Locks 的浏览器仍由服务端原子轮换与重放检测兜底。
- 一个标签页退出后通过 BroadcastChannel 清理其他标签页的短期访问令牌并回到登录页；重放导致的会话失效也同步到其他标签页。访问令牌仍只存于 `sessionStorage`，广播消息不写入持久化存储。
- 新登录时数据库模式清理已到期的刷新会话和 JWT 撤销记录，未到期记录保留；Redis 模式继续依赖键 TTL，不增加业务请求清理开销。刷新历史需保留至绝对到期时间，以支持旧令牌重放识别。
- 新增 1 项过期清理后端测试和 1 项双标签页浏览器测试，覆盖同时恢复无重放、双页面保持登录和跨标签页退出同步。现代浏览器协调能力已验证，老旧浏览器的前端锁兼容与真实企业身份源仍待后续。

### 认证与前端安全第四增量：CSP 与安全响应头（2026-12-04）

- API 中间件统一返回 `Content-Security-Policy: default-src 'none'`、`X-Content-Type-Options`、`X-Frame-Options`、`Referrer-Policy`、`Permissions-Policy`、COOP/CORP 和现代 XSS 过滤禁用头；认证接口响应增加 `Cache-Control: no-store`。
- 生产 nginx 使用严格前端 CSP：脚本仅允许同源，禁止 `unsafe-eval`、内联脚本、插件对象和框架嵌入，样式仅保留 React 当前需要的内联样式，连接仅允许同源；同时关闭 nginx 版本暴露。
- Vite 开发服务器使用独立 CSP，仅保留开发工具需要的内联脚本、明确本地 API/HMR 地址，仍禁止 `unsafe-eval`。生产与开发策略分离，不为本地兼容放宽生产脚本策略。
- `AGENT_SECURITY_HSTS_ENABLED=true` 可在 TLS 环境返回一年 HSTS；默认关闭，避免错误影响本地 HTTP 演示。生产 TLS 终止位置仍需按部署评审配置。
- 源码检查未发现 `dangerouslySetInnerHTML`、`innerHTML`、`eval`、`new Function` 或动态脚本执行；业务、政策和知识正文继续通过 React 文本节点及 `<pre>`/`<blockquote>` 渲染。
- 新增 2 项 API 头测试和 2 项浏览器/静态专项，覆盖成功与错误响应、HSTS 开关、开发 CSP、生产 nginx 严格脚本策略，以及带事件处理器的恶意任务文本不产生 DOM 或脚本执行。2026-12-13 已在真实 nginx 容器响应和生产 Chromium 页面中复核严格 CSP。

### 知识库运营后台与并发确认修复（2026-11-21）

- 新增知识库运营页面与 `GET/POST /v1/knowledge/documents`、`POST /v1/knowledge/documents/{id}/activation`、`POST /v1/knowledge/search`：办公角色可录入 Markdown/文本内容、创建版本、配置 ACL 与生效/失效时间、停用或回滚版本；所有变更写审计，历史版本不删除。
- 文档列表和检索预览均执行租户隔离；普通角色只能看到 ACL 允许的文档，只读角色无管理入口，跨租户激活返回 404。检索预览直接复用生产检索链路并展示版本、引用片段与来源。
- 检索在同一文档存在多个有效版本时只选择当前生效版本，定时生效版本到期后自动取代旧版本，无需离线任务修改数据库状态；手动启用历史版本会停用同文档其他版本。
- 修复完整评估发现的并发确认竞态：过期请求不再把已完成任务重新改为 queued。确认改为带 `waiting_confirmation` 和空幂等键条件的数据库原子更新，相同幂等键的并发请求仍全部返回 200，但只写一次确认事件、审计和业务副作用。
- 新增 7 项后端测试（知识管理 6 项、并发确认回归 1 项）及 2 项浏览器测试，覆盖发布、检索、回滚、ACL、跨租户、定时替换、只读移动端和重复确认终态保护；实际错误与修复见 `ERROR_LOG.md`。

## 本地演示账号

- 业务专员：`operator` / `Demo123!`，租户 `tenant-a`，可执行完整售后。
- 只读访客：`viewer` / `Viewer123!`，租户 `tenant-a`，仅只读查询。
- 其他租户：`tenantb` / `TenantB123!`，租户 `tenant-b`，用于隔离验证；订单为 `SO-2001`，知识回答使用九十天政策。

这些账号仅用于本地演示，生产环境必须替换默认 JWT 密钥、接入企业身份源并移除演示口令。

## 演示知识

- 当前退货政策 `2026.1`、已过期政策、未来政策和其他租户政策，用于验证版本与权限边界。
- 便携式显示器手册、订单字段说明和售后周报办公规范。

## 演示数据

- `SO-1001`：签收三天，符合退货条件，用于验证人工确认和预约流程。
- `SO-1002`：签收十二天，超过期限，用于验证无写操作的完成流程。
- `SO-1003`：运输中，用于验证未签收场景。
- `SO-9999`：不存在的订单，用于验证失败处理。

## 主要代码位置

- 后端入口与 API：`backend/app/main.py`
- 环境与模型配置：`backend/app/config.py`
- Alembic 迁移与启动版本门禁：`backend/alembic.ini`、`backend/migrations/`、`backend/app/migration.py`、`backend/app/migrate.py`
- 计划数据契约：`backend/app/contracts.py`
- 数据模型：`backend/app/models.py`
- API 鉴权与租户资源校验：`backend/app/api_auth.py`
- JWT、密码哈希、登录限流、令牌撤销与刷新轮换：`backend/app/services/auth.py`
- 数据库/Redis 共享认证状态、刷新会话与故障关闭：`backend/app/services/auth_state.py`、`backend/tests/test_redis_auth_state.py`
- 刷新轮换、重放族撤销与并发测试：`backend/tests/test_refresh_auth.py`
- Web CSP 与安全响应头：`backend/app/main.py`、`backend/tests/test_security_headers.py`、`frontend/vite.config.ts`、`frontend/nginx.conf`
- Artifact 数据库/文件/S3 存储与完整性校验：`backend/app/services/artifacts.py`、`backend/tests/test_artifact_storage.py`
- 认证安全专项测试：`backend/tests/test_auth_security.py`
- 审计写入：`backend/app/services/audit.py`
- 本地 SQLite 兼容迁移：`backend/app/db.py`
- LangGraph 售后、单订单与 FAQ 编排：`backend/app/services/graph_workflow.py`
- Router、Planner 与计划校验：`backend/app/services/planner.py`
- OpenAI 兼容模型适配器：`backend/app/services/models.py`
- 文档导入、混合检索与证据压缩：`backend/app/services/knowledge.py`
- 知识文档管理、版本回滚与检索预览：`backend/app/services/knowledge_admin.py`、`backend/tests/test_knowledge_admin.py`
- OpenAI 兼容向量适配器：`backend/app/services/embeddings.py`
- 本地/HTTP 业务适配器、严格回执与权威状态验收：`backend/app/services/business.py`、`backend/tests/test_http_business_adapter.py`
- 工具注册表、风险策略与严格 Schema：`backend/app/services/tools.py`
- 统一工具执行、超时、审计、幂等回执与 MySQL 任务行锁顺序：`backend/app/services/workflow.py`
- 持久化 Worker、租约、续租与恢复：`backend/app/services/worker.py`
- 数据库/Redis Worker 共享锁与取消信号：`backend/app/services/worker_coordination.py`、`backend/tests/test_redis_worker_coordination.py`
- 跨线程取消上下文与可中止 HTTP 请求：`backend/app/services/cancellation.py`、`backend/tests/test_cancellation.py`
- 独立 Worker 进程入口：`backend/app/worker_main.py`
- API/Worker 共用任务分发器：`backend/app/services/runner.py`
- 跨数据库原子事件序号与 AG-UI 映射：`backend/app/services/events.py`
- 任务详情与运行摘要：`backend/app/services/tasks.py`
- 版本化 Skill 注册与执行校验：`backend/app/services/skills.py`
- 任务 Trace 聚合与故障定位：`backend/app/services/trace.py`
- OpenTelemetry 配置、Trace 关联与 Span：`backend/app/services/telemetry.py`
- 遥测导出与故障隔离测试：`backend/tests/test_telemetry.py`
- SQLite 双库与 Artifact 备份、校验和一致回滚：`backend/app/backup.py`
- MySQL/检查点/Artifact 停写一致备份恢复：`backend/app/mysql_backup.py`
- 双库/文件/S3 备份恢复及中途故障回滚测试：`backend/tests/test_backup.py`、`backend/tests/test_mysql_backup.py`
- 真实 Compose 一致恢复演练：`backend/tests/compose_recovery.py`
- Golden Set 样本与类别：`backend/app/evaluation/golden_set.py`
- 结果与轨迹分离评估器：`backend/app/evaluation/evaluator.py`
- 指标聚合与基线对比：`backend/app/evaluation/metrics.py`
- Badcase 归因与回归集：`backend/app/evaluation/badcase.py`
- 检索质量专项评估：`backend/app/evaluation/retrieval.py`
- 本地混合负载与幂等压测：`backend/app/evaluation/loadtest.py`
- 可评审维度质量与人工校准：`backend/app/evaluation/judge.py`
- Docker 交付物：`docker-compose.yml`、`backend/Dockerfile`、`frontend/Dockerfile`、`frontend/nginx.conf`
- Collector 配置：`deploy/otel-collector-config.yaml`
- Jaeger v2/Badger 配置：`deploy/jaeger-config.yaml`
- 真实 Compose 业务、对象存储与遥测验收：`backend/tests/compose_smoke.py`
- 操作手册与故障演练清单：`docs/OPERATIONS.md`
- 评估运行器：`backend/app/evaluation/runner.py`
- 评估报告与 CLI：`backend/app/evaluation/report.py`、`backend/app/evaluation/__main__.py`
- 阶段八专项测试：`backend/tests/test_evaluation.py`
- 售后 Skill 说明与验收参考：`backend/app/skill_assets/after_sales/`
- 演示知识及版本/权限边界数据：`backend/app/services/knowledge_data.py`
- 预算与循环保护：`backend/app/services/harness.py`
- 原固定售后工作流：`backend/app/services/workflow.py`
- 演示订单与政策：`backend/app/services/demo_data.py`
- 后端测试：`backend/tests/`
- 前端工作台：`frontend/src/App.tsx`
- 知识库运营页面：`frontend/src/KnowledgeBase.tsx`
- 浏览器测试：`frontend/e2e/workbench.spec.ts`、`frontend/e2e/knowledge.spec.ts`
- 真实演示录制：`frontend/e2e/demo.recording.ts`、`frontend/playwright.demo.config.ts`、`visual-evidence/after-sales-demo.webm`、`visual-evidence/after-sales-demo.mp4`
- 实际错误、根因与修复记录：`ERROR_LOG.md`

## 配置与运行模式

默认无需额外配置：

```text
AGENT_DATABASE_READY_TIMEOUT_SECONDS=30
AGENT_ORCHESTRATOR=langgraph
AGENT_MODEL_PROVIDER=rules
AGENT_BUSINESS_ADAPTER=local
AGENT_BUSINESS_HTTP_BASE_URL=
AGENT_BUSINESS_HTTP_TIMEOUT_SECONDS=10
AGENT_TOOL_TIMEOUT_SECONDS=10
AGENT_WORKER_MODE=embedded
AGENT_WORKER_POLL_INTERVAL_SECONDS=0.1
AGENT_WORKER_LEASE_SECONDS=15
AGENT_WORKER_COORDINATION_PROVIDER=database
AGENT_OTEL_ENABLED=false
AGENT_OTEL_SERVICE_NAME=proposal-one-agent
AGENT_OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318/v1/traces
AGENT_OTEL_EXPORTER_OTLP_HEADERS=
AGENT_OTEL_SAMPLING_RATIO=1.0
AGENT_OTEL_EXPORT_TIMEOUT_SECONDS=5
```

默认业务适配器为 `local`。设置 `AGENT_BUSINESS_ADAPTER=http` 后，订单与预约操作改走 `AGENT_BUSINESS_HTTP_BASE_URL` 指定的企业业务服务；访问令牌通过 `AGENT_BUSINESS_HTTP_API_KEY` 环境注入，不写入代码或进度文件。HTTP 契约、幂等键与验收要求见 `docs/OPERATIONS.md`。

本地开发默认关闭 OpenTelemetry。启用后，API 和 Worker 进程都会向上述 OTLP HTTP 端点批量导出 Span；该地址必须包含 `/v1/traces`。Compose 默认启用并分别设置 API/Worker 服务名，Collector 地址为 `http://otel-collector:4318/v1/traces`。只启用配置但没有运行 Collector 时，业务仍可执行，导出失败由 SDK 记录，不代表遥测数据已被外部系统接收。

默认 `embedded` 用于单进程兼容运行。开发启动脚本与浏览器测试使用 `external`，由 `python -m app.worker_main` 启动独立 Worker；可通过 `AGENT_WORKER_ID` 指定便于追踪的 Worker 标识。

回退到原固定流程：

```text
AGENT_ORCHESTRATOR=legacy
```

使用 OpenAI 兼容模型规划时，通过环境注入以下配置，不要把密钥写入代码或文档：

```text
AGENT_MODEL_PROVIDER=openai
AGENT_MODEL_BASE_URL=https://你的服务地址/v1
AGENT_MODEL_NAME=你的模型名
AGENT_MODEL_API_KEY=你的密钥
```

默认 `AGENT_EMBEDDING_PROVIDER=none`，仅使用离线 BM25。启用混合检索时需配置：

```text
AGENT_EMBEDDING_PROVIDER=openai
AGENT_EMBEDDING_MODEL_NAME=你的向量模型名
```

向量接口复用 `AGENT_MODEL_BASE_URL`、`AGENT_MODEL_API_KEY` 和模型超时配置。首次启用时会为演示知识建立向量索引；已有无向量数据需要先重建索引。

检查点默认保存在 `backend/checkpoints.db`，可用 `AGENT_CHECKPOINT_DATABASE_URL` 修改。任务业务数据、知识文档与 LangGraph 检查点分别持久化。

业务数据库使用 Alembic 版本管理。本地 API 启动时自动升级 SQLite；独立 Worker 最多等待 `AGENT_DATABASE_READY_TIMEOUT_SECONDS`（默认 30 秒）让数据库到达最新版本。部署 MySQL 等非 SQLite 数据库时，必须先执行 `.venv\\Scripts\\python -m app.migrate upgrade` 并确认 `check` 通过，再启动 API 和 Worker；应用不会在生产型数据库上隐式建表。当前仅完成 MySQL 驱动接入和离线 DDL 验证，真实服务联调仍未完成。

本地 JWT 使用明确的演示默认密钥，生产必须设置高随机性的 `AGENT_JWT_SECRET`；过期时间可通过 `AGENT_JWT_EXPIRE_MINUTES` 调整。不要把真实密钥写入代码或进度记录。

登录限流与登出撤销配置：

```text
AGENT_JWT_EXPIRE_MINUTES=15
AGENT_REFRESH_TOKEN_EXPIRE_DAYS=7
AGENT_AUTH_COOKIE_NAME=proposal_one_refresh
AGENT_AUTH_COOKIE_SECURE=false
AGENT_SECURITY_HSTS_ENABLED=false
AGENT_LOGIN_MAX_FAILURES=5
AGENT_LOGIN_LOCKOUT_MINUTES=5
AGENT_AUTH_STATE_PROVIDER=database
AGENT_REDIS_URL=redis://127.0.0.1:6379/0
AGENT_REDIS_KEY_PREFIX=proposal-one-agent
AGENT_REDIS_TIMEOUT_SECONDS=1
AGENT_ARTIFACT_STORAGE_PROVIDER=database
AGENT_ARTIFACT_FILESYSTEM_ROOT=backend/artifacts
AGENT_ARTIFACT_S3_KEY_PREFIX=agent-artifacts
AGENT_ARTIFACT_STORAGE_TIMEOUT_SECONDS=10
```

同一用户名连续失败达到上限后临时锁定，锁定期内返回 429 与 `Retry-After`；`POST /v1/auth/logout` 撤销当前令牌 `jti` 及其刷新 family，被撤销令牌访问业务接口一律 401。`POST /v1/auth/refresh` 通过 HttpOnly Cookie 原子轮换刷新令牌，旧令牌重放会撤销整个 family 及关联访问令牌。默认状态存于业务数据库；设置 `AGENT_AUTH_STATE_PROVIDER=redis` 后改用多实例共享 Redis，Lua 保证计数原子性，锁定和撤销状态自动过期。Redis 故障时认证接口失败关闭并返回 503，不退回数据库。生产仍需企业身份源、令牌轮换与密钥管理。

Worker 默认使用 `AGENT_WORKER_COORDINATION_PROVIDER=database`。设置为 `redis` 后，租约互斥、所有者校验续租/释放和取消通知使用共享 Redis，复用上述 Redis 连接配置；数据库仍是任务状态、工具回执与业务副作用的权威来源。取消、拒绝确认与人工接管都会发布带 TTL 的取消信号，Worker 心跳发现后停止续租，协作式工具取消边界保持不变。API 与独立 Worker 启动均检查 Redis 可用性，运行故障不会静默退回数据库协调。

本地 Artifact 默认使用 `database` 保持原行为，Compose 默认使用 `s3` 和私有版本化 MinIO 兼容 Bucket。`filesystem` 模式通过 `AGENT_ARTIFACT_FILESYSTEM_ROOT` 配置共享可写目录；`s3` 模式必须设置 `AGENT_ARTIFACT_S3_BUCKET`，可选 `AGENT_ARTIFACT_S3_REGION`、`AGENT_ARTIFACT_S3_ENDPOINT_URL` 和 `AGENT_ARTIFACT_S3_KEY_PREFIX`。S3 凭据使用 AWS 标准环境变量或凭据链，不在进度文件记录密钥。文件与 S3 对象正文由备份格式 v2 单独保存到 `artifacts/`，与双库文件共用同一清单校验；真实 MinIO 对象备份恢复已验证，生产仍需配置高可用和异地备份，并在严格一致恢复点要求下停止 API/Worker。

## 已安装环境

- 后端虚拟环境：`backend/.venv`
- Python 依赖：FastAPI、SQLAlchemy、Alembic、PyMySQL、Redis、boto3、Pydantic、HTTPX、LangGraph、SQLite Checkpointer、PyJWT、Python Multipart、Uvicorn、OpenTelemetry SDK、OTLP HTTP Exporter、Pytest、FakeRedis Lua 等。
- 前端依赖：React、Vite、TypeScript、Lucide React。
- 浏览器验证：Playwright 和 Chromium。

Docker Desktop 与 Docker Engine 29.9.3 已安装并实际运行 Compose；MySQL 8.4、Redis 7、PGSTY Silo（MinIO 兼容）、OpenTelemetry Collector 和 Jaeger v2 均已通过真实容器联调。

## 验证结果

- 后端测试：202 项通过，覆盖阶段二至阶段七既有闭环、阶段八评估与认证安全专项、知识文档管理与并发确认回归、5 项 Alembic 迁移/MySQL 离线 DDL 专项、7 项 Redis 共享认证状态专项、7 项刷新轮换/重放/清理专项、2 项 Web 安全响应头专项、9 项 Redis Worker 协调专项、8 项 HTTP 业务适配器专项、4 项 HTTP Golden Set 真实执行专项、6 项 Artifact 对象存储专项、累计 10 项双库/对象备份恢复专项及 5 项 MySQL 一致备份恢复专项，以及 MySQL 无 RETURNING 事件序号、工具任务行锁顺序、S3 超时迟到写入清理和 7 项主动 HTTP 取消/租约边界回归及 3 项 OTel 采样/认证头专项；Worker 取消传播、短租约终态释放、HTTP 权威验收、刷新并发、过期清理、安全响应头与浏览器环境隔离等修复保持通过（详见 `ERROR_LOG.md`）。
- Golden Set 评估：本地规则模式 25/25 通过（正常 6、边界 3、对抗 6、故障 8、回归 2），结果正确率与轨迹正确率均 100%，引用正确率 100%，人工转接率 4.0%（接管样本）；相对 legacy 基线无回归样本。报告输出至 `backend/.evaluation/evaluation-report.md`（运行产物，已被 gitignore，可用 CLI 重新生成）。
- 检索质量：7/7 通过，版本正确率 100%，越权召回 0。
- 本地压测：16 个混合任务全部到达预期终态，事件序号错误 0，本轮吞吐约 1.21 任务/秒；8 次并发相同幂等键确认仅产生 1 个预约，压测结论通过。真实 MySQL/Redis 的 32 任务混合负载、48 任务故障接管和 tenant-b 8 路确认另见阶段七第十一增量。
- 质量评审：确定性评审 9 项全部通过（FAQ 答案完整性/证据一致性、本地与 HTTP 售后周报质量）；真实模型评审未配置时明确标记未评审，人工校准抽样与一致率计算已就绪。
- Docker 交付物：使用 Docker 29.9.3 完成 MySQL/Redis/MinIO/Collector/Jaeger/backup/migrate/web/api/worker 镜像构建与真实运行；通过完整售后、S3 对象下载/篡改/丢失/停机补偿/备份恢复、Collector 与 Jaeger 双后端 Span 查询、Jaeger Badger 重启持久化、Collector 故障隔离、AG-UI、Trace、刷新/撤销、生产 Chromium、依赖重启及 nginx 动态上游验证。双 Worker 32 任务混合负载与 48 任务故障接管全部符合预期，8 路确认仅一个预约，Redis 停止时认证失败关闭，详见 `docs/OPERATIONS.md`。
- 浏览器端到端测试：16 项通过，覆盖既有业务闭环、Skill 版本、Trace ID、成功/失败可视化时间线、工具故障定位、知识发布/检索/回滚、只读知识库移动端、HttpOnly Cookie 会话恢复、跨标签页协调刷新和退出同步，以及 CSP 响应头、生产 nginx 严格策略、动态 API 解析和恶意文本 XSS 回归；继续使用独立 `backend/.e2e/` 数据库与独立端口（API 8001、前端 5174），与开发环境完全隔离，可重复运行。
- 认证安全专项：数据库模式 7 项通过，覆盖连续失败锁定、锁定期内拒绝正确密码、锁定恢复、计数重置、登出撤销与独立令牌隔离；Redis 模式另有 7 项通过，覆盖跨实例共享、原子计数、TTL 和故障关闭；刷新安全另有 7 项通过，覆盖哈希存储、原子轮换、重放族撤销、数据库/Redis 并发、登出、过期拒绝和过期状态清理。
- 前端 TypeScript 与 Vite 生产构建通过。
- 已验证确认前无退货预约、重复确认不重复预约、不可退货订单不写预约库、失败处理和周报下载；文件/S3 模式下数据库正文为空，预览、验收与下载仍返回相同内容，篡改/丢失拒绝交付，S3 写失败会补偿预约。
- 已检查 1440px 桌面页面和 390px 手机页面；手机业务页与登录页均无页面级横向溢出。
- 页面截图、真实演示视频与交互验证记录：`visual-evidence/visual-evidence.json`、`visual-evidence/after-sales-demo.webm`、`visual-evidence/after-sales-demo.mp4`，包含 FAQ、手机登录错误状态及完整售后录屏。
- 当前没有独立生成的 UI 目标图，因此不声明像素级目标匹配。
- 真实规划模型和向量服务未联调；相关结果来自 HTTP Mock 和确定性替身。

## 启动方式

双击根目录的 `启动开发环境.bat`。

也可以分别启动：

```bat
cd backend
set AGENT_WORKER_MODE=external
.venv\Scripts\python -m uvicorn app.main:app --reload --port 8000
```

另开终端启动 Worker：

```bat
cd backend
.venv\Scripts\python -m app.worker_main
```

再启动前端：

```bat
cd frontend
npm run dev
```

访问地址：`http://127.0.0.1:5173`，使用上述演示账号登录。默认选择 `operator` 可体验完整售后；选择 `viewer` 可查看只读权限与越权提示。

后端健康检查：`http://127.0.0.1:8000/health`；健康检查公开，其余业务端点均需 Bearer 身份。

## 本地备份与恢复

备份格式 v2 同时保存双库与全部 Artifact 正文，并校验数据库元数据、清单和文件 SHA-256；旧 v1 双库备份仍可恢复。文件/S3 恢复要求使用备份时的 provider、目录/Bucket 配置。默认写入新的 `backups/<UTC时间戳>` 目录，也可通过 `--directory` 指定：

```bat
.venv\Scripts\python -m app.backup create
.venv\Scripts\python -m app.backup verify --directory backups\20261112T000000Z
```

两个数据库各自是在线一致性快照，但不是跨库全局事务；如需严格同一恢复点，创建备份前也应停止 API 和 Worker。恢复前必须停止 API 和 Worker，并通过以下命令明确确认：

```bat
.venv\Scripts\python -m app.backup restore --directory backups\20261112T000000Z --yes
```

恢复成功后保留 `.pre-restore-<事务ID>` 旧数据库及旧对象回滚副本，核查无误后可由操作人员另行归档或删除。任一数据库或对象恢复失败会同时回滚双库与已写对象。备份包含业务数据、演示账号哈希和产物正文，应按敏感数据保护，不要提交到版本库；`backend/backups/` 已加入忽略列表。

## 测试命令

```bat
cd backend
.venv\Scripts\python -m pytest -q
```

```bat
cd frontend
npm run build
npm run test:e2e
```

## 评估命令

在 `backend` 目录运行 Golden Set 评估；`--baseline` 会同时运行 legacy 基线并输出对比：

```bat
.venv\Scripts\python -m app.evaluation
.venv\Scripts\python -m app.evaluation --baseline
.venv\Scripts\python -m app.evaluation --baseline --retrieval --loadtest
```

`--retrieval` 运行 7 个检索质量样本；`--loadtest` 运行混合负载与幂等压测，可用 `--loadtest-tasks` 和 `--loadtest-concurrency` 调整规模；`--review` 对真实任务产出的 FAQ 答案与售后周报执行确定性质量评审，`--review-model` 改用真实模型评审（未配置时标记未评审）并输出人工校准抽样规模与一致率。完整验收命令：

```bat
.venv\Scripts\python -m app.evaluation --baseline --retrieval --loadtest --review
```

报告默认写入 `backend/.evaluation/`（JSON 与 Markdown 各一份）。评估使用独立数据库，不会污染开发数据；全部环节通过时退出码为 0，存在 Badcase、越权召回或压测失败时为 1，可接入 CI 作为质量门禁。

## 仍有限制与下一阶段

1. 售后 DAG 的订单与政策读取已并行，写操作保持串行；Worker 已支持 SQLite 持久化队列、租约、过期恢复和独立进程运行。业务、模型与向量 HTTP 请求可由 Worker 心跳主动中止，并区分用户取消与租约失效；普通 Python 函数及 S3 调用仍需扩展主动取消，实测 boto3 `Client.close()` 对阻塞中的 `put_object` 无效。
2. 业务适配器已支持本地 SQLite 与可配置 HTTP 契约，包含严格回执、幂等、权威验收和远程 Saga；但真实订单、库存、工单和审批系统尚未联调，库存/工单/审批适配器也未实现。Saga 当前仅覆盖预约创建后的取消补偿，其他业务操作仍需按可补偿性分别实现。
3. 使用真实 OpenAI 兼容规划与向量服务联调，并按实际能力处理结构化输出和 Embedding 兼容性；失败时明确报错，不静默降级为虚假成功。真实模型接入后需重新运行 Golden Set，并补充 LLM-as-judge 可评审维度与抽样人工校准。
4. Golden Set 已覆盖五类 25 个任务样本（含提示注入、工具超时、Saga、接管、重试及 HTTP 权威验收/故障）及 7 个检索样本，本地混合负载与幂等压测已通过；但仍基于演示语料、确定性 HTTP 替身与本地小规模并发，需扩充真实文档评估集、更多外部依赖故障注入样本，并在生产环境执行灰度与更大规模压测。
5. 当前为本地 OAuth2/JWT 实现，登录限流、登出撤销、短期访问令牌、HttpOnly 刷新 Cookie 和数据库/Redis 原子轮换已完成，并已通过 FakeRedis 与真实 Redis 7 单机验证；生产仍需 Redis 高可用、企业身份源、密钥管理、更细 ABAC、老旧浏览器刷新锁兼容及身份安全评审。`sessionStorage` 中的短期访问令牌仍可能被同源 XSS 读取，不能替代前端安全治理。
6. Alembic 正式迁移、既有 SQLite 基线升级和非 SQLite 启动门禁已完成；真实 MySQL 8.4 业务闭环、双 Worker 并发与故障接管，以及真实 Redis 7 认证和协调均已验证，检查点仍使用 SQLite。Artifact 文件与 S3 适配、真实 MinIO 兼容业务/故障/备份恢复均已验证；MySQL、检查点与 Artifact 的停写一致备份恢复已实现并通过真实恢复演练，生产高可用与异地容灾仍待实现。
7. Docker Compose 的 MySQL/Redis/MinIO/Collector/Jaeger 完整拓扑已完成真实构建、业务闭环、多 Worker、生产浏览器及重启恢复验证，操作手册已同步；GitHub Actions 云端四个质量门禁均已通过，生产灰度与更大规模压测未执行。本地 SQLite 双库与 Artifact 备份恢复及故障回滚已演练，MySQL、检查点与 Artifact 的停写一致恢复也已自动化并验证，生产异地备份仍待实现。OpenTelemetry 已完成内存导出、真实 Collector 与 Jaeger v2 的完整父子链路/接收/持久化/故障隔离验证，应用侧比例采样和 OTLP 认证请求头已配置；Collector 接收端鉴权、生产采样策略和分布式 Trace 存储仍待接入。
