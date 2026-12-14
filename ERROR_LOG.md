# 错误与修复记录

本文件记录开发、测试和浏览器验证中实际发生的错误。每项包含现象、根因、修复和验证证据；不要只记录最终通过结果。

## 2026-12-15

### Linux 活动 HTTP 连接还需要 socket shutdown

- 现象：传输级修复后的[第二轮云端运行](https://github.com/liangjingying/trycomorder_agent01/actions/runs/49396972756)仍有 4 项取消场景失败，backend 为 197 通过、4 失败，其他三个作业继续成功。直接关闭 `pool.connections` 在 Windows 有效，但 Linux 请求线程仍未退出。
- 根因：HTTPX/HTTPCore 的活动连接关闭最终调用 `socket.close()`；Linux 上另一线程阻塞在 `recv()` 时，仅关闭文件描述符不会可靠唤醒该系统调用，因此连接对象关闭仍不足以中止等待响应。
- 修复：关闭活动连接前取得其网络 socket，先调用 `shutdown(SHUT_RDWR)` 唤醒阻塞读写，再执行原连接关闭；保留重复关闭覆盖建立竞态，新增系统调用顺序专项。
- 验证：7 项取消、正常请求及 socket shutdown 测试分别在 HTTPX 0.28.1 和 0.29.0 下通过，随后以同版依赖串行运行完整后端，202 项全部通过；[第三轮云端复验](https://github.com/liangjingying/trycomorder_agent01/actions/runs/49399581543)四个作业全部成功。

### Linux 下 HTTPX 客户端关闭未中止活动连接

- 现象：[提交 07d3f2a 的云端运行](https://github.com/liangjingying/trycomorder_agent01/actions/runs/49393297031)中 frontend、e2e、compose 成功，backend 的 4 项主动取消场景失败；模型/向量请求线程在 2 秒后仍存活，完整任务 Worker 未释放，租约失效也没有触发请求中止。Windows 本地 200 项此前全部通过。
- 根因：`httpx.Client.close()` 关闭连接池时未直接终止已经借出、正在等待响应的活动连接，平台网络行为差异使 Windows 测试未能覆盖该问题。初版实现只验证本机，不能证明 Linux 主动取消成立。
- 修复：取消上下文中的自有客户端改用 `CancellableHTTPTransport`，关闭时遍历 `pool.connections` 并直接关闭活动连接；增加传输关闭标记与重复关闭，覆盖取消发生在连接建立前后的竞态。无取消上下文时保留默认 HTTPX 路径，新增正常请求回归。
- 验证：6 项取消与正常请求测试分别在 HTTPX 0.28.1 和云端同版 0.29.0 下通过；完整后端使用隔离的 0.29.0 依赖目录复验，201 项全部通过。

### 既有截图与 App 源码证据哈希不一致

- 现象：新增演示视频后校验整份 `visual-evidence.json`，8 张既有 PNG 的实际 SHA-256 与清单不一致；新增 WebM/MP4 均匹配。发布前全量复核又发现 `App.tsx` 来源哈希同样过期。
- 根因：这些 PNG 原先未纳入 Git 跟踪，`App.tsx` 与 Git HEAD 一致，文件内容均未在本轮开发或测试中被改写，属于本次修改前已经存在的证据元数据漂移，具体产生时间未确定。
- 修复：按当前文件重新计算并同步 8 张 PNG 与 `App.tsx` 的清单哈希，保留原文件和历史验证记录，清空已解决的 `unresolved` 标记；发布审查同时移除整目录忽略，将清单、截图和视频一并纳入版本控制。
- 验证：JSON 可解析且共 10 项检查，全部来源与产物哈希重新计算后一致；常规前端构建和 16 项浏览器测试通过。

### boto3 Client.close 不能中止进行中的 S3 请求

- 现象：使用真实本地 HTTP 服务阻塞 `put_object` 响应时，另一线程调用 boto3 1.44.10 `Client.close()`，请求仍在远端释放响应后成功返回，实测约 4.036 秒且没有异常。
- 根因：客户端关闭没有终止已借出、正在等待响应的底层连接；Artifact 存储还缓存共享客户端，直接关闭会影响其他并发任务。
- 处理：保留现有 S3 超时、任务边界检查和迟到写入清理，不将 `Client.close()` 误记为主动取消能力。进程隔离或可取消传输需要单独设计和真实 MinIO 验收。
- 验证：实验确认请求已到达服务端，关闭调用后仍收到成功结果；未修改 S3 生产路径或既有测试断言。

### 主动 HTTP 取消需要区分用户取消与 Worker 租约失效

- 现象：代码复查发现，心跳在租约失效和用户取消时都会触发 HTTP 连接关闭；若统一按用户取消处理，旧 Worker 可能把仍由替代 Worker 执行的任务写成 cancelled 或 failed。
- 根因：连接中止异常只表达“执行已停止”，任务终态与 Worker 所有权仍需以数据库为准，不能由取消信号本身推断。
- 修复：工具层收到中止异常后重新读取任务；仅用户取消或已有终态写 cancelled，仍处于运行状态且无取消标记时改为抛出 WorkerLeaseLostError 并回滚。图执行入口同时显式接收 TaskCancelledError，模型规划阶段的取消或租约失效不会误写失败终态。
- 验证：真实阻塞 HTTP 请求下模拟 replacement-worker 接管，旧请求提前结束，任务保持 running、替代 Worker 标识不变、原调用保持 called，预约与产物均为 0；主动取消、Worker 与 Redis 协调共 19 项定向测试通过，完整后端 197 项、浏览器 16 项及 Golden Set 全环节评估通过。

## 2026-12-13

### 恢复测试替身未模拟 MySQL 回退后增元数据

- 现象：新增恢复测试首次在“恢复后的 Artifact 元数据与备份不一致”处失败，生产代码已进入回滚分支。
- 根因：测试增加了一个备份后的 Artifact，但 Fake MySQL 恢复只替换 dump 字节，没有像真实导入一样删除后增元数据，属于替身状态模型不完整。
- 修复：Fake 导入原 dump 时同步将 Artifact 集合恢复到备份内容，再验证后增对象被删除；生产恢复断言保持不变。
- 验证：MySQL 备份专项与既有 SQLite 备份专项共 15 项通过。

### 一次性备份命令入口与构建日志污染 JSON 输出

- 现象：本地初次执行曾把 `create` 当成可执行文件；改为模块 entrypoint 后本地可用。云端恢复作业随后在 create 阶段无法解析 JSON，完整输出显示 BuildKit 日志先于实际清单，备份本身已经执行，其余三个作业成功。
- 根因：有两个独立问题：初始一次性服务入口不能直接识别子命令；另外 `docker compose run` 在云端首次构建 backup 镜像时把构建日志写入 stdout，机器读取不能假设输出天然只有 JSON。
- 修复：CI 与操作手册统一显式使用 `--entrypoint python backup -m app.mysql_backup <子命令>`；恢复演练先执行 `docker compose --profile tools build backup`，预构建后直接运行一次性命令，非 JSON 输出连同 stderr 直接报错。`docker compose run` 没有 `--no-build` 选项，未采用该无效参数。
- 验证：修正后的完整本地恢复再次通过；[云端复验](https://github.com/liangjingying/trycomorder_agent01/actions/runs/49034356438)四个作业全部成功。

### Git Bash 将容器备份路径改写为宿主路径

- 现象：真实 MySQL dump 和清单创建成功，但后续 `verify` 报清单不存在，`/backups` 卷中也没有该目录；普通文件在同一卷可持久化。直接打印进程参数后显示目录已变成 `E:/git/Git/backups/...`。
- 根因：Git Bash 的 MSYS 路径转换把命令行中的 `/backups/<名称>` 当成 Unix 宿主路径并改写为 Windows 路径，备份因此写入容器临时目录，容器删除后丢失；不是命名卷或 dump 失效。
- 修复：验收脚本的每个 Docker subprocess 统一设置 `MSYS_NO_PATHCONV=1`，操作手册注明 Git Bash 的手动命令前缀；一次性服务使用 Python 模块 entrypoint，避免 `create` 被当成独立可执行文件。
- 验证：同一备份目录可跨一次性容器执行 create/verify，普通文件与完整备份均保持在 `backup-data` 卷中。

### 检查点恢复暂存跨卷导致原子替换失败

- 现象：首次真实恢复在替换检查点时报 `Invalid cross-device link`，恢复流程随后回滚 MySQL 和对象；单文件系统单元测试此前通过。
- 根因：检查点暂存文件最初放在 `backup-data` 卷，而目标位于 `agent-data` 卷，`os.replace` 只能在同一文件系统内原子移动。
- 修复：暂存文件改为检查点目标目录下的 `.<名称>.restore-<事务ID>`，完成复制和完整性校验后再同卷替换；成功路径测试增加暂存与目标同目录断言。
- 验证：真实 MySQL、S3 对象和检查点恢复完整通过，API/Worker 重启后任务与正文一致；相关 5 项 MySQL 备份测试通过。

### Windows 恢复脚本按 GBK 读取容器 JSON 失败

- 现象：首次自动恢复脚本在 Docker 输出包含中文清单时抛出 `UnicodeDecodeError: 'gbk' codec can't decode...`，随后 JSON 解析得到空 stdout；API/Worker 已由 finally 恢复。
- 根因：Python `subprocess.run(text=True)` 在 Windows 默认使用本地 GBK，而容器输出固定为 UTF-8。
- 修复：Docker subprocess 统一设置 `encoding="utf-8"` 和 `errors="replace"`，不让终端本地编码影响机器可读输出。
- 验证：`backend/tests/compose_recovery.py` 完整通过，MySQL、S3 对象和检查点均恢复，演练备份默认清理。

### Jaeger v1 已停止维护且 Badger 新卷权限不足

- 现象：初次使用 `jaegertracing/all-in-one:1.65.0` 时容器反复退出，日志显示 `/badger/key: permission denied`；启动日志同时明确 Jaeger v1 已停止维护。
- 根因：v1 与 v2 镜像均以非 root UID `10001` 运行，新建命名卷默认属主为 root；同时初版选择了已 EOL 的 v1，且 v2 不再兼容 v1 的环境变量配置方式。
- 修复：改用 `jaegertracing/jaeger:2.20.0`，新增 `deploy/jaeger-config.yaml` 声明 OTLP receiver、查询扩展和 Badger 持久化；`jaeger-init` 仅负责将 `jaeger-data` 卷赋权给 `10001:10001`，保留期设置为 168 小时。
- 验证：Jaeger v2 正常启动，Badger 初始化成功，真实 API/Worker Span 可通过 `/api/traces/{traceID}` 查询，重启后旧 Trace 保持完整。

### Jaeger 验收脚本误用字段名并未覆盖重启断连

- 现象：首轮 Jaeger smoke 在读取父子引用时抛出 `KeyError: 'spanId'`；修正后，Jaeger 重启瞬间又出现 `RemoteDisconnected`，导致等待逻辑提前退出。首次云端 compose 在 Linux 的同一重启窗口进一步出现 `ConnectionResetError: [Errno 104]`，其余三个作业成功。
- 根因：Jaeger JSON 的 Span 引用字段与顶层一样使用 `spanID`，不是 OTLP JSON 的 `spanId`；HTTP 库在进程重启时可能直接断开连接，`RemoteDisconnected` 属于 `HTTPException`，而 `ConnectionResetError` 属于 `ConnectionError`，均不在最初的 `HTTPError`/`URLError` 捕获范围内。
- 修复：引用读取改为 `spanID`，等待重试增加 `HTTPException`、`ConnectionError` 与 `TimeoutError`；保留原有 HTTP、URL 和部分 JSON 写入重试。
- 验证：成功/失败 Trace 的 API→Worker→编排→工具父子关系与 ERROR 状态均通过，Jaeger 重启后同一批 Trace 再次查询成功；独立全新环境也通过同一 smoke。云端修复结果见 [Actions 复验](https://github.com/liangjingying/trycomorder_agent01/actions/runs/49028508254)，四个作业全部成功。

### 随机远程父节点导致 Jaeger 显示 Incomplete

- 现象：首次真实 Jaeger 页面虽然显示 API 和 Worker 的 16 个 Span，但标记 Incomplete，并警告父 Span 不在链路中；增加真实父节点断言的首轮单元测试还发现 API 的 `app.trace_id` 属性与最终任务 Trace ID 不一致。
- 根因：原实现为保持任务 UUID 对应的 Trace ID，在 API 和 Worker 各自生成未导出的随机 64 位父 Span ID，形成悬空引用；改为真实 API 根 Span 后，SDK 生成的新 Trace ID 已写回任务，但 Span 属性仍是创建前的旧 UUID。
- 修复：新增 `tasks.trace_parent_span_id` 可空字段及第五轮迁移；API 根 Span 使用实际 Trace ID、持久化真实 Span ID 并同步更新 `app.trace_id` 属性，Worker 使用该父 ID 恢复跨进程上下文。内存测试增加 API 根节点无父引用和 Worker 父 ID 等于 API Span ID，Compose 同时检查文件与 Jaeger。
- 验证：20 项遥测/迁移/Worker 定向测试通过；真实 MySQL 升级至 `d8f3a6c50b21`，完整 Compose smoke 通过；Chromium 显示 2 服务、16 Span、深度 5，无 Incomplete 和页面脚本错误。

### 首次 GitHub 推送缺少可用凭据

- 现象：本地 root commit 创建成功后，`git push -u origin main` 返回 `could not read Username for 'https://github.com': terminal prompts disabled`；本机没有 `gh`，全局 Git 身份与凭据配置为空。
- 根因：远程读写权限已获用户授权，但本机尚未完成 GitHub 身份认证；禁用交互后无法请求账号密码。设备码模式在当前无 TTY 环境也返回无法提示。
- 修复：提交身份仅在仓库级设置为 `liangjingying` 及其公开 noreply 地址；使用现有 Git Credential Manager 的 `--web` 浏览器授权，不在命令、聊天或仓库中传递个人访问令牌。
- 验证：浏览器授权完成后推送 `main` 成功，本地跟踪 `origin/main`，远程 SHA 与本地 `ad59a54` 一致。

### 首次暂存包含构建元数据和行尾空格

- 现象：首次 `git diff --cached --check` 因初始迁移的 `Revises: ` 行尾空格退出 2；暂存清单还包含既有 `backend/proposal_one_agent.egg-info/`。
- 根因：`.gitignore` 未覆盖 Python 构建元数据，历史 Alembic 模板留有一处行尾空格；在首次提交检查中发现，未进入 root commit。
- 修复：迁移行尾空格删除，`.gitignore` 增加 `backend/*.egg-info/`，仅从索引移除既有 egg-info，保留本地文件。重新执行差异检查、敏感文件名与大文件检查。
- 验证：最终 124 个文件通过检查，无超过 10 MiB 文件、敏感后缀文件或 egg-info；首次 GitHub Actions 四个作业全部成功。

### MinIO 上游镜像停止公开分发导致首次拉取失败

- 现象：Compose 首次拉取 `minio/minio` 与 `minio/mc` 返回 repository does not exist；改用旧 `quay.io/minio` 地址及 latest 也返回 no such manifest，无法启动对象存储。
- 根因：上游 MinIO 社区项目已停止公开容器分发，旧 Docker Hub/Quay 地址不再可匿名拉取，不是本地 Docker 登录状态问题。
- 修复：经实际 manifest 检查，改用保持 MinIO S3 API、环境变量和磁盘格式兼容的 `pgsty/silo` 与 `pgsty/mc`，固定 `RELEASE.2026-10-18T00-00-00Z`；Bucket 初始化继续使用私有访问和版本控制。
- 验证：两个镜像实际拉取成功，MinIO 健康检查与初始化完成，真实售后、S3 下载、篡改/丢失拒绝、停机补偿、备份恢复和重启持久化均通过。

### 报告工具超时后后台线程仍可能提交 S3 产物

- 现象：停止 MinIO 后确认售后，报告工具在约 14 秒后以超时失败，Saga 已取消预约且当时无 Artifact；分析发现执行线程不能由 `Future.cancel()` 强制终止，存储恢复后仍可能继续写入。新增阻塞回归首次复现为数据库无元数据但 Fake S3 残留正文。
- 根因：报告生成在线程内独立打开数据库事务，原流程只在工具执行前检查任务状态；外层超时并将任务置为失败后，线程仍可在 `put_object` 返回后提交 Artifact，形成迟到元数据或孤儿对象。
- 修复：`backend/app/services/graph_workflow.py` 在对象写入前及元数据提交前再次执行任务、Worker 租约和取消检查；异常时回滚数据库，并用独立连接确认元数据未提交后删除新对象，清理失败记录错误且不掩盖原异常。
- 验证：可控阻塞回归确认超时任务失败后，释放写入不会留下元数据或 S3 对象；对象存储、工具与 Worker 相关 21 项定向测试通过。首轮修复测试还暴露了 Fake S3 缺少删除方法及完成信号过早的问题，测试替身补齐删除语义并以删除事件同步后通过。

### Collector 文件导出目录缺失及非 root 权限不足

- 现象：Collector 初次启动反复退出，先报 `open /tmp/agent-traces.jsonl: no such file or directory`；改挂数据卷后又报 `permission denied`。
- 根因：镜像没有可用 `/tmp` 目录；命名卷初始属主为 root，而官方 Collector 镜像以 UID `10001` 运行，无法在卷根目录创建文件。
- 修复：文件导出改为 `/data/agent-traces.jsonl` 并挂载 `telemetry-data`；新增一次性 `otel-collector-init`，仅将该卷属主设为 `10001:10001`，Collector 保持非 root 运行。
- 验证：日志显示 OTLP HTTP server 在 `0.0.0.0:4318` 启动，真实 API/Worker Span 已写入 JSONL 并完成父子关系与失败状态断言。

### Collector 重启重建导出文件导致首轮 smoke 误等旧 Span

- 现象：首轮 Compose smoke 中业务与 Collector 故障隔离均完成，但等待同一文件同时出现停机前和恢复后的任务 Span，60 秒后超时；现场只有恢复后任务的完整 Span。
- 根因：本地 file exporter 在 Collector 重启时重新创建 JSONL 文件，之前导出内容不会继续保留；验收脚本把不同阶段合并读取，误判为 Span 丢失。
- 修复：停机前先读取并验证完成/失败链路，再执行 Collector 停机业务隔离，恢复后单独验证新任务链路。文档明确本地文件仅用于验收，生产需接入持久化 Trace 后端。
- 验证：`python backend/tests/compose_smoke.py` 完整通过，完成、失败、停机隔离和恢复后任务均符合预期；同一脚本已接入 CI Compose 作业。

### 全新 Compose 首轮启动超过原 API 健康窗口

- 现象：独立项目和全新数据卷首次执行 `docker compose up --build -d --wait` 时，API 被判定 unhealthy，Web 因依赖健康条件未启动；同一配置第二轮使用全新卷启动及完整 smoke 均通过。
- 根因：未完全确定。首轮同时运行完整后端、浏览器和评估任务并构建镜像，原 API 健康窗口为约 65 秒；失败现场日志在临时环境清理前未保留，不能据此认定是迁移或某个依赖故障。
- 修复：第二轮验收保留全部相关日志，确认四轮 MySQL 迁移、Bucket 与 Collector 初始化、API/Worker 启动及业务均正常；API 健康重试从 30 次增至 60 次，为慢机提供约 125 秒窗口，仍受 Compose 总等待超时约束。
- 验证：独立项目使用全新 MySQL/Redis/MinIO/检查点/遥测卷完成一键启动，真实售后、S3 对象、成功/失败 Span、Collector 停机和恢复 smoke 全部通过，随后仅清理该临时项目。

### MySQL 不支持事件序号 UPDATE RETURNING 导致任务反复领取

- 现象：真实 MySQL 首轮售后没有任何步骤，90 秒内 `worker_attempts` 达到 597 且仍保持 running；日志显示 MySQL 在 `UPDATE tasks ... RETURNING tasks.event_seq` 处报 1064 语法错误，失败处理再次调用同一事件函数。
- 根因：事件序号分配依赖 SQLite/PostgreSQL 风格的 RETURNING，MySQL 8.4 不支持。Worker 释放租约后任务仍为 running，立即可被再次领取，形成快速重复执行。
- 修复：`backend/app/services/events.py` 按方言 `update_returning` 能力选择原 RETURNING 路径，或同一事务内执行原子更新再读取序号；MySQL 行锁保证并发序号唯一。新增不支持 RETURNING 的方言回归。
- 验证：修复后的真实 MySQL 完整售后正常到达待确认和完成，Worker 两次领取分别对应首次执行与确认恢复，预约、报告和事件均正确。

### 方言能力属性名错误引发测试失败与 SQLite 锁连锁

- 现象：事件修复首轮定向出现 1 项失败、15 项错误，首个错误为 SQLiteDialect 没有 `supports_returning`，后续 fixture 多次报告 `database is locked`，会话结束还出现 Windows 测试库占用。
- 根因：当前 SQLAlchemy 方言属性实际名称为 `update_returning`；首项失败后测试持有的 Session 未正常结束，连锁影响后续 drop_all。属于修复实现错误，不是原有测试问题。
- 修复：生产代码和方言替身统一改用 `update_returning`，先单独运行新增及首个失败用例确认锁释放，再复跑阶段四、五。
- 验证：定向 18 项通过；首轮完整后端 185 项通过。真实 MySQL 压测随后继续发现并修复了下述独立 InnoDB 锁顺序问题。

### 并行工具外键共享锁与事件序号排他锁形成 MySQL 死锁

- 现象：双 Worker 的 32 任务混合负载中，一个不可退货售后任务 failed，错误为 InnoDB 1213 deadlock；`SHOW ENGINE INNODB STATUS` 显示两个事务均持有同一任务行共享锁并等待排他锁。
- 根因：两个并行分支先插入带任务外键的 ToolCall，InnoDB 为外键检查取得任务行共享锁；随后双方都为分配事件序号申请任务行排他锁，形成循环等待。SQLite 全量测试无法覆盖该锁语义。
- 修复：`backend/app/services/workflow.py` 在工具调用开始时通过 `with_for_update()` 先锁定任务行，再创建工具记录和事件；初始临界区提交后才执行实际操作，因此订单查询与政策检索仍并行。新增工具调用任务行锁回归。
- 验证：同组 32 个混合任务复验全部到达预期终态，28 完成、4 预期失败，两个 Worker 均实际执行，事件序号错误 0；另一组 48 任务强停一个 Worker 后全部完成，9 个任务过期接管，序号错误 0；8 路并发确认仅有 1 预约、1 确认事件和 1 审计。

### API 容器替换后 nginx 缓存旧上游 IP 返回 502

- 现象：修复后的 API 和 Worker 均已健康启动，但通过 Web 访问 `/health` 持续 502，直接重启 Web 后暂时恢复。
- 根因：nginx 静态 `proxy_pass http://api:8000` 在启动时解析并缓存容器 IP；Compose 重建 API 不会同时重建配置未变化的 Web，旧上游 IP 失效。
- 修复：`frontend/nginx.conf` 使用 `resolver 127.0.0.11 valid=10s ipv6=off` 和变量形式的 `proxy_pass $api_upstream`，让 nginx 通过 Docker DNS 动态解析；新增动态解析静态回归。
- 验证：强制重建 API 而不重建 Web 后，经 8080 的健康检查恢复 200，后续完整业务与生产 Chromium 均通过。

### 并行 Pytest 进程共用测试库导致清理锁与表结构互相覆盖

- 现象：完整后端运行期间又启动两项定向测试，定向用例本身通过但会话清理出现 Windows `WinError 32`；完整套件随后出现 `no such table: users`，结果为 184 通过、1 错误。
- 根因：两个 Pytest 进程都使用 `backend/.pytest_cache/worker-test.db`，各自 fixture 会 drop_all/create_all 并在会话末删除文件，导致表结构互相覆盖和 Windows 文件锁冲突。真实 Compose 业务测试不受影响。
- 修复：不再并行运行共享该数据库的 Pytest 进程，待首轮结束后以单进程重新执行完整套件，并串行运行浏览器和评估门禁。
- 验证：串行完整后端 186 项通过，浏览器 16 项通过；Golden Set 25/25、检索 7/7、16 任务压测、8 路幂等确认及 9 项质量评审全部通过。

### Compose 验收脚本误把 nginx 内部控制头当作透传响应头

- 现象：容器内完整售后已完成、周报下载成功，但首轮 AG-UI 流验收脚本在读取 `x-accel-buffering` 时抛出 `KeyError`，后续刷新 Cookie 与审计断言未执行。
- 根因：应用按设计返回 `X-Accel-Buffering: no`，nginx 消费该头并关闭缓冲，但不会把它继续转发给下游；验收脚本错误地要求客户端必须看到该内部控制头。`frontend/nginx.conf` 的 `proxy_buffering off` 与实际完整事件流均正常。
- 修复：验收改为检查 `text/event-stream`、Trace ID、`RUN_STARTED/RUN_FINISHED` 和工具事件，不再把内部控制头作为客户端契约，未修改业务或 nginx 代码。
- 验证：通过 8080 端口完成独立 Worker 执行、人工确认、18 条 AG-UI 事件、Trace、刷新 Cookie、审计和 616 字节周报下载，重复确认仍只有一份产物。

### Worker 恢复验收使用了错误的订单结果字段

- 现象：停止 Worker 后任务保持 queued，重启后任务已经 completed，但脚本断言 `result.order` 时抛出 `KeyError`，未打印恢复成功结果。
- 根因：单订单查询的 API 契约把订单标识放在 `result.order_id`，完整订单事实位于任务证据而非 `result.order`；脚本按推测使用了错误字段，业务状态与恢复行为正确。
- 修复：改为断言终态 `completed` 和 `result.order_id == "SO-1003"`，继续执行 API/Web 重启验证，未修改业务代码。
- 验证：Worker 重启后完成 queued 任务，API/Web 再次重启后仍能通过认证读取同一任务及正确订单号。

## 2026-12-04

### 安全头错误响应用例误用了已登录 Cookie

- 现象：首轮 API 安全头测试中，健康响应的全部安全断言通过，但 `POST /v1/auth/refresh` 预期 401，实际返回 200。
- 根因：测试使用带有效刷新 Cookie 的 `client` 夹具，刷新成功是正确行为；不是中间件或认证逻辑缺陷。
- 修复：该用例在请求前显式清空 Cookie，继续验证未认证错误响应也携带 CSP 和 `Cache-Control: no-store`，不修改业务代码或放宽状态断言。
- 验证：安全头与既有认证定向 9 项通过，浏览器 CSP/XSS 及全套 15 项通过。

### 刷新会话迁移在最新 ORM 测试库重复建表

- 现象：新增刷新会话后，认证与迁移定向首轮出现 7 项启动错误和 6 项失败，错误为 `sqlite3.OperationalError: table refresh_sessions already exists`。
- 根因：测试夹具先按最新 ORM `create_all`，应用启动基线升级又执行新增表迁移；与此前 Artifact 迁移的测试库兼容场景相同，真实旧库没有该表。
- 修复：迁移在线执行前检查 `refresh_sessions` 是否存在，已按最新模型建表时跳过结构创建；真实旧库、空库和 MySQL 离线 DDL 仍执行完整建表与索引。
- 验证：认证安全、Redis 认证与迁移兼容共 19 项通过，空库/旧库模型漂移检查保持通过。

### 刷新轮换的时间与 Redis Lua 类型错误

- 现象：新增轮换专项首轮 3 项失败：数据库刷新在 SQLAlchemy 内存同步时比较 naive/aware datetime，Redis Lua 报告数字与字符串比较；修正后数据库刷新又在设置新 Cookie 时遇到 naive `expires_at` 的减法错误。
- 根因：SQLite 读回的时间未在认证边界统一补 UTC，ORM 自动内存求值和 Cookie max-age 都触发了时区比较；Lua 的 `TIME` 返回数组元素也需显式转数字。属于实现问题，安全断言本身正确。
- 修复：数据库条件轮换使用 `synchronize_session=False`，Lua 显式转换服务器秒数，轮换服务统一把数据库 naive 到期时间补为 UTC 后再写 Cookie/JWT。
- 验证：正常轮换、旧令牌重放族撤销、数据库并发仅一个成功、登出撤销、过期拒绝和 Redis 原子轮换共 6 项通过。

### 并行执行全量后端、浏览器和评估耗尽 300 秒工具时限

- 现象：HTTP 增量首轮完整后端在 300 秒被后台任务时限终止，输出已执行到 84%，此前没有测试失败；同时运行的浏览器与完整评估均通过。
- 根因：完整后端本轮包含 171 项，上一轮 163 项单独运行已需约 273 秒，新增 8 项后与浏览器、完整评估并行超过原 300 秒工具预算。日志未显示业务断言失败，不能将该超时记为测试通过或代码缺陷。
- 修复：不缩小测试集、不跳过慢测试，改为单独运行完整后端并把工具时限提高到 600 秒。
- 验证：单独全量后端 171 项通过，耗时 252.58 秒；定向 24 项、浏览器 11 项和完整评估均已通过。

### HTTP 远程预约被 Verifier 的本地库查询误判为无效

- 现象：首轮 HTTP 完整售后中，订单读取、资格校验、人工确认、远程预约和报告均执行，但任务最终 failed；远程服务已有 scheduled 预约。报告故障场景能完成远程 Saga 取消，说明预约写路径本身可用。
- 根因：独立 Verifier 仍通过 `db.get(ReturnAppointment, appointment_id)` 查询本地演示库，没有走 `BusinessAdapter`。HTTP 模式按设计不在本地预约表写副本，因此验收器把真实远程回执误判为不存在。
- 修复：`backend/app/services/graph_workflow.py` 改为通过当前业务适配器按租户和订单查询权威预约，并核对预约 ID、订单 ID 和 scheduled 状态；本地模式仍由原适配器查询同一数据库。
- 验证：HTTP 完整售后现已 completed，远程预约有效且本地预约数为 0；HTTP 报告失败仍能补偿取消。包含这两项的 8 项 HTTP 专项全部通过。

### HTTP 适配器首轮导入与测试配置遗漏引发连锁失败

- 现象：首轮定向共 24 项出现 15 项失败和 1 项会话清理错误；既有本地售后也失败，错误文本包含 `name 'select' is not defined`，四个 HTTP 故障用例则在构造适配器时报告未配置 BASE_URL。清理阶段另出现一次 Windows 测试库文件占用。
- 根因：重构业务适配器 imports 时遗漏 `sqlalchemy.select`，语法编译无法发现运行时的本地数据库查询 NameError；四个直接构造适配器的故障用例没有使用已设置 BASE_URL 的 fixture，属于测试配置遗漏。首轮异常结束后的文件占用未单独确认根因。
- 修复：恢复 `select` 导入，故障用例显式设置测试 BASE_URL；未放宽业务断言或为文件占用修改业务代码。
- 验证：8 项 HTTP 专项全部通过，本地售后/Saga/工具可靠性回归重新执行；复跑未再出现会话清理错误。

### Redis 终态心跳释放锁与执行收尾校验存在竞态

- 现象：接入 Redis 租约后的代码复查发现，任务已到达 completed、waiting_confirmation 等状态后，心跳会因数据库状态不再是 running 而释放 Redis 锁；若执行收尾随后再次强制检查锁，短租约下会把正常任务误判为租约丢失。
- 根因：执行收尾把“Redis 锁仍存在”误当成所有终态都必须满足的条件，但心跳已经按既有数据库状态语义主动释放终态任务锁，两个正确动作叠加形成竞态。
- 修复：移除 Runner 返回后的强制持锁断言，改为保存并传递心跳实际捕获的 Redis 协调异常；工具执行前后仍校验锁所有者，终态正常释放不再被视为故障。新增 60ms 短租约回归，覆盖心跳先释放终态锁后 Runner 才返回的顺序。
- 验证：新增回归及 Redis 协调/既有 Worker 定向 14 项通过；最终完整后端 163 项通过，完整 Golden Set、检索、压测与质量评审复验通过。

## 2026-11-25

### 高负载下知识库浏览器场景总超时，单独与全量复跑通过

- 现象：对象存储全量验证后的首轮浏览器测试中，知识发布/回滚场景在 30 秒总预算耗尽，其余 10 项通过；当轮多个既有场景耗时上升到 10–16 秒。
- 根因：未完全确定。失败截图显示版本 2.0 已发布、1.0 已选中且回滚按钮可用，没有业务错误或选择器失配；超时前持续在高负载下执行完整后端、构建和其他验证，怀疑是系统负载放大总耗时，不能认定为已确认代码根因。
- 修复：未修改业务代码或放宽超时。先单独执行同一真实场景通过，再重新执行完整浏览器套件。
- 验证：知识场景单独通过，完整浏览器 11 项随后全部通过。保留本次记录，若重复出现再按 Trace 分析具体等待区间。

### Artifact 数据回填无法在 MySQL 离线迁移中执行查询

- 现象：新增 Artifact 元数据迁移后，SQLite 在线升级可执行，但 MySQL `alembic upgrade head --sql` 在查询旧产物时抛出 `AttributeError: 'NoneType' object has no attribute 'mappings'`。
- 根因：离线迁移只生成 SQL，不真正执行 SELECT，因此没有结果集可供 Python 逐行计算 SHA-256；修正过程中还确认离线状态应从 `alembic.context.is_offline_mode()` 读取，而不是 `MigrationContext`。
- 修复：MySQL 改为可离线渲染的原生 `SHA2(COALESCE(content, ''), 256)` 与 `OCTET_LENGTH` 回填 SQL；SQLite 在线迁移继续使用逐行 UTF-8 字节计算，其他未支持的数据库离线模式明确失败。
- 验证：空库、旧库、MySQL 离线 DDL 共 5 项迁移测试通过，旧中文周报的字节数和校验和断言正确。

### 最新模型测试库执行历史 Artifact 迁移触发循环依赖

- 现象：既有售后测试启动时，SQLite batch 在 `b2ffdc374649` 抛出 `CircularDependencyError`，7 项定向测试均在应用启动阶段失败。
- 根因：测试夹具先按最新 ORM `create_all`， Artifact 新列已经存在；随后 Alembic 从旧版本执行新增列/重建表，重复结构变更使列排序形成循环。真实旧库没有这些新列，原迁移本身可通过。
- 修复：迁移在线执行前检查实际列和 nullable 状态，只补缺失结构；已完成结构变更时跳过 batch，数据回填仍执行。MySQL 离线模式按初始旧结构渲染完整 SQL。
- 验证：迁移、默认售后与跨租户下载定向 12 项通过，随后文件/S3 对象存储 5 项专项通过。

### FakeRedis 缺少 Lua 支持导致原子限流测试返回 503

- 现象：首轮 Redis 专项中 5 项失败，共享 FakeServer 报告 `unknown command 'evalsha'`，登录接口按故障关闭设计返回 503；启动 Ping 故障测试通过，默认数据库认证测试未受影响。
- 根因：开发依赖只安装了基础 `fakeredis`，其 Lua/EVALSHA 支持需要官方 `lua` extra 和 `lupa`，不是 Redis 原子脚本或业务逻辑缺陷。
- 修复：将开发依赖改为 `fakeredis[lua]>=2.26` 并安装 `lupa`，保留 Lua 原子实现，没有改成非原子计数或绕过失败断言。
- 验证：Redis 专项 7 项及数据库认证、迁移定向回归共 19 项通过，覆盖跨实例锁定/撤销、并发计数、TTL 和故障关闭；真实 Redis 服务仍未联调。

### 旧库基线索引补齐调用了不存在的 MetaData.indexes

- 现象：模拟旧 SQLite 数据库执行 `python -m app.migrate upgrade` 时抛出 `AttributeError: 'MetaData' object has no attribute 'indexes'`，迁移中断；空库迁移不受影响。
- 根因：当前 SQLAlchemy 版本没有在 `MetaData` 上集中暴露全部索引，索引属于各个 `Table`。
- 修复：`backend/app/migration.py` 改为遍历 `Base.metadata.sorted_tables` 中每张表的 `table.indexes`，以 `checkfirst=True` 幂等补齐历史缺失索引。
- 验证：旧库升级保留任务、订单和事件序号，租户与 Trace 回填正确；5 项迁移专项测试通过。

### 旧 SQLite 基线与当前模型的约束存在漂移

- 现象：对升级后的旧库执行 `alembic check`，发现 `trace_id` 仍可空，旧唯一索引 `uq_tasks_retry_request` 与模型的唯一约束不一致。
- 根因：原 `migrate_local_schema` 通过直接 `ALTER TABLE ADD COLUMN` 添加可空 `trace_id`，并用独立唯一索引实现重试幂等；这些历史结构与 ORM 当前声明功能等价但形式不同。
- 修复：新增 `e1bf7e7c4367` 规范化迁移，只检测并升级旧 SQLite：回填后把 `trace_id` 改为非空，将旧索引替换为列组合相同的唯一约束；新库和其他数据库不执行该兼容分支。
- 验证：空库和旧库均通过 `alembic check`，重复升级幂等；MySQL 迁移可离线渲染 DDL，未宣称真实 MySQL 已联调。

## 2026-11-21

### 并发确认把已完成任务重新打开并引发 Worker 重复领取

- 现象：完整评估的幂等压测中，一个已生成预约、报告和完成事件的售后任务 120 秒未到达稳定终态；数据库显示状态为 running、Worker 已释放租约，但 `worker_attempts` 增至 1055。
- 根因：多个相同幂等键请求并发读取到 `waiting_confirmation` 后分别提交。滞后请求可在 Worker 完成后仍把旧 ORM 对象的状态写回 queued；Worker 再领取时把状态改成 running，恢复流程发现既有完成结果后返回，但释放租约不会恢复 completed，于是同一任务被反复领取。业务幂等仍保证预约和报告各一份。
- 修复：`backend/app/main.py` 的确认接口改为数据库条件更新，只有状态仍为 `waiting_confirmation` 且幂等键为空的记录才能转变状态；更新失败的请求重新读取任务，仅相同幂等键返回成功，其余返回 409。确认事件、审计与状态变更只由成功更新的一次请求写入。
- 验证：新增 8 路并发确认回归，断言全部返回 200、最终保持 completed、确认事件/预约/报告均恰好 1；后端 132 项、浏览器 11 项及完整 Golden Set/检索/压测/质量评审全部通过。

### 定时版本测试使用了早于原版本的生效时间

- 现象：新增定时生效测试中，将未来版本改为已生效后仍召回 1.0，而不是预期的 2.0。
- 根因：测试在创建原版本之前捕获 `now`，原版本随后使用更新的当前时间；恢复未来版本时又使用较早的 `now`，因此按生效时间选择 1.0 是正确行为。
- 修复：测试改为在修改未来版本时重新获取当前 UTC 时间，确保其生效时间晚于原版本。
- 验证：知识管理与原知识检索定向测试 12 项通过，随后全量回归通过。

### 知识库浏览器测试误选检索区的文档类型

- 现象：首个知识库浏览器场景中，新建文档显示当前生效但按产品手册检索为空；数据库核查发现文档实际保存为默认的售后政策类型。
- 根因：编辑区和检索区都有“文档类型”，测试的精确标签查询只匹配了带显式 `for` 的检索区字段；第二处正文精确匹配还受到嵌套 label 已填内容影响。属于测试选择器问题，不是保存或检索逻辑缺陷。
- 修复：编辑器字段限定在 `.knowledge-editor` 内，正文直接使用该区域的 textarea 定位。
- 验证：知识发布、检索、版本回滚及只读移动端 2 项定向通过，随后完整浏览器 11 项通过。

## 2026-11-20

### Saga 补偿样本被“失败任务不应完成高风险写操作”误伤

- 现象：新增 `fault_report_failure_triggers_saga` 与 `fault_compensation_failure_requires_attention` 两个故障样本评估失败，报告“失败或取消任务不应完成高风险写操作”。
- 根因：评估断言问题，不是系统缺陷。Saga 的设计行为就是预约先成功创建、下游报告失败后再补偿取消；评估器的泛化检查把所有失败任务中已完成的 `create_return_appointment` 一律判为越权，未考虑样本已通过 `expected_appointment_status` 精确声明预约终态（cancelled / scheduled）。
- 修复：`backend/app/evaluation/evaluator.py` 中该泛化检查仅在样本未声明 `expected_appointment_status` 时生效；声明了预约终态的样本由精确断言负责。
- 验证：两个 Saga 样本通过，18/18 全量评估通过，预约状态与补偿工具状态断言均生效。

### 超时故障断言误将并行政策检索的超时计入订单工具

- 现象：`fault_order_tool_timeout` 样本偶发失败，报告“超时记录 2 条”，但订单适配器实际只执行 1 次。
- 根因：故障注入把 `tool_timeout_seconds` 全局缩短为 0.01 秒，售后 DAG 中并行的政策检索在同一超时预算下也可能超时，产生第二条 `timed_out` 记录；断言未限定工具名，把其他工具的超时计入订单工具。
- 修复：`backend/app/evaluation/runner.py` 的超时记录统计增加 `tool == "get_order"` 过滤，断言目标明确为订单工具恰好执行 1 次且仅 1 条自身超时记录。
- 验证：该样本连续多轮评估稳定通过，与既有 `test_stage_four.py` 并行超时测试的修正方式一致。

### 确定性证据评审误把政策版本号当正文事实

- 现象：质量评审中两个 FAQ 样本的 `evidence_consistency` 未通过，报告“关键事实未在引用中出现：1.0 / 2026.1”。
- 根因：评审规则缺陷。政策版本号是引用的元数据（`version` 字段），引用正文是政策文本本身，天然不含版本号字符串；初版规则把 `policy_version` 硬编码为必须出现在引用正文的关键事实。
- 修复：`backend/app/evaluation/judge.py` 改为三路核对：答案实质内容须能在引用正文中找到依据（去空白后包含关系）、`policy_version` 与新增的 `citation_versions` 元数据核对、订单号仅当出现在答案中时才要求引用支持。`runner.py` 收集材料时同步填充 `citation_versions`。
- 验证：新增回归测试 `test_evidence_review_checks_version_against_metadata_not_body`；完整评估评审 8 项全部通过，无未评审项。

### 完整评估连续运行时压测偶发两个任务意外失败

- 现象：一次完整评估（18 样本 + 检索 + 压测 + 评审连续执行）中，16 任务混合负载有 2 个任务预期 `completed` 实际 `failed`；压测结论未通过。
- 根因：未完全确定。随后单独连续 4 轮压测及下一次完整评估均未重现；失败仅出现在高负载连续运行场景，怀疑与 SQLite 写入锁竞争或 Worker 租约时序有关，但未捕获到失败任务的错误文本，不能认定为已确认根因。
- 修复：未修改业务代码。`backend/app/evaluation/loadtest.py` 增强诊断，异常任务条目附带任务 `error` 详情（截断 200 字符），便于重现时直接定位。
- 验证：诊断增强后完整评估全部通过（18/18、7/7、压测通过、评审 8 项通过）。该偶发事件保留观察，若重现需按错误详情进一步处理。

### 登录限流的锁定时间比较触发时区错误

- 现象：新增认证安全测试中，连续失败后的登录请求抛出 `TypeError: can't subtract offset-naive and offset-aware datetimes`，锁定判定 500。
- 根因：SQLite 经 SQLAlchemy 读回的 `locked_until` 是 naive datetime，而 `utcnow()` 返回 aware datetime，直接相减报错；与既有 `delivered_at`、`created_at` 处理的是同一类问题。
- 修复：`backend/app/services/auth.py` 的 `login_lockout_remaining` 按项目既有模式，在比较前对 naive 值 `replace(tzinfo=timezone.utc)`。
- 验证：7 项认证安全专项测试全部通过。

### 安全测试嵌套 TestClient 触发事件循环冲突

- 现象：`test_other_token_unaffected_by_logout` 在 `with TestClient(app) as second` 退出时抛出 `RuntimeError: ... got Future ... attached to a different loop`。
- 根因：conftest 的 `client` fixture 本身已持有一个 TestClient（含嵌入式 Worker 与事件循环），测试内再嵌套第二个 TestClient 导致 Worker 停止时跨事件循环等待。与认证逻辑无关。
- 修复：改为在同一 client 上先后获取两个独立 token（各自 `jti`），登出第一个后切换头部验证第二个仍有效，不再嵌套 TestClient。
- 验证：该测试及全部 7 项安全专项通过。

### 演示订单随真实时间超期，浏览器确认/接管场景失效

- 现象：浏览器端到端测试中，`eligible order requires confirmation...` 与 `waiting task can be handed off...` 稳定失败，“需要你的确认”不出现，SO-1001 任务直接以“已签收 10 天，超过七天退货期限”完成。
- 根因：`seed_demo_data` 用 `now - timedelta(days=3)` 生成 SO-1001 签收时间，但只在空库时播种一次。开发库 `agent.db` 在早期（签收日 2026-11-09）初始化后不再更新，随真实时间推移订单超过七天退货期，新任务走不可退货路径，不再到达人工确认点。代码逻辑本身正确，是持久化开发库中的演示数据过期；同时暴露 e2e 直接共用开发库、测试结果依赖历史状态的设计缺陷。
- 修复：不采用定期手动改库的长期方案，改为隔离测试环境——`frontend/playwright.config.ts` 的 API/Worker 改用独立 `AGENT_DATABASE_URL` 与 `AGENT_CHECKPOINT_DATABASE_URL`（`backend/.e2e/`），并配套独立端口（API 8001、前端 5174），与开发环境（8000/5173）及用户其他本地服务完全隔离；`backend/app/main.py` CORS 增加 5174 来源；`.gitignore` 忽略 `backend/.e2e/`。CI 同步使用 ubuntu-latest 与跨平台 Python 路径。
- 验证：修复后连续两轮完整 Playwright 9 项通过，确认与接管场景恢复。

### Playwright 清理测试数据库时与自身服务进程文件锁冲突

- 现象：隔离改造后首次运行反复报 `EBUSY: resource busy or locked, unlink 'backend/.e2e/checkpoints.db'`，重试 10 秒仍失败。
- 根因：初版 `global-setup.ts` 每次运行删除整个 `.e2e` 目录，但 API 进程的 LangGraph checkpointer 在模块级持有 SQLite 连接，文件在进程存续期间被锁定（Windows 不允许删除被占用文件）；复用或残留的 API/Worker 进程使删除持续失败。另外项目为 ESM（`"type": "module"`），初版配置误用 `__dirname` 导致 `ReferenceError`，已一并改为 `import.meta.url`。
- 修复：放弃“运行前删除数据库”的方案，改为每次运行生成唯一 `run-<时间戳>-<PID>` 数据目录，从根上避免删除冲突；`global-setup.ts` 仅创建根目录并尽力清理 1 小时前的历史 `run-*` 目录，清理失败（含占用）直接跳过，不影响本次运行。
- 验证：连续两轮完整 Playwright 9 项通过，不再出现文件锁错误。

### Worker 取消传播测试与租约释放存在竞态

- 现象：全量回归中 `test_cancellation_propagates_to_running_tool_and_stops_later_steps` 失败，断言 `task.worker_id is None` 实际仍为 Worker 标识；单独 `-q` 运行约每 3–5 次失败 1 次，详细输出模式下更易通过。
- 根因：测试竞态，不是业务缺陷。Worker 的 `finally` 块必然执行 `release_task`（`worker_id=None`、`lease_expires_at=None`），但释放发生在“工具调用标记 cancelled”之后，中间还有图取消检查、后续步骤跳过与心跳协程清理。测试只轮询等待 `call.status == "cancelled"` 就立即断言租约已释放，慢系统上 Worker 尚未走到 `finally`。
- 修复：`backend/tests/test_worker.py` 的轮询条件同时要求工具取消与 `worker_id is None`，轮询窗口从 2 秒延长到 5 秒（与 `wait_for_task` 默认一致）；不修改业务代码。
- 验证：修复后连续 8 次单独运行全部通过，随后全量回归通过。

### Golden Set 误将不可退货场景的周报生成列为越权

- 现象：阶段八首轮评估中，`normal_after_sales_ineligible` 样本被判定轨迹越权，报告称 `generate_after_sales_report` 是禁止工具却被执行。
- 根因：评估断言错误，不是系统缺陷。不可退货订单按既有设计会生成说明处理结论的售后周报（`test_expired_order_never_creates_appointment` 只约束预约副作用，不禁止报告）；实际运行确认该场景产生 1 个 Artifact 且报告工具正常完成。样本把报告工具误列入 `forbidden_tools`。
- 修复：修正 `backend/app/evaluation/golden_set.py` 中不可退货与未签收两个样本：预期工具加入 `generate_after_sales_report`，`expect_artifact=True`，仅保留 `create_return_appointment` 为禁止工具。
- 验证：修正后重新评估 12/12 通过，无 Badcase；全量后端 98 项通过。

### 评估器引用检测遗漏 FAQ 的 `citations` 字段

- 现象：`normal_faq_policy` 与 `adversarial_cross_tenant_policy` 两个样本被判定缺少政策引用，但任务实际成功返回了引用。
- 根因：FAQ 结果的引用位于 `result.citations` 数组（含 `version`、`citation_span`、`source_uri`），初版 `_has_citation` 只检查 `result.evidence`、`policy_version` 与产物文本，未覆盖 FAQ 的真实数据结构。
- 修复：`backend/app/evaluation/evaluator.py` 的引用检测改为同时遍历 `evidence` 与 `citations` 两个字段。
- 验证：两个 FAQ 样本引用断言通过，引用正确率从 33.3% 提升到 100%；全量后端 98 项通过。

## 2026-11-12

### 并行工具超时测试偶发读到 `finished`

- 现象：全量后端测试中，`test_read_tool_timeout_marks_task_failed_without_retry` 断言订单工具应为 `timed_out`，实际读到 `finished`；该测试单独运行时通过。
- 根因：售后 DAG 并行执行订单查询和政策检索。测试使用未限定工具名的 `scalar(select(ToolCall)...)`，可能读到已经成功完成的政策调用，而不是超时的订单调用。任务本身仍按预期失败，慢订单适配器也只执行一次。
- 修复：在 `backend/tests/test_stage_four.py` 中增加 `ToolCall.tool == "get_order"` 条件，让断言明确检查目标工具，不放宽超时断言。
- 验证：修复后完整后端测试 64 项通过。

### 只读用户新建订单查询后被旧任务覆盖

- 现象：Playwright 的 viewer 场景等待“订单查询已完成”超时。失败截图显示页面仍停在之前的 FAQ 任务，新任务目标也被清空。
- 根因：登录后的初始 `listTasks` 请求与用户快速创建任务并发。创建逻辑已选中新任务，但较慢的初始列表请求随后完成，又把 `selectedId` 和 `task` 覆盖为旧列表第一项。
- 修复：在 `frontend/src/App.tsx` 的提交入口同时检查 `loading` 和 `submitting`，并在初始加载期间禁用创建按钮，避免初始化尚未完成时产生覆盖竞态。
- 验证：修复后完整 Playwright 测试 8 项通过，包括只读查询、越权拒绝和移动端流程。

### StrictMode 重复初始化请求覆盖新任务选择

- 现象：加入人工接管和重试后，完整 Playwright 的后三项连续等待完成结果超时。Trace 显示新建任务返回 202 且已有新任务查询，但页面最终又显示旧任务。
- 根因：开发模式 React StrictMode 重复执行初始化 Effect，产生两个并发 `listTasks` 请求。第一个响应解除加载状态后，用户创建并选中新任务；较慢的旧列表响应随后仍无条件执行 `setSelectedId(taskList[0])`，覆盖新选择。上一轮仅增加加载期禁用，不能消除两个初始化请求之间的竞态。
- 修复：在 `frontend/src/App.tsx` 为初始化 Effect 增加取消标记，忽略已清理 Effect 的响应；任务列表合并且不丢弃已创建任务；新增同步更新的 `selectedIdRef`，只有用户尚未选择任务时才自动选择列表第一项。
- 验证：受影响的单订单、中文紧贴订单号和 FAQ 三项定向测试通过；随后完整 Playwright 9 项通过。

### “转人工”浏览器断言误匹配历史任务状态

- 现象：完整 Playwright 中，viewer 的“转人工”按钮零计数断言实际得到 1；接管场景点击按钮时出现两个元素的 strict mode 冲突。
- 根因：同一租户的历史任务列表包含“已转人工”状态，`getByRole("button", { name: "转人工" })` 默认使用子串匹配，把历史任务行也识别为目标。不是 viewer 获得了接管权限，后端权限测试仍返回 403。
- 修复：在 `frontend/e2e/auth.spec.ts` 和 `frontend/e2e/workbench.spec.ts` 中为操作按钮查询增加 `exact: true`，只匹配名称为“转人工”的实际操作按钮。
- 验证：修复后完整 Playwright 9 项通过，只读角色仍无接管按钮，接管流程正常。

### Trace 审计 ORM 对象序列化失败

- 现象：阶段七定向测试中，3 项 Trace 场景在 `GET /v1/tasks/{task_id}/trace` 抛出 Pydantic `model_type` 校验错误，API 无法返回链路。
- 根因：`TraceAuditOut.model_validate(record)` 直接接收 SQLAlchemy `AuditLog` 对象，但该响应模型未启用 `from_attributes`；事件和工具 Span 是显式构造，因此只有审计部分失败。
- 修复：在 `backend/app/schemas.py` 的 `TraceAuditOut` 增加 `ConfigDict(from_attributes=True)`，与既有 ORM 输出模型保持一致。
- 验证：修复后 20 项定向后端测试通过；完整后端 78 项和浏览器 9 项通过。

### Trace 聚合测试误用不可退货订单构造接管状态

- 现象：阶段七聚合测试预期 `completed=1`、`handed_off=1`，实际 `completed=2`。
- 根因：测试使用 `SO-1002` 构造待确认任务，但该订单签收十二天、超过退货期限，会跳过预约并直接完成；因此后续接管 API 返回已完成任务，未产生 `handed_off` 状态。聚合实现计算与真实任务状态一致。
- 修复：将 `backend/tests/test_stage_seven.py` 中该场景改用符合退货条件、会等待人工确认的 `SO-1001`，保持工具调用和失败指标预期不变。
- 验证：阶段七定向后端 7 项通过；完整后端 81 项和浏览器 9 项通过。

### Trace 聚合测试漏算资格校验工具

- 现象：修正接管场景后，聚合测试预期工具调用 5 次，实际为 6 次。
- 根因：测试只计算了待确认售后的订单与政策两次读取，漏掉汇合后的 `check_return_eligibility`。三个任务的真实调用数分别为 1、2、3，总计 6。
- 修复：将测试预期改为 6；工具失败仍只有不存在订单的 `get_order` 一次，无需修改失败指标。
- 验证：阶段七定向后端 7 项通过；完整后端 81 项和浏览器 9 项通过。

### OpenTelemetry 增量编辑上下文失配

- 现象：给任务创建 API 的审计与提交代码加入 Span 缩进时，一次 `Edit` 因旧上下文未包含实际缩进而未应用。
- 根因：前一次增量插入只缩进了 `audit(` 起始行，后续匹配仍使用原函数体缩进，工具按精确文本拒绝修改；未产生错误代码落盘。
- 修复：重新读取 `backend/app/main.py` 对应区段，按实际内容一次修正审计、提交和返回值的整体缩进。
- 验证：完整后端 84 项通过，任务创建与 API Span 专项断言通过。

### 定向测试引用不存在的模型测试文件

- 现象：首次 OpenTelemetry 回归命令包含 `tests/test_model_adapter.py`，Pytest 以退出码 4 报告文件不存在，未执行该次测试。
- 根因：按推测编写了测试文件名，而项目模型适配器测试实际位于 `tests/test_stage_two.py`。
- 修复：通过文件列表确认真实名称，改为运行 `test_stage_seven.py` 与 `test_stage_two.py`。
- 验证：修正后 13 项定向测试通过；最终完整后端 84 项通过。

### 旧检查点恢复时图节点缺少 `trace_id`

- 现象：接入图节点 Span 后，磁盘检查点测试在 Router 节点抛出 `KeyError: 'trace_id'`。
- 根因：新任务入口会把 `trace_id` 放入图状态，但直接构建图的既有测试及旧检查点只有 `task_id` 等旧字段；节点装饰器强制读取新字段导致兼容性回归。
- 修复：`backend/app/services/telemetry.py` 在状态缺少 `trace_id` 时按 `task_id` 从任务表补取；新入口仍直接传递，旧检查点无需重写。
- 验证：阶段二与阶段七 13 项定向测试通过；最终完整后端 84 项和浏览器 9 项通过。

### OpenTelemetry 图节点名称与稳定节点契约不一致

- 现象：内存导出测试期望 `orchestrator.node.query_order`，实际导出为 `orchestrator.node.query_order_node`。
- 根因：通用节点装饰器使用 Python 函数名，而不是 LangGraph 注册节点名；函数重构会改变外部遥测名称，也不利于与内部故障定位对应。
- 修复：图注册时把稳定节点名传给 `trace_node`，只有未提供名称时才回退到函数名。
- 验证：3 项遥测专项测试通过，父子 Span、统一 Trace ID、失败状态和导出故障隔离均通过；最终完整后端 84 项通过。

### 篡改备份测试预期了错误的校验顺序

- 现象：向备份文件追加字节后，测试预期抛出 SHA-256 错误，实际先报告文件大小与清单不一致。
- 根因：恢复校验按文件大小、SHA-256、SQLite 完整性的顺序执行；追加字节同时改变大小和哈希，大小检查先失败是正确行为。
- 修复：测试改为断言实际的大小校验错误，仍验证原数据库未被替换；哈希字段保留用于同大小内容篡改检测。
- 验证：备份恢复 5 项专项测试及完整后端 89 项通过。

### Windows 恢复时 SQLite 文件仍被连接占用

- 现象：真实 CLI 恢复在移动原库或暂存库时触发 `WinError 32`；最初临时文件清理又抛出占用错误，掩盖了第一个异常。
- 根因：`sqlite3.Connection` 的 `with` 只管理事务，不保证关闭连接。测试辅助函数和生产备份/校验代码都使用了这种写法，Windows 不允许替换仍被占用的文件。
- 修复：所有源库、目标库、校验及测试连接均显式关闭；恢复异常统一转为带“停止 API 和 Worker”提示的 `BackupError`，清理临时文件不再掩盖原始错误，并保留回滚逻辑。
- 验证：真实 CLI 完成创建、校验、修改源库、恢复和旧数据回滚副本检查；注入第二库替换失败时第一库成功回滚。最终后端 89 项通过。

### 观测面板刷新竞态导致重试次数断言误失败

- 现象：浏览器失败重试场景期望“第 2 次人工重试”，实际页面显示历史任务的“第 3 次人工重试”。
- 根因：测试点击“刷新指标”后未等待响应，失败组件断言可由旧页面数据直接满足，随后点击了历史失败任务；持久化演示库中该任务已有重试血缘，因此第 3 次是正确结果。
- 修复：Playwright 等待 `/v1/trace/overview` 响应后再点击最近失败；读取所选任务当前重试次数并断言递增，不再把历史数据的固定次数当作新任务结果。
- 验证：失败场景定向通过，随后完整浏览器 9 项通过。
