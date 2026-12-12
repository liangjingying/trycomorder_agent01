import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowRight,
  Check,
  CheckCircle2,
  ChevronRight,
  Circle,
  Clock3,
  Download,
  FileText,
  LoaderCircle,
  PackageSearch,
  Plus,
  RotateCcw,
  Send,
  ShieldCheck,
  Square,
  UserRound,
  Workflow,
  X,
  XCircle,
} from "lucide-react";
import { api } from "./api";
import { KnowledgeBase } from "./KnowledgeBase";
import type { Order, SkillVersion, Task, TaskStatus, TaskTrace, TraceOverview, User } from "./api";

const EVENT_TYPES = [
  "RUN_STARTED",
  "STATE_SNAPSHOT",
  "TOOL_CALL_START",
  "TOOL_CALL_END",
  "RUN_FINISHED",
  "RUN_ERROR",
  "CUSTOM",
];

const statusLabels: Record<TaskStatus, string> = {
  queued: "等待执行",
  running: "执行中",
  waiting_confirmation: "待确认",
  completed: "已完成",
  failed: "执行失败",
  cancelled: "已取消",
  handed_off: "已转人工",
};

const eventLabels: Record<string, string> = {
  RUN_STARTED: "任务已开始",
  STATE_SNAPSHOT: "执行计划已生成",
  TOOL_CALL_START: "正在调用业务工具",
  TOOL_CALL_END: "工具调用已结束",
  RUN_FINISHED: "运行已结束",
  RUN_ERROR: "任务执行失败",
  waiting_input: "等待人工确认",
  checkpointed: "任务检查点已保存",
  confirmed: "高风险操作已确认",
  artifact_created: "售后周报已生成",
  verified: "结果已通过验收",
  compensated: "补偿操作已执行",
  tool_cancelled: "工具调用已取消",
  PLAN_UPDATED: "执行计划已生成",
  TOOL_CALLED: "正在调用业务工具",
  TOOL_FINISHED: "工具调用已结束",
  CHECKPOINTED: "任务检查点已保存",
  WAITING_INPUT: "等待人工确认",
  CONFIRMED: "高风险操作已确认",
  ARTIFACT_CREATED: "售后周报已生成",
  VERIFIED: "结果已通过验收",
  COMPLETED: "任务已完成",
  FAILED: "任务执行失败",
  CANCELLED: "任务已取消",
  HANDED_OFF: "任务已转人工",
  RETRIED: "已创建人工重试任务",
};

const traceStatusLabels = { ok: "正常", error: "错误", cancelled: "已停止", running: "进行中" };

function formatDuration(milliseconds: number) {
  if (milliseconds < 1000) return `${milliseconds} 毫秒`;
  return `${(milliseconds / 1000).toFixed(1)} 秒`;
}

function formatOptionalDuration(milliseconds: number | null | undefined) {
  return typeof milliseconds === "number" ? formatDuration(milliseconds) : "—";
}

function StatusBadge({ status }: { status: TaskStatus }) {
  return (
    <span className={`status-badge status-${status}`}>
      <span className="status-dot" />
      {statusLabels[status]}
    </span>
  );
}

function StepIcon({ status }: { status: string }) {
  if (status === "completed") return <Check size={15} strokeWidth={2.5} />;
  if (status === "running") return <LoaderCircle size={15} className="spin" />;
  if (status === "failed" || status === "cancelled") return <X size={15} />;
  if (status === "skipped") return <ChevronRight size={15} />;
  return <Circle size={12} />;
}

function App() {
  const [user, setUser] = useState<User | null>(null);
  const [view, setView] = useState<"tasks" | "knowledge">("tasks");
  const [authChecking, setAuthChecking] = useState(true);
  const [username, setUsername] = useState("operator");
  const [password, setPassword] = useState("Demo123!");
  const [loginPending, setLoginPending] = useState(false);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [orders, setOrders] = useState<Order[]>([]);
  const [skills, setSkills] = useState<SkillVersion[]>([]);
  const [overview, setOverview] = useState<TraceOverview | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [task, setTask] = useState<Task | null>(null);
  const [goal, setGoal] = useState("");
  const [events, setEvents] = useState<{ seq: number; type: string; name?: string }[]>([]);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [handingOff, setHandingOff] = useState(false);
  const [handoffOpen, setHandoffOpen] = useState(false);
  const [handoffReason, setHandoffReason] = useState("人工继续跟进该任务");
  const [trace, setTrace] = useState<TaskTrace | null>(null);
  const [traceOpen, setTraceOpen] = useState(false);
  const [traceLoading, setTraceLoading] = useState(false);
  const [traceError, setTraceError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const confirmationKey = useRef<string | null>(null);
  const retryKey = useRef<string | null>(null);
  const selectedIdRef = useRef<string | null>(null);

  function changeSelectedId(id: string | null) {
    selectedIdRef.current = id;
    setSelectedId(id);
  }

  const refreshTask = useCallback(async (id: string) => {
    try {
      const next = await api.getTask(id);
      setTask((current) => (current?.id === id || !current ? next : current));
      setTasks((current) => current.map((item) => (item.id === id ? next : item)));
      return next;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "任务状态加载失败。");
      return null;
    }
  }, []);

  useEffect(() => {
    const expire = () => {
      setUser(null);
      setTasks([]);
      setTask(null);
      changeSelectedId(null);
      setError("登录状态已过期，请重新登录。");
    };
    window.addEventListener("auth-expired", expire);
    api.restoreSession()
      .then((session) => {
        if (session) setUser(session.user);
      })
      .finally(() => setAuthChecking(false));
    return () => window.removeEventListener("auth-expired", expire);
  }, []);

  useEffect(() => {
    if (!user) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    Promise.all([api.listTasks(), api.listOrders(), api.listSkills(), api.getTraceOverview()])
      .then(([taskList, orderList, skillList, traceOverview]) => {
        if (cancelled) return;
        setTasks((current) => [
          ...current,
          ...taskList.filter((item) => !current.some((existing) => existing.id === item.id)),
        ]);
        setOrders(orderList);
        setSkills(skillList);
        setOverview(traceOverview);
        if (!selectedIdRef.current && taskList[0]) {
          changeSelectedId(taskList[0].id);
          setTask(taskList[0]);
        }
      })
      .catch((reason) => {
        if (!cancelled) setError(reason instanceof Error ? reason.message : "无法连接后端服务。");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [user]);

  useEffect(() => {
    if (!selectedId || !user) return;
    setEvents([]);
    setHandoffOpen(false);
    setHandoffReason("人工继续跟进该任务");
    setTrace(null);
    setTraceOpen(false);
    setTraceLoading(false);
    setTraceError(null);
    confirmationKey.current = null;
    retryKey.current = null;
    void refreshTask(selectedId);
    const controller = new AbortController();
    let stopped = false;
    let terminal = false;
    let lastSeq = 0;
    let retry: number | undefined;

    const connect = async () => {
      try {
        await api.streamEvents(selectedId, lastSeq, (event) => {
          lastSeq = Math.max(lastSeq, event.seq);
          if (!EVENT_TYPES.includes(event.type)) return;
          const data = event.data as { name?: string } | null;
          const name = event.type === "CUSTOM" ? data?.name : undefined;
          setEvents((current) => {
            if (current.some((item) => item.seq === event.seq)) return current;
            return [...current, { seq: event.seq, type: event.type, name }].sort((a, b) => a.seq - b.seq);
          });
          void refreshTask(selectedId);
          if (["RUN_FINISHED", "RUN_ERROR"].includes(event.type)) terminal = true;
        }, controller.signal);
      } catch (reason) {
        if (!controller.signal.aborted) {
          setError(reason instanceof Error ? reason.message : "事件流连接失败，正在重试。");
        }
      } finally {
        if (!stopped && !terminal) retry = window.setTimeout(connect, 1000);
      }
    };
    void connect();
    return () => {
      stopped = true;
      if (retry !== undefined) window.clearTimeout(retry);
      controller.abort();
    };
  }, [selectedId, user, refreshTask]);

  async function signIn(event: React.FormEvent) {
    event.preventDefault();
    setLoginPending(true);
    setError(null);
    try {
      const response = await api.login(username.trim(), password);
      api.setToken(response.access_token);
      setUser(response.user);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "登录失败，请检查账号和密码。");
    } finally {
      setLoginPending(false);
    }
  }

  async function signOut() {
    try {
      await api.logout();
    } catch {
      // 撤销请求失败（如网络中断）仍按本地登出处理，不阻断用户。
    } finally {
      api.clearToken();
      setUser(null);
      setTasks([]);
      setTask(null);
      setView("tasks");
      changeSelectedId(null);
      setError(null);
    }
  }

  async function selectTask(id: string) {
    setError(null);
    changeSelectedId(id);
    const next = await api.getTask(id);
    setTask(next);
  }

  async function submitGoal(event: React.FormEvent) {
    event.preventDefault();
    if (loading || submitting) return;
    if (goal.trim().length < 3) {
      setError("请输入包含订单号的任务目标。");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const created = await api.createTask(goal.trim());
      setTasks((current) => [created, ...current]);
      setTask(created);
      changeSelectedId(created.id);
      setGoal("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "任务创建失败。");
    } finally {
      setSubmitting(false);
    }
  }

  async function confirm(confirmed: boolean) {
    if (!task) return;
    setConfirming(true);
    setError(null);
    confirmationKey.current ??= crypto.randomUUID();
    try {
      const next = await api.confirmTask(task.id, confirmed, confirmationKey.current);
      setTask(next);
      await refreshTask(task.id);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "确认操作失败，请重试。");
    } finally {
      setConfirming(false);
    }
  }

  async function cancel() {
    if (!task) return;
    try {
      const next = await api.cancelTask(task.id);
      setTask(next);
      setTasks((current) => current.map((item) => (item.id === next.id ? next : item)));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "取消失败。");
    }
  }

  async function retryTask() {
    if (!task || task.status !== "failed" || retrying) return;
    setRetrying(true);
    setError(null);
    retryKey.current ??= crypto.randomUUID();
    try {
      const next = await api.retryTask(task.id, retryKey.current);
      setTasks((current) => [next, ...current.filter((item) => item.id !== next.id)]);
      setTask(next);
      changeSelectedId(next.id);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "重试任务创建失败，请重试。");
    } finally {
      setRetrying(false);
    }
  }

  async function handoff() {
    if (!task || handingOff || handoffReason.trim().length < 3) return;
    setHandingOff(true);
    setError(null);
    try {
      const next = await api.handoffTask(task.id, handoffReason.trim());
      setTask(next);
      setTasks((current) => current.map((item) => (item.id === next.id ? next : item)));
      setHandoffOpen(false);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "人工接管失败，请重试。");
    } finally {
      setHandingOff(false);
    }
  }

  async function loadTrace(id = task?.id) {
    if (!id) return;
    setTraceLoading(true);
    setTraceError(null);
    try {
      const next = await api.getTaskTrace(id);
      if (selectedIdRef.current === id) setTrace(next);
    } catch (reason) {
      if (selectedIdRef.current === id) setTraceError(reason instanceof Error ? reason.message : "Trace 链路加载失败。");
    } finally {
      if (selectedIdRef.current === id) setTraceLoading(false);
    }
  }

  async function loadOverview() {
    if (overviewLoading) return;
    setOverviewLoading(true);
    try {
      setOverview(await api.getTraceOverview());
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "运行观测数据加载失败。");
    } finally {
      setOverviewLoading(false);
    }
  }

  function useOrder(order: Order) {
    setGoal(`查询订单 ${order.id} 进度，符合条件则预约退货，并生成售后周报`);
    setError(null);
  }

  if (authChecking) {
    return <main className="login-page"><div className="login-loading"><LoaderCircle className="spin" size={22} />正在检查登录状态</div></main>;
  }

  if (!user) {
    return (
      <main className="login-page">
        <section className="login-panel">
          <div className="login-brand"><span className="brand-mark"><Workflow size={22} /></span><span>协同 Agent</span></div>
          <div className="login-heading">
            <span className="eyebrow">企业客服与办公协同</span>
            <h1>登录工作台</h1>
            <p>任务、知识和业务操作将按你的租户与角色执行。</p>
          </div>
          <form className="login-form" onSubmit={signIn}>
            <label htmlFor="username">用户名</label>
            <input id="username" value={username} onChange={(event) => setUsername(event.target.value)} autoComplete="username" required />
            <label htmlFor="password">密码</label>
            <input id="password" type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" required />
            {error && <div className="form-error" role="alert"><AlertCircle size={16} />{error}</div>}
            <button className="primary-button login-button" type="submit" disabled={loginPending}>
              {loginPending ? <LoaderCircle className="spin" size={16} /> : <ShieldCheck size={16} />}
              {loginPending ? "正在登录" : "安全登录"}
            </button>
          </form>
          <div className="demo-accounts">
            <span>本地演示账号</span>
            <button type="button" onClick={() => { setUsername("operator"); setPassword("Demo123!"); }}>业务专员 operator</button>
            <button type="button" onClick={() => { setUsername("viewer"); setPassword("Viewer123!"); }}>只读访客 viewer</button>
          </div>
        </section>
      </main>
    );
  }

  const orderStep = task?.steps.find((step) => step.position === 0);
  const policyStep = task?.steps.find((step) => step.position === 1);
  const policyOutput = policyStep?.output as { title?: string; version?: string; content?: string } | null;
  const policy = task?.context.policy ?? policyOutput ?? undefined;
  const orderOutput = orderStep?.output as Partial<Order> | null;
  const activeOrder = orderOutput && typeof orderOutput.amount === "number" ? orderOutput as Order : undefined;
  const canHandoff = user.roles.some((role) => ["customer_service", "office"].includes(role));
  const activeSkill = skills.find((skill) => skill.skill_key === "after_sales" && skill.is_active);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark"><Workflow size={21} /></span>
          <div>
            <strong>协同 Agent</strong>
            <span>企业客服与办公</span>
          </div>
        </div>
        <nav className="app-nav" aria-label="主导航">
          <button className={view === "tasks" ? "active" : ""} onClick={() => setView("tasks")}>任务工作台</button>
          <button className={view === "knowledge" ? "active" : ""} onClick={() => setView("knowledge")}>知识库</button>
        </nav>
        <div className="topbar-meta">
          <span className="environment"><span />{user.tenant_id}</span>
          <span className="user-name">{user.display_name}</span>
          <span className="avatar" aria-label={`当前用户：${user.display_name}`}>{user.display_name.slice(0, 1)}</span>
          <button className="logout-button" type="button" onClick={signOut}>退出</button>
        </div>
      </header>

      {view === "knowledge" ? <KnowledgeBase user={user} /> : <div className="workspace">
        <aside className="task-sidebar">
          <div className="sidebar-heading">
            <div>
              <span className="section-kicker">工作区</span>
              <h2>任务队列</h2>
            </div>
            <button
              className="icon-button"
              aria-label="新建任务"
              title="新建任务"
              onClick={() => { changeSelectedId(null); setTask(null); setGoal(""); }}
            >
              <Plus size={19} />
            </button>
          </div>
          <div className="task-list">
            {loading && <div className="sidebar-empty"><LoaderCircle className="spin" size={18} />正在加载</div>}
            {!loading && tasks.length === 0 && <div className="sidebar-empty">还没有任务</div>}
            {tasks.map((item) => (
              <button
                key={item.id}
                className={`task-row ${selectedId === item.id ? "selected" : ""}`}
                onClick={() => void selectTask(item.id)}
              >
                <span className="task-row-top">
                  <span className="task-id">{item.context.order?.id ?? item.id.slice(0, 8)}</span>
                  <StatusBadge status={item.status} />
                </span>
                <span className="task-goal">{item.goal}</span>
                <span className="task-time"><Clock3 size={12} />{new Date(item.created_at).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}</span>
              </button>
            ))}
          </div>
          <div className="sidebar-foot"><ShieldCheck size={15} />高风险写操作需人工确认</div>
        </aside>

        <main className="main-panel">
          <section className="composer-section">
            <div className="page-heading">
              <div>
                <span className="section-kicker">售后协同</span>
                <h1>今天需要处理什么？</h1>
              </div>
              <span className="mode-label">{activeSkill ? `售后 Skill · ${activeSkill.version}` : "售后 Skill · 不可用"}</span>
            </div>
            <form className="composer" onSubmit={submitGoal}>
              <label htmlFor="task-goal">任务目标</label>
              <textarea
                id="task-goal"
                value={goal}
                onChange={(event) => setGoal(event.target.value)}
                placeholder="例如：查询订单 SO-1001 进度，符合条件则预约退货，并生成售后周报"
                rows={3}
              />
              <div className="composer-footer">
                <span><ShieldCheck size={14} />订单只读查询 · 退货需确认</span>
                <button className="primary-button" disabled={loading || submitting || goal.trim().length < 3}>
                  {submitting ? <LoaderCircle className="spin" size={16} /> : <Send size={16} />}
                  创建任务
                </button>
              </div>
            </form>
            <div className="sample-orders" aria-label="演示订单">
              <span>演示订单</span>
              {orders.map((order) => (
                <button key={order.id} onClick={() => useOrder(order)}>
                  {order.id}<span>{order.product}</span>
                </button>
              ))}
            </div>
            {error && <div className="error-banner" role="alert"><AlertCircle size={17} />{error}<button onClick={() => setError(null)} aria-label="关闭错误"><X size={15} /></button></div>}
          </section>

          <section className="observability-card" aria-label="运行观测">
            <div className="observability-heading">
              <div><span className="section-kicker">阶段七 · 观测</span><h2>运行观测</h2></div>
              <button className="text-button" type="button" disabled={overviewLoading} onClick={() => void loadOverview()}>
                {overviewLoading ? <LoaderCircle size={13} className="spin" /> : <RotateCcw size={13} />}刷新指标
              </button>
            </div>
            <div className="metric-grid">
              <div><span>任务总数</span><strong>{overview?.total_tasks ?? "—"}</strong></div>
              <div><span>完成率</span><strong>{overview ? `${(overview.completion_rate * 100).toFixed(1)}%` : "—"}</strong></div>
              <div><span>P50 延迟</span><strong>{formatOptionalDuration(overview?.p50_duration_ms)}</strong></div>
              <div><span>P95 延迟</span><strong>{formatOptionalDuration(overview?.p95_duration_ms)}</strong></div>
              <div><span>工具失败</span><strong>{overview?.tool_failures ?? "—"}</strong></div>
            </div>
            {overview && overview.failed_components.length > 0 && (
              <div className="component-failures"><span>失败组件</span>{overview.failed_components.map((item) => <code key={item.component}>{item.component} · {item.count}</code>)}</div>
            )}
            {overview && overview.recent_failures.length > 0 && (
              <div className="recent-failures">
                <span>最近失败</span>
                {overview.recent_failures.map((failure) => (
                  <button key={failure.task_id} type="button" onClick={() => void selectTask(failure.task_id)}>
                    <strong>{failure.goal}</strong>
                    <span>{failure.failed_components.join("、")} · {failure.trace_id.slice(0, 8)}</span>
                  </button>
                ))}
              </div>
            )}
          </section>

          {!task ? (
            <section className="empty-workspace">
              <PackageSearch size={32} strokeWidth={1.5} />
              <h2>从一项售后任务开始</h2>
              <p>选择上方演示订单，系统会查询订单与政策，在写操作前等待你的确认。</p>
            </section>
          ) : (
            <section className="execution-section">
              <div className="execution-heading">
                <div>
                  <div className="task-title-line">
                    <h2>{task.context.order?.id ?? "售后任务"}</h2>
                    <StatusBadge status={task.status} />
                  </div>
                  <p>{task.goal}</p>
                  {task.retry_of_id && <span className="retry-lineage"><RotateCcw size={12} />第 {task.retry_attempt} 次人工重试 · 原任务 {task.retry_of_id.slice(0, 8)}</span>}
                </div>
                <div className="execution-actions">
                  {task.status === "failed" && (
                    <button className="text-button retry-button" disabled={retrying} onClick={() => void retryTask()}>
                      {retrying ? <LoaderCircle size={13} className="spin" /> : <RotateCcw size={13} />}重试任务
                    </button>
                  )}
                  {canHandoff && !["completed", "handed_off"].includes(task.status) && (
                    <button className="text-button handoff-button" onClick={() => setHandoffOpen((open) => !open)}><UserRound size={13} />转人工</button>
                  )}
                  {!["completed", "failed", "cancelled", "handed_off"].includes(task.status) && (
                    <button className="text-button danger-text" onClick={() => void cancel()}><Square size={13} />取消任务</button>
                  )}
                </div>
              </div>

              {handoffOpen && (
                <form className="handoff-form" onSubmit={(event) => { event.preventDefault(); void handoff(); }}>
                  <label htmlFor="handoff-reason">接管说明</label>
                  <textarea id="handoff-reason" rows={2} value={handoffReason} onChange={(event) => setHandoffReason(event.target.value)} />
                  <div>
                    <button className="secondary-button" type="button" onClick={() => setHandoffOpen(false)}>返回</button>
                    <button className="primary-button" disabled={handingOff || handoffReason.trim().length < 3}>
                      {handingOff ? <LoaderCircle size={14} className="spin" /> : <UserRound size={14} />}确认转人工
                    </button>
                  </div>
                </form>
              )}

              <div className="plan-label"><span>执行计划</span><span>{task.steps.filter((step) => step.status === "completed").length} / {task.steps.length} 步完成</span></div>
              <ol className="step-list">
                {task.steps.map((step) => (
                  <li key={step.id} className={`step-item step-${step.status}`}>
                    <span className="step-icon"><StepIcon status={step.status} /></span>
                    <div className="step-copy">
                      <strong>{step.name}</strong>
                      <span>{step.status === "pending" ? "等待前序步骤" : step.status === "running" ? "正在执行" : step.status === "skipped" ? "本次无需执行" : step.status === "failed" || step.status === "cancelled" ? step.error : step.position === 0 && activeOrder ? `${activeOrder.product} · ¥${activeOrder.amount.toFixed(2)}` : step.position === 1 && policy ? `${policy.title} · ${policy.version}` : step.position === 2 && task.context.eligibility ? task.context.eligibility.reason : step.status === "completed" ? "执行完成" : ""}</span>
                    </div>
                    <span className="step-index">0{step.position + 1}</span>
                  </li>
                ))}
              </ol>

              {events.length > 0 && (
                <details className="activity-log">
                  <summary>实时事件 <span>{events.length}</span></summary>
                  <div>
                    {events.map((event) => <p key={event.seq}><span>{String(event.seq).padStart(2, "0")}</span>{eventLabels[event.name ?? event.type] ?? event.name ?? event.type}</p>)}
                  </div>
                </details>
              )}
            </section>
          )}
        </main>

        <aside className="context-panel">
          <div className="context-heading">
            <span className="section-kicker">任务上下文</span>
            <h2>证据与操作</h2>
          </div>
          {!task ? (
            <div className="context-empty"><FileText size={25} /><p>创建任务后，订单证据、政策引用和操作确认会显示在这里。</p></div>
          ) : (
            <div className="context-content">
              <section className="run-summary" aria-label="运行摘要">
                <h3>运行摘要 <span>Worker 第 {task.summary.worker_attempts} 次执行</span></h3>
                <dl className="compact-details">
                  <div><dt>处理耗时</dt><dd>{formatDuration(task.summary.duration_ms)}</dd></div>
                  <div><dt>工具调用</dt><dd>{task.summary.tools_finished} / {task.summary.tool_calls} 次完成</dd></div>
                  <div><dt>审计记录</dt><dd>{task.summary.audit_entries} 条</dd></div>
                  <div><dt>模型费用</dt><dd>{task.summary.cost_metered ? `¥${task.summary.cost_amount?.toFixed(4)}` : "未计量"}</dd></div>
                  <div><dt>Trace ID</dt><dd><code className="trace-id" title={task.trace_id}>{task.trace_id.slice(0, 8)}</code></dd></div>
                </dl>
                {task.summary.failed_components.length > 0 && <p className="failure-location"><strong>故障定位</strong>{task.summary.failed_components.join("、")}</p>}
                {task.summary.retry_advice && <p className="retry-advice"><strong>重试建议</strong>{task.summary.retry_advice}</p>}
              </section>

              <details
                className="trace-panel"
                open={traceOpen}
                onToggle={(event) => {
                  const open = event.currentTarget.open;
                  setTraceOpen(open);
                  if (open && !trace && !traceLoading) void loadTrace(task.id);
                }}
              >
                <summary>运行链路 <span>{trace ? `${trace.spans.length} 个节点` : task.trace_id.slice(0, 8)}</span></summary>
                <div className="trace-toolbar">
                  <code title={task.trace_id}>{task.trace_id}</code>
                  <button type="button" className="text-button" disabled={traceLoading} onClick={() => void loadTrace(task.id)}>
                    {traceLoading ? <LoaderCircle size={12} className="spin" /> : <RotateCcw size={12} />}刷新链路
                  </button>
                </div>
                {traceError && <p className="trace-error" role="alert">{traceError}</p>}
                {traceLoading && !trace && <p className="trace-loading"><LoaderCircle size={14} className="spin" />正在加载链路</p>}
                {trace && (
                  <>
                    <ol className="trace-timeline">
                      {trace.spans.map((span) => {
                        const detailError = typeof span.details.error === "string" ? span.details.error : null;
                        return (
                          <li key={span.id} className={`trace-span trace-${span.status}`}>
                            <span className="trace-node" />
                            <div>
                              <strong>{span.kind === "tool" ? span.name : eventLabels[span.name] ?? span.name}</strong>
                              <span>{span.component}{span.duration_ms !== null ? ` · ${formatDuration(span.duration_ms)}` : " · 尚未结束"}</span>
                              {detailError && <p>{detailError}</p>}
                            </div>
                            <span className="trace-status">{traceStatusLabels[span.status]}</span>
                          </li>
                        );
                      })}
                    </ol>
                    <p className="trace-audit">审计 {trace.audit.length} 条{trace.audit.length > 0 ? ` · 最近 ${trace.audit[trace.audit.length - 1].action}` : ""}</p>
                  </>
                )}
              </details>

              {task.status === "waiting_confirmation" && task.confirmation_preview && (
                <section className="approval-card">
                  <div className="approval-title"><AlertTriangle size={18} /><strong>需要你的确认</strong></div>
                  <p>Agent 请求执行高风险写操作。确认前不会创建退货预约。</p>
                  <dl>
                    <div><dt>操作</dt><dd>{task.confirmation_preview.action}</dd></div>
                    <div><dt>订单</dt><dd>{task.confirmation_preview.order_id}</dd></div>
                    <div><dt>商品</dt><dd>{task.confirmation_preview.product}</dd></div>
                    <div><dt>依据</dt><dd>{task.confirmation_preview.policy}</dd></div>
                  </dl>
                  <button className="primary-button approval-button" disabled={confirming} onClick={() => void confirm(true)}>
                    {confirming ? <LoaderCircle className="spin" size={16} /> : <Check size={16} />}确认并预约
                  </button>
                  <button className="secondary-button" disabled={confirming} onClick={() => void confirm(false)}>拒绝此操作</button>
                </section>
              )}

              {task.status === "failed" && <section className="outcome-card outcome-error"><XCircle size={20} /><div><strong>任务未完成</strong><p>{task.error}</p></div></section>}
              {task.status === "cancelled" && <section className="outcome-card"><XCircle size={20} /><div><strong>任务已取消</strong><p>未继续执行后续写操作。</p></div></section>}
              {task.status === "handed_off" && task.context.handoff && (
                <section className="outcome-card outcome-handoff">
                  <UserRound size={20} />
                  <div><strong>已转人工处理</strong><p>{task.context.handoff.display_name}：{task.context.handoff.reason}</p><p>Agent 已停止后续步骤；进行中的外部调用按最终回执核查。</p></div>
                </section>
              )}
              {task.status === "completed" && task.result && (
                <section className="outcome-card outcome-success">
                  <CheckCircle2 size={20} />
                  <div>
                    <strong>
                      {task.result.kind === "order_status"
                        ? "订单查询已完成"
                        : task.result.kind === "faq"
                          ? task.result.citations?.length ? "知识回答已生成" : "未找到有效依据"
                          : task.result.eligible ? "退货预约已完成" : "已完成售后核查"}
                    </strong>
                    <p>
                      {task.result.kind === "order_status" || task.result.kind === "faq"
                        ? task.result.answer ?? task.result.message
                        : task.result.eligible ? `预约号 ${task.result.appointment_id}` : task.context.eligibility?.reason}
                    </p>
                  </div>
                </section>
              )}

              {activeOrder && (
                <section className="evidence-section">
                  <h3>订单事实 <span>订单系统</span></h3>
                  <div className="order-product"><span>{activeOrder.product}</span><strong>¥{activeOrder.amount.toFixed(2)}</strong></div>
                  <dl className="compact-details">
                    <div><dt>订单号</dt><dd>{activeOrder.id}</dd></div>
                    <div><dt>状态</dt><dd>{activeOrder.status === "delivered" ? "已签收" : "运输中"}</dd></div>
                    <div><dt>签收时间</dt><dd>{activeOrder.delivered_at ? new Date(activeOrder.delivered_at).toLocaleDateString("zh-CN") : "—"}</dd></div>
                  </dl>
                </section>
              )}

              {policy && (
                <section className="evidence-section policy-evidence">
                  <h3>政策引用 <span>{policy.version}</span></h3>
                  <blockquote>{policy.content}</blockquote>
                  <span className="citation"><FileText size={13} />{policy.title}</span>
                </section>
              )}

              {task.artifacts.map((artifact) => (
                <section className="artifact-card" key={artifact.id}>
                  <div className="artifact-icon"><FileText size={19} /></div>
                  <div><strong>{artifact.title}</strong><span>Markdown 周报</span></div>
                  <button
                    className="artifact-download"
                    type="button"
                    aria-label={`下载${artifact.title}`}
                    onClick={() => void api.downloadArtifact(artifact.id, artifact.title).catch((reason) => setError(reason instanceof Error ? reason.message : "下载失败。"))}
                  ><Download size={17} /></button>
                  <details><summary>预览周报 <ArrowRight size={13} /></summary><pre>{artifact.content}</pre></details>
                </section>
              ))}
            </div>
          )}
        </aside>
      </div>}
    </div>
  );
}

export default App;
