import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Bot, CheckCircle2, Circle, ExternalLink, LoaderCircle, MessageSquare, Pencil, Plus, RefreshCw, Save, Send, Sparkles, Trash2, XCircle } from "lucide-react";
import {
  API_BASE_URL,
  createConversation,
  createPipelineDraft,
  deleteConversation,
  getConversationBySessionNumber,
  getConversations,
  getLatestTrendReport,
  getPipelineAgents,
  getPipelineRun,
  getProducts,
  retryPipelineRun,
  sendChatMessage,
  updatePipelineAgent
} from "../api/client";
import ProductCatalog, { ProductBriefDetails } from "./ProductCatalog";

const stageIcons = {
  trend_research: "01",
  strategy: "02",
  ghostwriter: "03",
  hook_editor: "04",
  brand_editor: "05",
  fact_policy: "06",
  chief: "07"
};

const agentProfiles = {
  trend_research: { tint: "#38a3c8", shade: "#d9f3fb" },
  strategy: { tint: "#6674d9", shade: "#e6e9ff" },
  ghostwriter: { tint: "#a36bd8", shade: "#f2e5ff" },
  hook_editor: { tint: "#ea8a4d", shade: "#fff0e0" },
  brand_editor: { tint: "#d55d83", shade: "#ffe6ee" },
  fact_policy: { tint: "#2d9c78", shade: "#dff7ed" },
  chief: { tint: "#2e607f", shade: "#dcecf5" }
};

const defaultStages = [
  ["trend_research", "Trend Researcher", "Аналитик трендов", "Проверяет публичный контекст и источники"],
  ["strategy", "Content Strategist", "Контент-стратег", "Определяет угол, аудиторию и CTA"],
  ["ghostwriter", "Ghostwriter", "Автор черновиков", "Готовит три оригинальных варианта"],
  ["hook_editor", "Hook Editor", "Редактор первой строки", "Усиливает ясность первой строки"],
  ["brand_editor", "Brand & Clarity Editor", "Редактор тона и ясности", "Приводит текст к тону бренда"],
  ["fact_policy", "Fact & Policy Reviewer", "Проверяющий факты и правила", "Проверяет факты и риски"],
  ["chief", "Chief Agent", "Главный редактор", "Собирает итог и рекомендации"]
].map(([id, name, russianName, role], index) => ({ id, name, russianName, role, sequence: index + 1, status: "pending" }));

function StageStatus({ status }) {
  if (status === "completed") return <CheckCircle2 size={17} aria-label="Готово" />;
  if (status === "failed") return <XCircle size={17} aria-label="Ошибка" />;
  if (status === "running") return <LoaderCircle size={17} className="spin" aria-label="Выполняется" />;
  return <Circle size={17} aria-label="Ожидание" />;
}

function formatSessionDate(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Дата неизвестна";
  return new Intl.DateTimeFormat("ru-RU", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }).format(date);
}

function formatTokens(value) {
  return new Intl.NumberFormat("ru-RU").format(value || 0);
}

function formatUsd(value) {
  const amount = Number(value || 0);
  const digits = amount > 0 && amount < 0.01 ? 4 : 2;
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: digits,
    maximumFractionDigits: digits
  }).format(amount);
}

function sourceDestination(rawUrl) {
  try {
    const url = new URL(rawUrl);
    if (!['http:', 'https:'].includes(url.protocol)) return null;
    return { href: url.href, host: url.hostname.replace(/^www\./, '') };
  } catch {
    return null;
  }
}

function PipelineSource({ artifact }) {
  const destination = sourceDestination(artifact.url);
  if (!destination) return <p className="source-chip-unavailable">{artifact.title}</p>;

  const label = artifact.title || destination.host;
  const hint = `Перейти на ${destination.host}: ${destination.href}`;
  return <a className="source-chip" href={destination.href} target="_blank" rel="noreferrer" title={hint} aria-label={`${label}. ${hint}`}>
    <ExternalLink size={13} aria-hidden="true" />
    <span className="source-chip-label">{label}</span>
    <span className="source-chip-tooltip" aria-hidden="true">
      <span>Перейти на</span>
      <strong>{destination.host}</strong>
      <small>{destination.href}</small>
    </span>
  </a>;
}

function statusLabel(status) {
  return { queued: "в очереди", running: "в работе", completed: "завершена", failed: "ошибка", interrupted: "прервана" }[status] || "без запусков";
}

const terminal = (run) => ["completed", "failed", "interrupted"].includes(run?.status);

export default function AiStudio({ sessionNumber, drafts, onNavigateSession, onNavigateTrendRadar, onDraftCreated }) {
  const [sessions, setSessions] = useState([]);
  const [conversation, setConversation] = useState(null);
  const [activeRun, setActiveRun] = useState(null);
  const [selectedRun, setSelectedRun] = useState(null);
  const run = !selectedRun || selectedRun.id === activeRun?.id ? activeRun : selectedRun;
  const runningStage = run?.stages?.find((stage) => stage.status === "running");
  const draftKey = sessionNumber ?? "new";
  const [draft, setDraft] = useState(() => drafts.current.get(draftKey) || { text: "", customPrompt: "" });
  const { text, customPrompt } = draft;
  const [savedDrafts, setSavedDrafts] = useState({});
  const [retrying, setRetrying] = useState(false);
  const [sessionError, setSessionError] = useState(null);
  const [historyError, setHistoryError] = useState("");
  const [configsError, setConfigsError] = useState("");
  const [historyOpen, setHistoryOpen] = useState(false);
  const [progressOpen, setProgressOpen] = useState(false);
  const [products, setProducts] = useState(null);
  const [productLoadError, setProductLoadError] = useState("");
  const [productSelection, setProductSelection] = useState(null);
  const [loading, setLoading] = useState(Boolean(sessionNumber));
  const [sending, setSending] = useState(false);
  const [creatingDraft, setCreatingDraft] = useState("");
  const [deletingSession, setDeletingSession] = useState("");
  const [error, setError] = useState("");
  const [trendReport, setTrendReport] = useState(null);
  const [agentConfigs, setAgentConfigs] = useState([]);
  const [openAgentId, setOpenAgentId] = useState("");
  const [editingAgentId, setEditingAgentId] = useState("");
  const [agentDraft, setAgentDraft] = useState(null);
  const [savingAgent, setSavingAgent] = useState("");
  const [agentConfigError, setAgentConfigError] = useState("");
  const [agentConfigNotice, setAgentConfigNotice] = useState("");
  const sourceRef = useRef(null);
  const sourceGenerationRef = useRef(0);

  const mounted = useRef(false);
  const productRequest = useRef(0);
  const sessionRequest = useRef(0);
  const submitLock = useRef(false);
  const draftLock = useRef(false);
  const newConversation = useRef(null);
  const historyToggle = useRef(null);
  const progressToggle = useRef(null);

  const closeEventSource = useCallback(() => {
    sourceRef.current?.close();
    sourceRef.current = null;
    sourceGenerationRef.current += 1;
  }, []);

  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      closeEventSource();
    };
  }, [closeEventSource]);

  function changeDraft(values) {
    const next = { ...draft, ...values };
    drafts.current.set(draftKey, next);
    setDraft(next);
  }

  function togglePanel(open, setOpen, panelId, trigger) {
    setOpen(open);
    requestAnimationFrame(() => {
      if (!mounted.current) return;
      if (open) document.getElementById(panelId)?.focus();
      else trigger.current?.focus();
    });
  }

  const refreshSessions = useCallback(async () => {
    try {
      const data = await getConversations();
      if (!mounted.current) return;
      if (!Array.isArray(data?.items)) throw new Error("Некорректный ответ истории.");
      setSessions(data.items);
      setHistoryError("");
    } catch (err) {
      if (mounted.current) setHistoryError(err.message);
    }
  }, []);

  const refreshAgentConfigs = useCallback(async () => {
    try {
      const items = await getPipelineAgents();
      if (!mounted.current) return;
      if (!Array.isArray(items)) throw new Error("Некорректный ответ настроек агентов.");
      setAgentConfigs(items);
      setConfigsError("");
    } catch (err) {
      if (mounted.current) setConfigsError(err.message);
    }
  }, []);

  const connect = useCallback((runId) => {
    closeEventSource();
    const generation = sourceGenerationRef.current;
    const source = new EventSource(`${API_BASE_URL}/api/v1/pipeline-runs/${runId}/events`, { withCredentials: true });
    sourceRef.current = source;
    let finished = false;
    const current = () => mounted.current && sourceGenerationRef.current === generation;
    function applyRun(next) {
      if (!current() || finished || next.id !== runId) return;
      setActiveRun(next);
      if (!terminal(next)) return;
      finished = true;
      source.close();
      getConversationBySessionNumber(sessionNumber).then((data) => {
        if (current() && data?.sessionNumber === sessionNumber) setConversation(data);
      }).catch(() => {
        if (current()) setError("Результат сохранён. Перезагрузите сессию, чтобы обновить переписку.");
      });
      void refreshSessions();
    }
    const update = (event) => {
      const payload = JSON.parse(event.data);
      applyRun(payload.run || payload);
    };
    ["snapshot", "run_started", "stage_started", "stage_completed", "stage_failed", "candidate_ready", "run_completed", "run_queued"].forEach((name) => source.addEventListener(name, update));
    source.onerror = () => {
      if (!current() || finished) return;
      getPipelineRun(runId).then((next) => {
        if (terminal(next)) applyRun(next);
      }).catch(() => {});
    };
  }, [closeEventSource, refreshSessions, sessionNumber]);

  const loadSession = useCallback(async () => {
    if (!sessionNumber) return;
    const request = ++sessionRequest.current;
    const current = () => mounted.current && sessionRequest.current === request;
    setLoading(true);
    try {
      const data = await getConversationBySessionNumber(sessionNumber);
      if (!current()) return;
      if (data?.sessionNumber !== sessionNumber) throw new Error("Сервер вернул некорректную сессию.");
      setConversation(data);
      setSessionError(null);
      const latestRun = data.runs?.[0] || null;
      setActiveRun(latestRun);
      if (latestRun && !terminal(latestRun)) connect(latestRun.id);
    } catch (err) {
      if (current()) setSessionError(err);
    } finally {
      if (current()) setLoading(false);
    }
  }, [connect, sessionNumber]);

  useEffect(() => {
    void loadSession();
    void refreshSessions();
    void refreshAgentConfigs();
    getLatestTrendReport().then((report) => {
      if (mounted.current) setTrendReport(report);
    }).catch(() => {});
  }, [loadSession, refreshAgentConfigs, refreshSessions]);

  const refreshProducts = useCallback(async () => {
    const request = ++productRequest.current;
    try {
      const items = await getProducts();
      if (!mounted.current || request !== productRequest.current) return;
      if (!Array.isArray(items)) throw new Error("Некорректный ответ каталога.");
      setProducts(items);
      setProductLoadError("");
    } catch (err) {
      if (mounted.current && request === productRequest.current) setProductLoadError(err.message);
    }
  }, []);

  useEffect(() => { void refreshProducts(); }, [refreshProducts]);

  const lastProduct = conversation?.runs?.[0]?.product;
  const selectedProductId = productSelection ?? lastProduct?.id ?? "";

  function onProductSaved(product, created) {
    if (!mounted.current) return;
    setProducts((items) => [product, ...(items || []).filter((item) => item.id !== product.id)]);
    if (created) setProductSelection(product.id);
    void refreshProducts();
  }

  async function submit(event) {
    event.preventDefault();
    if (!text.trim() || submitLock.current || loading || (sessionNumber && !conversation)) return;
    submitLock.current = true;
    setSending(true);
    setError("");
    try {
      const activeConversation = conversation || newConversation.current || await createConversation();
      if (!sessionNumber) newConversation.current = activeConversation;
      if (!mounted.current) return;
      const response = await sendChatMessage(activeConversation.id, text.trim(), customPrompt.trim(), selectedProductId);
      if (!mounted.current) return;
      changeDraft({ text: "", customPrompt: "" });
      if (!sessionNumber) {
        onNavigateSession?.(activeConversation.sessionNumber);
        return;
      }
      closeEventSource();
      setSelectedRun(null);
      setActiveRun(null);
      try {
        const data = await getConversationBySessionNumber(sessionNumber);
        if (mounted.current && data?.sessionNumber === sessionNumber) setConversation(data);
      } catch {
        if (mounted.current) setError("Задача отправлена. Переписка обновится после завершения.");
      }
      if (mounted.current) connect(response.pipelineRunId);
      void refreshSessions();
    } catch (err) {
      if (mounted.current) setError(err.message);
    } finally {
      submitLock.current = false;
      if (mounted.current) setSending(false);
    }
  }

  async function retry() {
    if (!run || retrying || sending) return;
    setRetrying(true);
    setError("");
    try {
      const next = await retryPipelineRun(run.id);
      if (!mounted.current) return;
      setActiveRun(next);
      setSelectedRun(null);
      connect(next.id);
    } catch (err) {
      if (mounted.current) setError(err.message);
    } finally {
      if (mounted.current) setRetrying(false);
    }
  }

  async function createDraft(candidateId) {
    if (!run || draftLock.current) return;
    const key = `${run.id}:${candidateId}`;
    draftLock.current = true;
    setCreatingDraft(candidateId);
    setError("");
    try {
      const created = await createPipelineDraft(run.id, candidateId);
      if (mounted.current) setSavedDrafts((items) => ({ ...items, [key]: created.id }));
    } catch (err) {
      if (mounted.current) setError(err.message);
    } finally {
      draftLock.current = false;
      if (mounted.current) setCreatingDraft("");
    }
  }

  function beginAgentEdit(config) {
    setAgentDraft({ ...config });
    setEditingAgentId(config.id);
    setAgentConfigError("");
    setAgentConfigNotice("");
  }

  function cancelAgentEdit() {
    setEditingAgentId("");
    setAgentDraft(null);
    setAgentConfigError("");
  }

  function updateAgentDraft(field, value) {
    setAgentDraft((current) => ({ ...current, [field]: value }));
  }

  async function saveAgentConfig(event) {
    event.preventDefault();
    if (!agentDraft || savingAgent) return;
    setSavingAgent(agentDraft.id);
    setAgentConfigError("");
    try {
      const saved = await updatePipelineAgent(agentDraft.id, {
        name: agentDraft.name,
        russianName: agentDraft.russianName,
        role: agentDraft.role,
        description: agentDraft.description,
        instructions: agentDraft.instructions
      });
      setAgentConfigs((items) => items.map((item) => item.id === saved.id ? saved : item));
      setEditingAgentId("");
      setAgentDraft(null);
      setAgentConfigNotice("Изменения сохранены и применятся к следующей генерации.");
    } catch (err) {
      setAgentConfigError(err.message);
    } finally {
      setSavingAgent("");
    }
  }

  function selectRun(runId) {
    const selected = conversation?.runs?.find((item) => item.id === runId);
    if (!selected) return;
    setSelectedRun(selected);
  }

  async function removeSession(session) {
    const confirmed = window.confirm(`Удалить сессию №${session.sessionNumber}? Восстановить её будет нельзя.`);
    if (!confirmed) return;

    setDeletingSession(session.id);
    setError("");
    try {
      if (session.sessionNumber === sessionNumber) closeEventSource();
      await deleteConversation(session.id);
      await refreshSessions();
      drafts.current.delete(session.sessionNumber);
      if (mounted.current && session.sessionNumber === sessionNumber) onNavigateSession?.(null);
    } catch (err) {
      if (mounted.current) setError(err.message);
    } finally {
      if (mounted.current) setDeletingSession("");
    }
  }

  return (
    <section className="ai-studio" aria-label="AI Studio">
      <header className="studio-header">
        <div>
          <h1>{sessionNumber ? `Сессия №${sessionNumber}` : "Новая сессия"}</h1>
        </div>
        <Sparkles size={28} aria-hidden="true" />
      </header>

      {error ? <div className="state-banner error" role="alert"><XCircle size={18} />{error}</div> : null}

      <div className="studio-workspace">
        <aside id="studio-history" tabIndex={-1} className="panel session-history" data-open={historyOpen} aria-label="История сессий">
          <div className="panel-header">
            <div><p className="eyebrow">История</p><h2>Сессии</h2></div>
            <button type="button" className="icon-button" aria-label="Новая сессия" title="Новая сессия" onClick={() => onNavigateSession?.(null)}><Plus size={18} /></button>
          </div>
          <button type="button" className="ghost-button mobile-panel-close" onClick={() => togglePanel(false, setHistoryOpen, "studio-history", historyToggle)}>Свернуть историю</button>
          <button type="button" className="ghost-button session-new-button" onClick={() => onNavigateSession?.(null)}><Plus size={16} />Новая сессия</button>
          {historyError ? <div className="state-banner error" role="alert">История недоступна. <button type="button" className="ghost-button" onClick={refreshSessions}>Повторить</button></div> : null}
          <div className="session-list">
            {sessions.map((session) => (
              <div className={`session-card ${session.sessionNumber === sessionNumber ? "active" : ""}`} key={session.sessionNumber}>
                <button type="button" className="session-card-open" aria-current={session.sessionNumber === sessionNumber ? "page" : undefined} onClick={() => onNavigateSession?.(session.sessionNumber)}>
                  <span>Сессия №{session.sessionNumber}</span>
                  <strong>{session.title}</strong>
                  <small>{formatSessionDate(session.updatedAt)} · {statusLabel(session.lastRunStatus)}</small>
                  {session.lastMessagePreview ? <em>{session.lastMessagePreview}</em> : null}
                </button>
                <button
                  type="button"
                  className="session-delete-button"
                  aria-label={`Удалить сессию №${session.sessionNumber}`}
                  title="Удалить сессию"
                  disabled={deletingSession === session.id}
                  onClick={() => removeSession(session)}
                ><Trash2 size={16} /></button>
              </div>
            ))}
            {!sessions.length && !loading && !historyError ? <div className="empty-state">История появится после первой генерации.</div> : null}
          </div>
        </aside>

        <div className="studio-main">
          <div className="studio-mobile-actions">
            <button ref={historyToggle} className="ghost-button" type="button" aria-expanded={historyOpen} aria-controls="studio-history" onClick={() => togglePanel(!historyOpen, setHistoryOpen, "studio-history", historyToggle)}>Сессии</button>
            <button ref={progressToggle} className="ghost-button" type="button" aria-expanded={progressOpen} aria-controls="studio-progress" onClick={() => togglePanel(!progressOpen, setProgressOpen, "studio-progress", progressToggle)}>Агенты и прогресс</button>
            {run ? <span className="studio-mobile-status" role="status">{statusLabel(run.status)}{runningStage?.russianName ? " · " + runningStage.russianName : ""}</span> : null}
          </div>
          {loading ? <p className="state-banner" role="status">Загружаю сессию…</p> : null}
          {!loading && sessionError ? <div className="state-banner error" role="alert">
            {sessionError.status === 404 ? "Сессия не найдена." : "Не удалось загрузить сессию. " + sessionError.message}
            {sessionError.status !== 404 ? <button type="button" className="ghost-button" onClick={loadSession}>Повторить</button> : null}
          </div> : null}
          <div className="studio-grid">
            <article className="panel studio-chat">
              <div className="panel-header"><div><p className="eyebrow">Диалог</p><h2>{conversation?.title || "Задача для главного агента"}</h2></div><MessageSquare size={20} /></div>
              {(!sessionNumber || conversation) ? <form className="chat-compose" onSubmit={submit}>
                <div className="studio-product-select">
                  <label htmlFor="studio-product">Продукт</label>
                  <select id="studio-product" value={selectedProductId} onChange={(event) => setProductSelection(event.target.value)} disabled={sending || loading}>
                    <option value="">Без продукта</option>
                    {lastProduct && !products?.some((item) => item.id === lastProduct.id) ? <option value={lastProduct.id}>{lastProduct.name}</option> : null}
                    {products?.map(({ id, name }) => <option key={id} value={id}>{name}</option>)}
                  </select>
                </div>
                <div className="studio-task">
                  <label htmlFor="studio-task">Задача</label>
                  <textarea id="studio-task" value={text} onChange={(event) => changeDraft({ text: event.target.value })} maxLength={4000} disabled={sending} placeholder="Например, подготовь пост о типичной ошибке в B2B-воронке" />
                </div>
                <details className="chat-custom-prompt chat-prompt-editor">
                  <summary>Дополнительные инструкции</summary>
                  <textarea
                    aria-label="Дополнительные инструкции для этого запуска"
                    value={customPrompt}
                    onChange={(event) => changeDraft({ customPrompt: event.target.value })}
                    maxLength={6000}
                    disabled={sending}
                    placeholder="Для этого запуска укажите продукт, аудиторию, тон и следующий шаг для читателя."
                  />
                </details>
                <button className="primary-button" type="submit" disabled={sending || loading || retrying || !text.trim()}>
                  <Send size={16} /> {sending ? "Запускаю" : conversation ? "Запустить генерацию" : "Создать сессию и запустить"}
                </button>
              </form> : null}
              <ProductCatalog products={products} selectedId={selectedProductId} loadError={productLoadError} onRetry={refreshProducts} onSave={onProductSaved} />
              <div className="chat-history">
                {conversation?.messages?.map((message) => {
                  const messageRun = message.role === "user" ? conversation.runs?.find((item) => item.messageId === message.id) : null;
                  return (
                    <div className={`chat-message ${message.role}`} key={message.id}>
                      <strong>{message.role === "user" ? "Вы" : "Chief Agent"}</strong>
                      <p>{message.content}</p>
                      {messageRun?.product ? <ProductBriefDetails product={messageRun.product} /> : null}
                      {messageRun?.customPrompt ? <details className="chat-custom-prompt">
                        <summary>Кастомный промпт</summary>
                        <p>{messageRun.customPrompt}</p>
                      </details> : null}
                      {messageRun ? <button type="button" className="chat-run-link" onClick={() => selectRun(messageRun.id)}>Открыть генерацию</button> : null}
                    </div>
                  );
                })}
                {!conversation?.messages?.length && !loading && !sessionError ? <div className="empty-state">Опишите идею, аудиторию или ссылку на исследование. Результат появится в этой переписке.</div> : null}
              </div>

            </article>

            <aside id="studio-progress" tabIndex={-1} className="panel pipeline-panel" data-open={progressOpen}>
              <div className="panel-header"><div><p className="eyebrow">Pipeline</p><h2>Агенты и прогресс</h2></div><Bot size={20} /></div>
              <button type="button" className="ghost-button mobile-panel-close" onClick={() => togglePanel(false, setProgressOpen, "studio-progress", progressToggle)}>Свернуть прогресс</button>
              {conversation?.runs?.length ? <label className="run-picker">Генерация<select value={run?.id || ""} onChange={(event) => selectRun(event.target.value)}>{conversation.runs.map((item) => <option key={item.id} value={item.id}>{formatSessionDate(item.createdAt)} · {statusLabel(item.status)}</option>)}</select></label> : null}
              <div className="pipeline-progress"><span style={{ width: `${run?.progress || 0}%` }} /></div>
              <p className="progress-label">{run ? `${run.progress}% · ${statusLabel(run.status)}` : "Ожидание задачи"}</p>
              {run?.usage?.model ? <section className={`pipeline-cost ${run.usage.pricingAvailable ? "" : "pipeline-cost-unpriced"}`}>
                <div><p className="eyebrow">Расход генерации</p><strong>{run.usage.pricingAvailable ? formatUsd(run.usage.totalCostUsd) : "Цена не задана"}</strong></div>
                <span>{formatTokens(run.usage.inputTokens + run.usage.outputTokens)} токенов · {run.usage.webSearchCalls ? `${run.usage.webSearchCalls} поиск` : "без поиска"}</span>
              </section> : null}
              {configsError ? <div className="state-banner error" role="alert">Настройки агентов недоступны. <button className="ghost-button" type="button" onClick={refreshAgentConfigs}>Повторить</button></div> : null}
              <div className="agent-cards">
                {(run?.stages || (agentConfigs.length ? agentConfigs : defaultStages)).map((stage) => {
                  const profile = agentProfiles[stage.id] || { tint: "#64748b", shade: "#e7edf4" };
                  const editableConfig = agentConfigs.find((item) => item.id === stage.id) || stage;
                  const isEditing = editingAgentId === stage.id && agentDraft?.id === stage.id;
                  return (
                    <details className={`agent-card ${stage.status || "pending"}`} key={stage.id} open={openAgentId === stage.id} onToggle={(event) => { const { open } = event.currentTarget; setOpenAgentId((current) => open ? stage.id : current === stage.id ? "" : current); }}>
                      <summary>
                        <span className="agent-identity" aria-hidden="true">
                          <span className="agent-number">{stageIcons[stage.id]}</span>
                          <span className="agent-avatar" style={{ "--agent-tint": profile.tint, "--agent-shade": profile.shade }}>
                            <span className="agent-avatar-head" />
                            <span className="agent-avatar-body" />
                          </span>
                        </span>
                        <span className="agent-copy">
                          <strong>{stage.name}</strong>
                          <span className="agent-russian-name">{stage.russianName || "AI-агент"}</span>
                          <small>{stage.role}</small>
                        </span>
                        <span className="agent-status"><StageStatus status={stage.status || "pending"} /></span>
                      </summary>
                    <div className="agent-card-body">
                      {isEditing ? <form className="agent-editor" onSubmit={saveAgentConfig}>
                        <p className="agent-config-note">Вы редактируете конфигурацию для следующей генерации. Открытый запуск не изменится.</p>
                        <label>Имя агента<input value={agentDraft.name} maxLength={80} required onChange={(event) => updateAgentDraft("name", event.target.value)} /></label>
                        <label>Название роли<input value={agentDraft.russianName} maxLength={120} required onChange={(event) => updateAgentDraft("russianName", event.target.value)} /></label>
                        <label>Краткое назначение<input value={agentDraft.role} maxLength={240} required onChange={(event) => updateAgentDraft("role", event.target.value)} /></label>
                        <label>Цель<textarea value={agentDraft.description} maxLength={600} required onChange={(event) => updateAgentDraft("description", event.target.value)} /></label>
                        <label>Рабочая инструкция<textarea value={agentDraft.instructions} maxLength={6000} required onChange={(event) => updateAgentDraft("instructions", event.target.value)} /></label>
                        {agentConfigError ? <p className="agent-error">{agentConfigError}</p> : null}
                        <div className="agent-editor-actions">
                          <button className="primary-button" type="submit" disabled={savingAgent === stage.id}><Save size={15} />{savingAgent === stage.id ? "Сохраняю…" : "Сохранить изменения"}</button>
                          <button className="ghost-button" type="button" disabled={savingAgent === stage.id} onClick={cancelAgentEdit}>Отменить</button>
                        </div>
                      </form> : <>
                        <div className="agent-detail-heading">
                          <div><p className="eyebrow">Как работает</p><p>{stage.description || editableConfig.description || stage.role}</p></div>
                          <button className="ghost-button agent-edit-button" type="button" disabled={!agentConfigs.some((item) => item.id === stage.id)} onClick={() => beginAgentEdit(editableConfig)}><Pencil size={15} />Редактировать</button>
                        </div>
                        {agentConfigNotice ? <p className="agent-config-notice">{agentConfigNotice}</p> : null}
                        <dl className="agent-details-list">
                          <div><dt>Позиция</dt><dd>{stage.sequence || editableConfig.sequence || "—"} из 7</dd></div>
                          <div><dt>Получает</dt><dd>Задачу оператора и результаты предыдущих этапов{stage.id === "trend_research" ? "; также свежий контекст радара" : ""}.</dd></div>
                          <div><dt>Инструменты</dt><dd>{stage.usesWebSearch ? "Поиск по публичным источникам" : "Только переданный контекст"}</dd></div>
                          <div><dt>Защита</dt><dd>Серверные правила и формат ответа неизменяемы.</dd></div>
                        </dl>
                        <section className="agent-instructions"><p className="eyebrow">Рабочая инструкция</p><pre>{stage.instructions || "Для этого исторического запуска инструкция не была сохранена."}</pre></section>
                        {stage.usage?.model ? <section className="agent-usage">
                          <div className="agent-usage-heading"><p className="eyebrow">Расход этапа</p><strong>{stage.usage.pricingAvailable ? formatUsd(stage.usage.totalCostUsd) : "Цена не задана"}</strong></div>
                          <dl>
                            <div><dt>Модель</dt><dd>{stage.usage.model}</dd></div>
                            <div><dt>Вход</dt><dd>{formatTokens(stage.usage.inputTokens)} токенов</dd></div>
                            <div><dt>Выход</dt><dd>{formatTokens(stage.usage.outputTokens)} токенов</dd></div>
                            {stage.usage.cachedInputTokens ? <div><dt>Из кэша</dt><dd>{formatTokens(stage.usage.cachedInputTokens)} токенов</dd></div> : null}
                            {stage.usage.reasoningTokens ? <div><dt>Рассуждения</dt><dd>{formatTokens(stage.usage.reasoningTokens)} токенов</dd></div> : null}
                            {stage.usage.webSearchCalls ? <div><dt>Web search</dt><dd>{stage.usage.webSearchCalls} запрос{stage.usage.webSearchCalls === 1 ? "" : "а"}</dd></div> : null}
                          </dl>
                          {!stage.usage.pricingAvailable ? <p className="agent-warning">Токены сохранены, но тариф для этой модели пока не настроен.</p> : null}
                        </section> : null}
                        {stage.summary ? <section className="agent-runtime"><p className="eyebrow">Результат этапа</p><p>{stage.summary}</p></section> : null}
                        {Object.keys(stage.output || {}).length ? <section className="agent-runtime"><p className="eyebrow">Структурированный результат</p><pre>{JSON.stringify(stage.output, null, 2)}</pre></section> : null}
                        {stage.warnings?.length ? <p className="agent-warning">{stage.warnings.join(" ")}</p> : null}
                        {stage.error ? <p className="agent-error">{stage.error}</p> : null}
                        {stage.artifacts?.length ? <section className="agent-sources" aria-label="Источники этапа">
                          {stage.artifacts.map((artifact, index) => <PipelineSource artifact={artifact} key={`${artifact.url || artifact.title}-${index}`} />)}
                        </section> : null}
                      </>}
                    </div>
                    </details>
                  );
                })}
              </div>
              {["failed", "interrupted"].includes(run?.status) ? <button type="button" className="ghost-button" disabled={retrying || sending} onClick={retry}><RefreshCw size={16} />{retrying ? "Возобновляю…" : "Возобновить с незавершённого этапа"}</button> : null}
            </aside>
          </div>

          {trendReport?.status === "completed" ? <section className="studio-trend-context">
            <div><p className="eyebrow">Контекст Радара AI-возможностей</p><strong>{trendReport.topic}</strong><span>{trendReport.opportunity?.revenueModel || "Модель дохода уточняется"} · {trendReport.sources?.length || 0} источников</span></div>
            <button type="button" className="ghost-button" onClick={() => onNavigateTrendRadar?.()}>Открыть радар</button>
          </section> : null}
          <section className="panel candidates-panel">
            <div className="panel-header"><div><p className="eyebrow">Финальный результат</p><h2>Выберите вариант для черновика</h2></div></div>
            {run?.finalRecommendation ? <p className="chief-summary">{run.finalRecommendation}</p> : null}
            <div className="candidate-grid">
              {run?.candidates?.map((candidate, index) => {
                const savedId = savedDrafts[`${run.id}:${candidate.id}`];
                return (
                <article className="candidate" key={candidate.id}>
                  <span>Вариант {index + 1} · оценка {candidate.score}</span>
                  <p>{candidate.text}</p>
                  {candidate.rationale ? <small>{candidate.rationale}</small> : null}
                  {candidate.warnings?.length ? <small className="agent-error">{candidate.warnings.join(" ")}</small> : null}
                  {savedId ? <p className="draft-saved" role="status">Черновик сохранён. <a href="/#queue" onClick={(event) => {
                    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                    event.preventDefault();
                    onDraftCreated?.(savedId);
                  }}>В очередь</a></p> : <button className="primary-button" type="button" disabled={Boolean(creatingDraft) || run?.status !== "completed"} onClick={() => createDraft(candidate.id)}>
                    {creatingDraft === candidate.id ? "Создаю…" : "Создать черновик"}
                  </button>}
                </article>
              ); })}
              {!run?.candidates?.length ? <div className="empty-state">После работы Ghostwriter и Chief Agent здесь появятся варианты.</div> : null}
            </div>
          </section>
        </div>
      </div>
    </section>
  );
}
