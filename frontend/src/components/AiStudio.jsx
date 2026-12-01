import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ArrowDown, ArrowRight, Bot, ChevronDown, ExternalLink, FileText, History, MessageSquare, Pencil, Plus, Radar, RefreshCw, Send, Sparkles, Trash2 } from "lucide-react";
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
import { Badge, Button, dateTime, Dialog, EmptyState, Loading, Notice, PageHeader, PanelHeader, statusLabel } from "./ui";

const defaultStages = [
  ["trend_research", "Trend Researcher", "Аналитик трендов", "Проверяет публичный контекст и источники"],
  ["strategy", "Content Strategist", "Контент-стратег", "Определяет угол, аудиторию и CTA"],
  ["ghostwriter", "Ghostwriter", "Автор черновиков", "Готовит три оригинальных варианта"],
  ["hook_editor", "Hook Editor", "Редактор первой строки", "Усиливает ясность первой строки"],
  ["brand_editor", "Brand & Clarity Editor", "Редактор тона и ясности", "Приводит текст к тону бренда"],
  ["fact_policy", "Fact & Policy Reviewer", "Проверяющий факты и правила", "Проверяет факты и риски"],
  ["chief", "Chief Agent", "Главный редактор", "Собирает итог и рекомендации"]
].map(([id, name, russianName, role], index) => ({ id, name, russianName, role, sequence: index + 1, status: "pending" }));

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

const terminal = (run) => ["completed", "failed", "interrupted"].includes(run?.status);
const sampleTasks = [
  "Разбери типичную ошибку в B2B-воронке",
  "Подготовь мини-гайд по AI-автоматизации",
  "Предложи идею на основе Радара"
];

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
  const [mobilePanel, setMobilePanel] = useState("");
  const [products, setProducts] = useState(null);
  const [productLoadError, setProductLoadError] = useState("");
  const [productSelection, setProductSelection] = useState(null);
  const [loading, setLoading] = useState(Boolean(sessionNumber));
  const [sending, setSending] = useState(false);
  const [creatingDraft, setCreatingDraft] = useState("");
  const [sessionToDelete, setSessionToDelete] = useState(null);
  const [deletingSession, setDeletingSession] = useState(false);
  const [deleteError, setDeleteError] = useState("");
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
  const taskInput = useRef(null);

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

  function togglePanel(panel) {
    const next = mobilePanel === panel ? "" : panel;
    setMobilePanel(next);
    if (next) requestAnimationFrame(() => {
      if (mounted.current) document.getElementById(`studio-${next}`)?.focus();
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
    if (activeRun?.id === runId) {
      setSelectedRun(null);
      return;
    }
    const selected = conversation?.runs?.find((item) => item.id === runId);
    if (selected) setSelectedRun(selected);
  }

  async function removeSession() {
    if (!sessionToDelete || deletingSession) return;
    setDeletingSession(true);
    setDeleteError("");
    try {
      await deleteConversation(sessionToDelete.id);
      drafts.current.delete(sessionToDelete.sessionNumber);
      if (!mounted.current) return;
      setSessionToDelete(null);
      if (sessionToDelete.sessionNumber === sessionNumber) {
        closeEventSource();
        onNavigateSession(null);
      } else {
        await refreshSessions();
      }
    } catch (err) {
      if (mounted.current) setDeleteError(err.message);
    } finally {
      if (mounted.current) setDeletingSession(false);
    }
  }

  const stages = run?.stages?.length ? run.stages : agentConfigs.length ? agentConfigs : defaultStages;
  const completed = stages.filter((stage) => stage.status === "completed").length;
  const selectableRuns = activeRun && !conversation?.runs?.some((item) => item.id === activeRun.id)
    ? [activeRun, ...(conversation?.runs || [])] : conversation?.runs || [];

  return <>
    <PageHeader title="AI Studio" description="От задачи до черновика для X."
      actions={sessionNumber ? <Button icon={Plus} onClick={() => onNavigateSession(null)}>Новая сессия</Button> : null} />
    {error ? <Notice tone="danger">{error}</Notice> : null}
    <div className="studio-switches">
      <Button icon={History} aria-expanded={mobilePanel === "history"} aria-controls="studio-history" onClick={() => togglePanel("history")}>История</Button>
      <Button icon={Bot} aria-expanded={mobilePanel === "pipeline"} aria-controls="studio-pipeline" onClick={() => togglePanel("pipeline")}>Этапы {run ? `· ${completed}/${stages.length}` : ""}</Button>
    </div>
    <div className="studio-workspace" data-open={mobilePanel}>
      <aside className="panel session-history" id="studio-history" aria-label="История сессий" tabIndex={-1}>
        <PanelHeader title="Сессии"><button className="button button-icon" type="button" aria-label="Новая сессия" onClick={() => { onNavigateSession(null); taskInput.current?.focus(); }}><Plus size={19} aria-hidden="true" /></button></PanelHeader>
        {historyError ? <Notice tone="warning">История недоступна. <Button variant="quiet" onClick={refreshSessions}>Повторить</Button></Notice> : null}
        {sessions.length ? <ul className="session-list">
          {sessions.map((session) => <li className={session.sessionNumber === sessionNumber ? "current" : ""} key={session.id}>
            <button type="button" className="session-select" aria-current={session.sessionNumber === sessionNumber ? "page" : undefined}
              onClick={() => { onNavigateSession(session.sessionNumber); setMobilePanel(""); }}>
              <MessageSquare size={16} aria-hidden="true" /><span><strong>{session.title}</strong><small>{dateTime(session.updatedAt)}{session.lastRunStatus ? " · " + statusLabel(session.lastRunStatus) : ""}</small>{session.lastMessagePreview ? <small>{session.lastMessagePreview}</small> : null}</span>
            </button>
            <button type="button" className="button button-icon session-delete" aria-label={`Удалить сессию №${session.sessionNumber}`}
              onClick={() => { setDeleteError(""); setSessionToDelete(session); }}><Trash2 size={16} aria-hidden="true" /></button>
          </li>)}
        </ul> : !historyError ? <p className="quiet-text">История появится после первой задачи.</p> : null}
      </aside>

      <div className="studio-main">
        <section className="panel studio-chat">
          <PanelHeader title={sessionNumber ? conversation?.title || `Сессия №${sessionNumber}` : "Новая задача"}
            description={sessionNumber && conversation ? `Сессия №${sessionNumber}` : undefined}>
            <span className="icon-tile tile-accent"><Sparkles size={19} aria-hidden="true" /></span>
          </PanelHeader>
          {loading ? <Loading>Загружаю сессию…</Loading> : null}
          {sessionError ? <Notice tone="danger">{sessionError.status === 404 ? "Сессия не найдена." : <>Сессия временно недоступна. <Button variant="quiet" onClick={loadSession}>Повторить</Button></>}</Notice> : null}
          {!loading && !sessionError ? <form className="chat-compose" onSubmit={submit}>
            <div className="field"><label htmlFor="studio-task">Задача для Studio</label>
              <textarea ref={taskInput} id="studio-task" rows={4} maxLength={4000} value={text} disabled={sending}
                onChange={(event) => changeDraft({ text: event.target.value })} placeholder="Опишите тему, аудиторию и цель поста" /></div>
            <div className="field studio-product-select"><label htmlFor="studio-product">Продукт</label>
              <select id="studio-product" value={selectedProductId} disabled={sending || retrying} onChange={(event) => setProductSelection(event.target.value)}>
                <option value="">Без продукта</option>
                {lastProduct && !products?.some((item) => item.id === lastProduct.id) ? <option value={lastProduct.id}>{lastProduct.name}</option> : null}
                {products?.map(({ id, name }) => <option key={id} value={id}>{name}</option>)}
              </select>
            </div>
            <details className="chat-custom-prompt">
              <summary>Дополнительные инструкции</summary>
              <textarea aria-label="Дополнительные инструкции для этого запуска" rows={3} value={customPrompt}
                onChange={(event) => changeDraft({ customPrompt: event.target.value })} maxLength={6000} disabled={sending || retrying}
                placeholder="Уточните аудиторию, тон и следующий шаг для читателя" />
            </details>
            <div className="compose-footer"><small>{text.length} / 4 000</small>
              <Button type="submit" variant="primary" icon={Send} disabled={sending || retrying || !text.trim() || Boolean(sessionNumber && !conversation)}>{sending ? "Запускаю…" : "Запустить генерацию"}</Button>
            </div>
          </form> : null}
          {!sessionNumber && !text && !sending ? <div className="studio-examples">
            <span>Начать с идеи</span>{sampleTasks.map((task) => <Button key={task} variant="quiet" icon={ArrowRight} onClick={() => { changeDraft({ text: task }); taskInput.current?.focus(); }}>{task}</Button>)}
          </div> : null}
          <ProductCatalog products={products} selectedId={selectedProductId} loadError={productLoadError} onRetry={refreshProducts} onSave={onProductSaved} />
          {conversation?.messages?.length ? <div className="chat-history" aria-label="Переписка">
            {conversation.messages.map((message) => {
              const messageRun = message.role === "user" ? conversation.runs?.find((item) => item.messageId === message.id) : null;
              return <article className={`chat-message ${message.role}`} key={message.id}><strong>{message.role === "user" ? "Вы" : "AI Studio"}</strong>
                <p>{message.content}</p>
                {messageRun?.product ? <ProductBriefDetails product={messageRun.product} /> : null}
                {messageRun?.customPrompt ? <details className="chat-custom-prompt"><summary>Кастомный промпт</summary><p>{messageRun.customPrompt}</p></details> : null}
                {messageRun ? <Button variant="quiet" icon={ArrowDown} onClick={() => selectRun(messageRun.id)}>Открыть результат</Button> : null}
              </article>;
            })}
          </div> : null}
        </section>

        {run ? <section className="panel candidates-panel">
          <PanelHeader title="Варианты поста"><Badge status={run.status} /></PanelHeader>
          {run.finalRecommendation ? <p className="chief-summary">{run.finalRecommendation}</p> : null}
          {run.candidates?.length ? <div className="candidate-grid">
            {run.candidates.map((candidate, index) => {
              const key = `${run.id}:${candidate.id}`;
              return <article className="candidate" key={candidate.id}>
                <div><strong>Вариант {index + 1}</strong>{Number.isFinite(candidate.score) ? <small>{candidate.score} / 100</small> : null}</div>
                <p>{candidate.text}</p>{candidate.rationale ? <small>{candidate.rationale}</small> : null}
                {candidate.warnings?.length ? <Notice tone="warning">{candidate.warnings.join(" ")}</Notice> : null}
                {savedDrafts[key] ? <Button icon={ArrowRight} onClick={() => onDraftCreated(savedDrafts[key])}>В очередь</Button> :
                  <Button variant="primary" icon={FileText} disabled={Boolean(creatingDraft) || run.status !== "completed"} onClick={() => createDraft(candidate.id)}>
                    {creatingDraft === candidate.id ? "Сохраняю…" : "Сохранить черновик"}
                  </Button>}
              </article>;
            })}
          </div> : <EmptyState icon={FileText} title="Вариантов пока нет">Результаты появятся по мере генерации.</EmptyState>}
        </section> : null}

        {trendReport?.status === "completed" ? <section className="panel studio-radar">
          <span className="icon-tile tile-accent"><Radar size={20} aria-hidden="true" /></span>
          <div><small>Из Радара</small><strong>{trendReport.topic}</strong>{trendReport.opportunity?.revenueModel ? <small>{trendReport.opportunity.revenueModel} · {trendReport.sources?.length || 0} источников</small> : null}</div>
          <Button variant="quiet" icon={ArrowRight} onClick={onNavigateTrendRadar}>Открыть</Button>
        </section> : null}
      </div>

      <aside className="panel pipeline-panel" id="studio-pipeline" aria-label="Этапы генерации" tabIndex={-1}>
        <PanelHeader title="Этапы"><Bot size={19} aria-hidden="true" /></PanelHeader>
        {selectableRuns.length ? <div className="field run-picker"><label htmlFor="studio-run">Генерация</label>
          <select id="studio-run" value={run?.id || ""} onChange={(event) => selectRun(event.target.value)}>
            {!run ? <option value="">Ожидание генерации</option> : null}
            {selectableRuns.map((item) => <option key={item.id} value={item.id}>{dateTime(item.createdAt)} · {statusLabel(item.status)}</option>)}
          </select></div> : null}
        <div className="pipeline-overview"><strong>{runningStage?.russianName || (run ? statusLabel(run.status) : "Ожидание задачи")}</strong><span>{completed} / {stages.length}</span></div>
        <progress aria-label="Прогресс генерации" value={run?.progress ?? 0} max={100} />
        {run?.usage?.model ? <div className="pipeline-cost"><span>Расход генерации</span><strong>{run.usage.pricingAvailable ? formatUsd(run.usage.totalCostUsd) : "Цена не задана"}</strong>
          <small>{formatTokens((run.usage.inputTokens || 0) + (run.usage.outputTokens || 0))} токенов{run.usage.webSearchCalls ? ` · поисковых запросов: ${run.usage.webSearchCalls}` : ""}</small></div> : null}
        {configsError ? <Notice tone="warning">Настройки агентов недоступны. <Button variant="quiet" onClick={refreshAgentConfigs}>Повторить</Button></Notice> : null}
        {agentConfigNotice ? <Notice tone="positive">{agentConfigNotice}</Notice> : null}
        <div className="agent-cards">
          {stages.map((stage) => {
            const editable = agentConfigs.find((item) => item.id === stage.id);
            return <details className="agent-card" data-status={stage.status || "pending"} key={stage.id}
              open={openAgentId === stage.id} onToggle={(event) => {
                if (event.target !== event.currentTarget) return;
                const { open } = event.currentTarget;
                setOpenAgentId((current) => open ? stage.id : current === stage.id ? "" : current);
              }}>
              <summary><span className="stage-marker" aria-hidden="true" /><span><strong>{stage.russianName || stage.name}</strong><small>{statusLabel(stage.status || "pending")}</small></span><ChevronDown size={15} aria-hidden="true" /></summary>
              <div className="agent-card-body">
                <p>{stage.description || stage.role}</p>
                {stage.summary ? <p>{stage.summary}</p> : null}
                {stage.error ? <Notice tone="danger">{stage.error}</Notice> : null}
                {stage.warnings?.length ? <Notice tone="warning">{stage.warnings.join(" ")}</Notice> : null}
                {stage.artifacts?.length ? <div className="agent-sources">{stage.artifacts.map((artifact, index) => <PipelineSource key={index} artifact={artifact} />)}</div> : null}
                {stage.usage?.model ? <details className="agent-technical"><summary>Расход этапа</summary>
                  <dl className="detail-grid">
                    <div><dt>Модель</dt><dd>{stage.usage.model}</dd></div>
                    <div><dt>Вход</dt><dd>{formatTokens(stage.usage.inputTokens)}</dd></div>
                    <div><dt>Выход</dt><dd>{formatTokens(stage.usage.outputTokens)}</dd></div>
                    {stage.usage.cachedInputTokens ? <div><dt>Из кэша</dt><dd>{formatTokens(stage.usage.cachedInputTokens)}</dd></div> : null}
                    {stage.usage.reasoningTokens ? <div><dt>Рассуждения</dt><dd>{formatTokens(stage.usage.reasoningTokens)}</dd></div> : null}
                    {stage.usage.webSearchCalls ? <div><dt>Поисковых запросов</dt><dd>{stage.usage.webSearchCalls}</dd></div> : null}
                    <div><dt>Стоимость</dt><dd>{stage.usage.pricingAvailable ? formatUsd(stage.usage.totalCostUsd) : "Цена не задана"}</dd></div>
                  </dl>
                </details> : null}
                <details className="agent-technical"><summary>Инструкция</summary><pre>{stage.instructions || "Для этого запуска инструкция не сохранена."}</pre></details>
                {Object.keys(stage.output || {}).length ? <details className="agent-technical"><summary>Структурированный результат</summary><pre>{JSON.stringify(stage.output, null, 2)}</pre></details> : null}
                {editable ? <Button variant="quiet" icon={Pencil} onClick={() => beginAgentEdit(editable)}>Настроить агента</Button> : null}
              </div>
            </details>;
          })}
        </div>
        {["failed", "interrupted"].includes(run?.status) ? <Button icon={RefreshCw} disabled={sending || retrying} onClick={retry}>{retrying ? "Возобновляю…" : "Возобновить с незавершённого этапа"}</Button> : null}
      </aside>
    </div>
    {sessionToDelete ? <Dialog title="Удалить сессию" busy={deletingSession} onClose={() => setSessionToDelete(null)}
      footer={<Button variant="danger" disabled={deletingSession} onClick={removeSession}>Удалить</Button>}>
      <p>Сессия №{sessionToDelete.sessionNumber} и её история будут удалены.</p>
      {deleteError ? <Notice tone="danger">{deleteError}</Notice> : null}
    </Dialog> : null}
    {editingAgentId && agentDraft ? <Dialog title="Настройки агента" busy={Boolean(savingAgent)} onClose={cancelAgentEdit}
      footer={<Button variant="primary" type="submit" form="agent-settings" disabled={Boolean(savingAgent)}>{savingAgent ? "Сохраняю…" : "Сохранить"}</Button>}>
      <form className="agent-editor" id="agent-settings" onSubmit={saveAgentConfig}>
        <p className="quiet-text">Изменения применятся к следующей генерации.</p>
        {[
          ["name", "Имя агента", 80], ["russianName", "Название роли", 120], ["role", "Краткое назначение", 240],
          ["description", "Цель", 600], ["instructions", "Рабочая инструкция", 6000]
        ].map(([key, label, maxLength]) => <div className="field" key={key}><label htmlFor={`agent-${key}`}>{label}</label>
          {maxLength > 240 ? <textarea id={`agent-${key}`} rows={key === "instructions" ? 5 : 3} value={agentDraft[key] || ""} maxLength={maxLength} required onChange={(event) => updateAgentDraft(key, event.target.value)} /> :
            <input id={`agent-${key}`} value={agentDraft[key] || ""} maxLength={maxLength} required onChange={(event) => updateAgentDraft(key, event.target.value)} />}
        </div>)}
        {agentConfigError ? <Notice tone="danger">{agentConfigError}</Notice> : null}
      </form>
    </Dialog> : null}
  </>;
}
