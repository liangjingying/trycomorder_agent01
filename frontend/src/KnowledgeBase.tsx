import { useCallback, useEffect, useState } from "react";
import {
  AlertCircle,
  BookOpen,
  CheckCircle2,
  Clock3,
  FilePlus2,
  FileText,
  LoaderCircle,
  RotateCcw,
  Search,
  ShieldCheck,
  X,
} from "lucide-react";
import { api } from "./api";
import type { KnowledgeDocument, KnowledgeEvidence, User } from "./api";

const kindLabels: Record<string, string> = {
  after_sales_policy: "售后政策",
  product_manual: "产品手册",
  order_reference: "订单说明",
  office_sop: "办公制度",
};

const statusLabels: Record<KnowledgeDocument["status"], string> = {
  current: "当前生效",
  scheduled: "等待生效",
  expired: "已过期",
  disabled: "已停用",
  superseded: "已被取代",
};

const roleOptions = [
  ["customer_service", "业务专员"],
  ["office", "办公角色"],
  ["viewer", "只读访客"],
];

function localDateTime(value = new Date()) {
  const local = new Date(value.getTime() - value.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 16);
}

interface EditorState {
  mode: "create" | "version";
  documentKey: string;
  title: string;
  kind: string;
  version: string;
  content: string;
  sourceUri: string;
  acl: string[];
  effectiveAt: string;
  expiresAt: string;
  isActive: boolean;
}

function emptyEditor(): EditorState {
  return {
    mode: "create",
    documentKey: "",
    title: "",
    kind: "after_sales_policy",
    version: "1.0",
    content: "",
    sourceUri: "",
    acl: ["customer_service", "office", "viewer"],
    effectiveAt: localDateTime(),
    expiresAt: "",
    isActive: true,
  };
}

function versionEditor(document: KnowledgeDocument): EditorState {
  return {
    mode: "version",
    documentKey: document.document_key,
    title: document.title,
    kind: document.kind,
    version: "",
    content: document.content,
    sourceUri: "",
    acl: document.acl,
    effectiveAt: localDateTime(),
    expiresAt: "",
    isActive: true,
  };
}

export function KnowledgeBase({ user }: { user: User }) {
  const canManage = user.roles.includes("office");
  const [documents, setDocuments] = useState<KnowledgeDocument[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [query, setQuery] = useState("");
  const [searchKind, setSearchKind] = useState("");
  const [searching, setSearching] = useState(false);
  const [evidence, setEvidence] = useState<KnowledgeEvidence[] | null>(null);

  const loadDocuments = useCallback(async () => {
    setLoading(true);
    try {
      const next = await api.listKnowledgeDocuments();
      setDocuments(next);
      setSelectedId((current) => current && next.some((document) => document.id === current) ? current : next[0]?.id ?? null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "知识文档加载失败。");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadDocuments();
  }, [loadDocuments]);

  const selected = documents.find((document) => document.id === selectedId) ?? null;

  async function saveDocument(event: React.FormEvent) {
    event.preventDefault();
    if (!editor || saving) return;
    setSaving(true);
    setError(null);
    try {
      const next = await api.createKnowledgeDocument({
        document_key: editor.documentKey.trim(),
        title: editor.title.trim(),
        kind: editor.kind,
        version: editor.version.trim(),
        content: editor.content,
        source_uri: editor.sourceUri.trim() || undefined,
        acl: editor.acl,
        effective_at: new Date(editor.effectiveAt).toISOString(),
        expires_at: editor.expiresAt ? new Date(editor.expiresAt).toISOString() : undefined,
        is_active: editor.isActive,
      });
      setDocuments(next);
      setSelectedId(next.find((document) => document.document_key === editor.documentKey && document.version === editor.version.trim())?.id ?? null);
      setEditor(null);
      setEvidence(null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "知识文档保存失败。");
    } finally {
      setSaving(false);
    }
  }

  async function setActive(document: KnowledgeDocument, isActive: boolean) {
    setError(null);
    try {
      setDocuments(await api.setKnowledgeDocumentActive(document.id, isActive));
      setEvidence(null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "文档状态更新失败。");
    }
  }

  async function preview(event: React.FormEvent) {
    event.preventDefault();
    if (!query.trim() || searching) return;
    setSearching(true);
    setError(null);
    try {
      setEvidence(await api.searchKnowledge(query.trim(), searchKind));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "检索预览失败。");
    } finally {
      setSearching(false);
    }
  }

  async function readFile(file: File | undefined) {
    if (!file || !editor) return;
    if (file.size > 100_000) {
      setError("单个文本文件不能超过 100 KB。");
      return;
    }
    const content = await file.text();
    setEditor((current) => current ? {
      ...current,
      content,
      title: current.title || file.name.replace(/\.(md|txt)$/i, ""),
      sourceUri: `upload://${file.name}`,
    } : current);
  }

  return (
    <main className="knowledge-page">
      <div className="knowledge-heading">
        <div>
          <span className="section-kicker">企业知识 · 版本与证据</span>
          <h1>知识库运营</h1>
          <p>管理租户内文档、可见角色和生效版本；所有变更保留历史与审计。</p>
        </div>
        {canManage && <button className="primary-button" type="button" onClick={() => setEditor(emptyEditor())}><FilePlus2 size={16} />新建文档</button>}
      </div>

      {error && <div className="error-banner knowledge-error" role="alert"><AlertCircle size={17} />{error}<button onClick={() => setError(null)} aria-label="关闭知识库错误"><X size={15} /></button></div>}

      <section className="knowledge-search-card" aria-label="检索预览">
        <div className="knowledge-card-heading"><div><Search size={17} /><h2>检索预览</h2></div><span>使用当前登录身份与实时版本规则</span></div>
        <form onSubmit={preview}>
          <label htmlFor="knowledge-query">检索问题</label>
          <input id="knowledge-query" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="例如：七天无理由退货政策是什么" required />
          <label htmlFor="knowledge-search-kind">文档类型</label>
          <select id="knowledge-search-kind" value={searchKind} onChange={(event) => setSearchKind(event.target.value)}>
            <option value="">全部类型</option>
            {Object.entries(kindLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
          <button className="primary-button" disabled={searching || !query.trim()}>{searching ? <LoaderCircle className="spin" size={15} /> : <Search size={15} />}执行检索</button>
        </form>
        {evidence && <div className="search-results">
          {evidence.length === 0 ? <p className="knowledge-empty">没有找到当前身份可用的有效证据。</p> : evidence.map((item) => (
            <article key={item.chunk_id}>
              <div><strong>{item.title}</strong><span>{item.version} · {kindLabels[item.kind] ?? item.kind}</span></div>
              <blockquote>{item.citation_span}</blockquote>
              <code>{item.source_uri}</code>
            </article>
          ))}
        </div>}
      </section>

      {editor && canManage && <section className="knowledge-editor" aria-label={editor.mode === "create" ? "新建知识文档" : "新建知识版本"}>
        <div className="knowledge-card-heading"><div><FilePlus2 size={17} /><h2>{editor.mode === "create" ? "新建知识文档" : `为 ${selected?.title ?? editor.documentKey} 新建版本`}</h2></div><button className="icon-button" type="button" aria-label="关闭编辑器" onClick={() => setEditor(null)}><X size={16} /></button></div>
        <form onSubmit={saveDocument}>
          <div className="editor-grid">
            <label>文档标识<input value={editor.documentKey} disabled={editor.mode === "version"} onChange={(event) => setEditor({ ...editor, documentKey: event.target.value })} placeholder="例如 return-policy" pattern="[a-z0-9][a-z0-9-]+" required /></label>
            <label>标题<input value={editor.title} onChange={(event) => setEditor({ ...editor, title: event.target.value })} required /></label>
            <label>文档类型<select value={editor.kind} onChange={(event) => setEditor({ ...editor, kind: event.target.value })}>{Object.entries(kindLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
            <label>版本<input value={editor.version} onChange={(event) => setEditor({ ...editor, version: event.target.value })} placeholder="例如 2026.2" required /></label>
            <label>生效时间<input type="datetime-local" value={editor.effectiveAt} onChange={(event) => setEditor({ ...editor, effectiveAt: event.target.value })} required /></label>
            <label>失效时间（可选）<input type="datetime-local" value={editor.expiresAt} onChange={(event) => setEditor({ ...editor, expiresAt: event.target.value })} /></label>
          </div>
          <label className="editor-source">来源 URI（可选）<input value={editor.sourceUri} onChange={(event) => setEditor({ ...editor, sourceUri: event.target.value })} placeholder="留空则生成本地来源标识" /></label>
          <label className="editor-file">读取 Markdown / 文本文件<input type="file" accept=".md,.txt,text/plain,text/markdown" onChange={(event) => void readFile(event.target.files?.[0])} /></label>
          <label className="editor-content">文档正文<textarea rows={7} value={editor.content} onChange={(event) => setEditor({ ...editor, content: event.target.value })} required /></label>
          <fieldset><legend>可见角色</legend><div className="acl-options">{roleOptions.map(([role, label]) => <label key={role}><input type="checkbox" checked={editor.acl.includes(role)} onChange={(event) => setEditor({ ...editor, acl: event.target.checked ? [...editor.acl, role] : editor.acl.filter((item) => item !== role) })} />{label}</label>)}</div></fieldset>
          <label className="active-checkbox"><input type="checkbox" checked={editor.isActive} onChange={(event) => setEditor({ ...editor, isActive: event.target.checked })} />保存后启用此版本</label>
          <div className="editor-actions"><button className="secondary-button" type="button" onClick={() => setEditor(null)}>取消</button><button className="primary-button" disabled={saving || editor.acl.length === 0}>{saving ? <LoaderCircle className="spin" size={15} /> : <CheckCircle2 size={15} />}保存文档</button></div>
        </form>
      </section>}

      <div className="knowledge-layout">
        <section className="document-library" aria-label="文档版本列表">
          <div className="knowledge-card-heading"><div><BookOpen size={17} /><h2>文档与版本</h2></div><button className="text-button" type="button" onClick={() => void loadDocuments()}><RotateCcw size={13} />刷新</button></div>
          {loading ? <p className="knowledge-empty"><LoaderCircle className="spin" size={16} />正在加载文档</p> : documents.length === 0 ? <p className="knowledge-empty">当前没有可见文档。</p> : <div className="document-list">{documents.map((document) => (
            <button key={document.id} className={`document-row ${selectedId === document.id ? "selected" : ""}`} onClick={() => { setSelectedId(document.id); setEditor(null); }}>
              <span className="document-row-title"><strong>{document.title}</strong><span className={`knowledge-status status-${document.status}`}>{statusLabels[document.status]}</span></span>
              <span>{document.document_key} · {document.version}</span>
              <small>{kindLabels[document.kind] ?? document.kind} · {document.chunk_count} 个分块</small>
            </button>
          ))}</div>}
        </section>

        <section className="document-detail" aria-label="文档详情">
          {!selected ? <div className="knowledge-empty"><FileText size={25} /><p>选择文档以查看内容、来源和版本状态。</p></div> : <>
            <div className="document-detail-heading"><div><span className={`knowledge-status status-${selected.status}`}>{statusLabels[selected.status]}</span><h2>{selected.title}</h2><p>{selected.document_key} · 版本 {selected.version}</p></div>{canManage && <button className="secondary-button" type="button" onClick={() => setEditor(versionEditor(selected))}><FilePlus2 size={14} />新建版本</button>}</div>
            <dl className="document-metadata">
              <div><dt>来源</dt><dd><code>{selected.source_uri}</code></dd></div>
              <div><dt>可见角色</dt><dd>{selected.acl.map((role) => roleOptions.find(([value]) => value === role)?.[1] ?? role).join("、")}</dd></div>
              <div><dt>生效时间</dt><dd>{new Date(selected.effective_at).toLocaleString("zh-CN")}</dd></div>
              <div><dt>失效时间</dt><dd>{selected.expires_at ? new Date(selected.expires_at).toLocaleString("zh-CN") : "长期有效"}</dd></div>
              <div><dt>内容校验</dt><dd><code title={selected.source_hash}>{selected.source_hash.slice(0, 12)}</code></dd></div>
            </dl>
            <pre className="document-content">{selected.content}</pre>
            <div className="document-detail-footer"><span><ShieldCheck size={13} />检索前执行租户、ACL 与有效期过滤</span>{canManage && <button className={selected.is_active ? "secondary-button" : "primary-button"} type="button" onClick={() => void setActive(selected, !selected.is_active)}>{selected.is_active ? "停用此版本" : "启用此版本 / 回滚"}</button>}</div>
          </>}
        </section>
      </div>
      <p className="knowledge-footnote"><Clock3 size={12} />定时生效版本到期后自动参与检索；手动启用历史版本会停用同文档的其他版本。</p>
    </main>
  );
}
