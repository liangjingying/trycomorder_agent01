export type TaskStatus =
  | "queued"
  | "running"
  | "waiting_confirmation"
  | "completed"
  | "failed"
  | "cancelled"
  | "handed_off";

export interface Step {
  id: string;
  name: string;
  status: "pending" | "running" | "completed" | "failed" | "skipped" | "cancelled";
  position: number;
  output: Record<string, unknown> | null;
  error: string | null;
}

export interface Artifact {
  id: string;
  kind: string;
  title: string;
  content: string;
  created_at: string;
}

export interface RunSummary {
  duration_ms: number;
  tool_calls: number;
  tools_finished: number;
  tools_failed: number;
  tools_timed_out: number;
  audit_entries: number;
  last_audit_action: string | null;
  worker_attempts: number;
  cost_metered: boolean;
  cost_amount: number | null;
  retry_advice: string | null;
  failed_components: string[];
}

export interface Task {
  id: string;
  trace_id: string;
  goal: string;
  status: TaskStatus;
  risk_level: string;
  context: {
    order?: Order;
    policy?: Policy;
    eligibility?: Eligibility;
    skill?: { key: string; version: string; checksum: string };
    handoff?: {
      user_id: string;
      display_name: string;
      reason: string;
      created_at: string;
    };
  };
  result: {
    message: string;
    kind?: "order_status" | "after_sales" | "faq";
    eligible?: boolean;
    order_id: string | null;
    appointment_id: string | null;
    artifact_id: string | null;
    answer?: string;
    citations?: Record<string, unknown>[];
  } | null;
  confirmation_preview: {
    action: string;
    order_id: string;
    product: string;
    amount: number;
    reason: string;
    policy: string;
  } | null;
  retry_of_id: string | null;
  retry_attempt: number;
  error: string | null;
  created_at: string;
  updated_at: string;
  steps: Step[];
  artifacts: Artifact[];
  summary: RunSummary;
}

export interface Order {
  id: string;
  customer_name: string;
  product: string;
  amount: number;
  status: string;
  delivered_at: string | null;
}

export interface Policy {
  id: string;
  version: string;
  title: string;
  content: string;
  citation_span: string;
}

export interface Eligibility {
  eligible: boolean;
  reason: string;
  days_since_delivery: number | null;
  policy_id: string;
  policy_version: string;
  citation_span: string;
}

export interface TraceSpan {
  id: string;
  kind: "event" | "tool";
  name: string;
  component: string;
  status: "ok" | "error" | "cancelled" | "running";
  started_at: string;
  ended_at: string | null;
  duration_ms: number | null;
  details: Record<string, unknown>;
}

export interface TaskTrace {
  task_id: string;
  trace_id: string;
  status: TaskStatus;
  spans: TraceSpan[];
  audit: { id: string; action: string; user_id: string | null; created_at: string }[];
  failed_components: string[];
}

export interface TraceOverview {
  window_size: number;
  total_tasks: number;
  by_status: Record<string, number>;
  completion_rate: number;
  tool_calls: number;
  tool_failures: number;
  avg_duration_ms: number | null;
  p50_duration_ms: number | null;
  p95_duration_ms: number | null;
  failed_components: { component: string; count: number }[];
  recent_failures: {
    task_id: string;
    trace_id: string;
    goal: string;
    error: string | null;
    failed_components: string[];
    updated_at: string;
  }[];
}

export interface SkillVersion {
  id: string;
  skill_key: string;
  version: string;
  description: string;
  required_roles: string[];
  tools: string[];
  checksum: string;
  is_active: boolean;
}

export interface KnowledgeDocument {
  id: string;
  document_key: string;
  title: string;
  kind: string;
  version: string;
  content: string;
  source_uri: string;
  source_hash: string;
  acl: string[];
  effective_at: string;
  expires_at: string | null;
  is_active: boolean;
  status: "current" | "scheduled" | "expired" | "disabled" | "superseded";
  chunk_count: number;
  created_at: string;
}

export interface KnowledgeDocumentInput {
  document_key: string;
  title: string;
  kind: string;
  version: string;
  content: string;
  source_uri?: string;
  acl: string[];
  effective_at: string;
  expires_at?: string;
  is_active: boolean;
}

export interface KnowledgeEvidence {
  document_key: string;
  title: string;
  kind: string;
  version: string;
  content: string;
  citation_span: string;
  source_uri: string;
  chunk_id: string;
  score: number;
}

export interface User {
  id: string;
  username: string;
  display_name: string;
  tenant_id: string;
  roles: string[];
}

export interface AuthResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  user: User;
}

export interface StreamEvent {
  seq: number;
  type: string;
  data: unknown;
}

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? `${window.location.protocol}//${window.location.hostname}:8000`;
const TOKEN_KEY = "proposal-one-access-token";
const AUTH_LOCK_NAME = "proposal-one-auth-refresh";
const authChannel = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel("proposal-one-auth");
let authToken = sessionStorage.getItem(TOKEN_KEY);
let refreshPromise: Promise<AuthResponse | null> | null = null;
let lastSession: AuthResponse | null = null;
let lastRefreshAt = 0;
localStorage.removeItem(TOKEN_KEY);

function storeToken(token: string) {
  authToken = token;
  sessionStorage.setItem(TOKEN_KEY, token);
}

function clearStoredToken() {
  authToken = null;
  lastSession = null;
  lastRefreshAt = 0;
  sessionStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(TOKEN_KEY);
}

function notifyExpired() {
  window.dispatchEvent(new Event("auth-expired"));
}

function expireSession() {
  clearStoredToken();
  authChannel?.postMessage({ type: "expired" });
  notifyExpired();
}

function publishSession(session: AuthResponse) {
  lastSession = session;
  lastRefreshAt = Date.now();
  storeToken(session.access_token);
  authChannel?.postMessage({ type: "refreshed", session, refreshedAt: lastRefreshAt });
}

authChannel?.addEventListener("message", (event) => {
  if (event.data?.type === "refreshed") {
    lastSession = event.data.session as AuthResponse;
    lastRefreshAt = Number(event.data.refreshedAt);
    storeToken(lastSession.access_token);
  } else if (event.data?.type === "expired" || event.data?.type === "logout") {
    clearStoredToken();
    notifyExpired();
  }
});

async function performRefresh(hadToken: boolean): Promise<AuthResponse | null> {
  try {
    const response = await fetch(`${API_BASE}/v1/auth/refresh`, {
      method: "POST",
      credentials: "include",
    });
    if (!response.ok) {
      if (response.status === 401) {
        if (hadToken) expireSession();
        else clearStoredToken();
      }
      return null;
    }
    const session = await response.json() as AuthResponse;
    publishSession(session);
    return session;
  } catch {
    return null;
  }
}

async function refreshSession(): Promise<AuthResponse | null> {
  if (!refreshPromise) {
    const hadToken = Boolean(authToken);
    const startedAt = Date.now();
    const refresh = () => {
      if (lastSession && lastRefreshAt >= startedAt) return lastSession;
      return performRefresh(hadToken);
    };
    refreshPromise = (async () => {
      if (typeof navigator.locks?.request === "function") {
        return navigator.locks.request(AUTH_LOCK_NAME, { mode: "exclusive" }, refresh);
      }
      return refresh();
    })().finally(() => {
      refreshPromise = null;
    });
  }
  return refreshPromise;
}

async function authorizedFetch(path: string, options?: RequestInit): Promise<Response> {
  const send = async () => {
    const headers = new Headers(options?.headers);
    if (authToken) headers.set("Authorization", `Bearer ${authToken}`);
    return fetch(`${API_BASE}${path}`, { ...options, headers, credentials: "include" });
  };
  let response = await send();
  if (response.status === 401 && !["/v1/auth/token", "/v1/auth/refresh"].includes(path)) {
    const refreshed = await refreshSession();
    if (refreshed) response = await send();
  }
  return response;
}

async function responseError(response: Response): Promise<Error> {
  const body = await response.json().catch(() => null);
  return new Error(body?.detail ?? `请求失败（${response.status}）`);
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const headers = new Headers(options?.headers);
  if (!headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const response = await authorizedFetch(path, { ...options, headers });
  if (!response.ok) throw await responseError(response);
  return response.json();
}

export const api = {
  login: (username: string, password: string) =>
    request<AuthResponse>("/v1/auth/token", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ username, password }),
    }),
  setToken: storeToken,
  restoreSession: refreshSession,
  logout: () => request("/v1/auth/logout", { method: "POST" }),
  clearToken: () => {
    clearStoredToken();
    authChannel?.postMessage({ type: "logout" });
  },
  hasToken: () => Boolean(authToken),
  me: () => request<User>("/v1/auth/me"),
  listTasks: () => request<Task[]>("/v1/tasks"),
  getTask: (id: string) => request<Task>(`/v1/tasks/${id}`),
  getTaskTrace: (id: string) => request<TaskTrace>(`/v1/tasks/${id}/trace`),
  listOrders: () => request<Order[]>("/v1/orders"),
  listSkills: () => request<SkillVersion[]>("/v1/skills"),
  getTraceOverview: () => request<TraceOverview>("/v1/trace/overview"),
  listKnowledgeDocuments: () => request<KnowledgeDocument[]>("/v1/knowledge/documents"),
  createKnowledgeDocument: (input: KnowledgeDocumentInput) =>
    request<KnowledgeDocument[]>("/v1/knowledge/documents", { method: "POST", body: JSON.stringify(input) }),
  setKnowledgeDocumentActive: (id: string, isActive: boolean) =>
    request<KnowledgeDocument[]>(`/v1/knowledge/documents/${id}/activation`, {
      method: "POST",
      body: JSON.stringify({ is_active: isActive }),
    }),
  searchKnowledge: (query: string, kind: string) =>
    request<KnowledgeEvidence[]>("/v1/knowledge/search", {
      method: "POST",
      body: JSON.stringify({ query, kind: kind || null, limit: 3 }),
    }),
  createTask: (goal: string) =>
    request<Task>("/v1/tasks", { method: "POST", body: JSON.stringify({ goal }) }),
  confirmTask: (id: string, confirmed: boolean, idempotencyKey: string) =>
    request<Task>(`/v1/tasks/${id}/confirm`, {
      method: "POST",
      body: JSON.stringify({ confirmed, idempotency_key: idempotencyKey }),
    }),
  cancelTask: (id: string) => request<Task>(`/v1/tasks/${id}/cancel`, { method: "POST" }),
  retryTask: (id: string, idempotencyKey: string) =>
    request<Task>(`/v1/tasks/${id}/retry`, {
      method: "POST",
      body: JSON.stringify({ idempotency_key: idempotencyKey }),
    }),
  handoffTask: (id: string, reason: string) =>
    request<Task>(`/v1/tasks/${id}/handoff`, { method: "POST", body: JSON.stringify({ reason }) }),
  downloadArtifact: async (id: string, title: string) => {
    const response = await authorizedFetch(`/v1/artifacts/${id}/download`);
    if (!response.ok) throw await responseError(response);
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = `${title}.md`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  },
  streamEvents: async (
    id: string,
    after: number,
    onEvent: (event: StreamEvent) => void,
    signal: AbortSignal,
  ) => {
    const response = await authorizedFetch(`/v1/tasks/${id}/events?format=ag_ui&after=${after}`, {
      headers: { Accept: "text/event-stream" },
      signal,
    });
    if (!response.ok) throw await responseError(response);
    if (!response.body) throw new Error("浏览器不支持事件流读取。");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done }).replace(/\r\n/g, "\n");
      let boundary = buffer.indexOf("\n\n");
      while (boundary >= 0) {
        const block = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        let seq = after;
        let type = "message";
        const data: string[] = [];
        for (const line of block.split("\n")) {
          if (line.startsWith("id:")) seq = Number(line.slice(3).trim());
          else if (line.startsWith("event:")) type = line.slice(6).trim();
          else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
        }
        if (type !== "message" || data.length) {
          onEvent({ seq, type, data: data.length ? JSON.parse(data.join("\n")) : null });
        }
        after = seq;
        boundary = buffer.indexOf("\n\n");
      }
      if (done) break;
    }
  },
};
