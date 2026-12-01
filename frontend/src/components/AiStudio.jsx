import React, { useCallback, useEffect, useRef, useState } from "react";
import { ArrowDown, ArrowRight, Bot, ChevronDown, ExternalLink, FileText, History, MessageSquare, Pencil, Plus, Radar, RefreshCw, Send, Sparkles, Trash2 } from "lucide-react";
import {
  API_BASE_URL, createConversation, createPipelineDraft, deleteConversation, getConversationBySessionNumber,
  getConversations, getLatestTrendReport, getPipelineAgents, getPipelineRun, retryPipelineRun,
  sendChatMessage, updatePipelineAgent
} from "../api/client";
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
  if (!destination) return <span>{artifact.title}</span>;
  return <a className="source-chip" href={destination.href} target="_blank" rel="noreferrer">
    {artifact.title || destination.host}<ExternalLink size={14} aria-hidden="true" />
  </a>;
}

const terminal = new Set(["completed", "failed", "interrupted"]);
const sampleTasks = ["Разбери типичную ошибку в B2B-воронке", "Подготовь мини-гайд по AI-автоматизации", "Предложи идею на основе Радара"];

export default function AiStudio({ sessionNumber, drafts, onNavigateSession, onNavigateTrendRadar, onDraftCreated }) {
  const draftKey = sessionNumber ?? "new";
  const [sessions, setSessions] = useState([]);
  const [conversation, setConversation] = useState(null);
  const [liveRun, setLiveRun] = useState(null);
  const [selectedRunId, setSelectedRunId] = useState(null);
  const run = selectedRunId && selectedRunId !== liveRun?.id
    ? conversation?.runs?.find((item) => item.id === selectedRunId) || liveRun : liveRun;
  const [text, setText] = useState(() => drafts.current.get(draftKey) || "");
  const [loading, setLoading] = useState(Boolean(sessionNumber));
  const [sending, setSending] = useState(false);
  const [creatingDraft, setCreatingDraft] = useState("");
  const [savedDrafts, setSavedDrafts] = useState({});
  const [deletingSession, setDeletingSession] = useState(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState("");
  const [error, setError] = useState("");
  const [sessionError, setSessionError] = useState(null);
  const [historyError, setHistoryError] = useState(false);
  const [configsError, setConfigsError] = useState(false);
  const [trendReport, setTrendReport] = useState(null);
  const [agentConfigs, setAgentConfigs] = useState([]);
  const [editingAgentId, setEditingAgentId] = useState("");
  const [agentDraft, setAgentDraft] = useState(null);
  const [savingAgent, setSavingAgent] = useState("");
  const [agentConfigError, setAgentConfigError] = useState("");
  const [agentConfigNotice, setAgentConfigNotice] = useState("");
  const [mobilePanel, setMobilePanel] = useState("");
  const sourceRef = useRef(null);
  const sourceGenerationRef = useRef(0);
  const mounted = useRef(false);
  const createdConversation = useRef(null);
  const submitLock = useRef(false);
  const draftLock = useRef(false);
  const taskInput = useRef(null);

  function changeText(value) {
    drafts.current.set(draftKey, value);
    setText(value);
  }

  const closeEventSource = useCallback((source = sourceRef.current, invalidate = true) => {
    source?.close();
    if (sourceRef.current === source) sourceRef.current = null;
    if (invalidate) sourceGenerationRef.current += 1;
  }, []);

  const refreshSessions = useCallback(async () => {
    try {
      const data = await getConversations();
      if (mounted.current) { setSessions(Array.isArray(data?.items) ? data.items : []); setHistoryError(false); }
    } catch { if (mounted.current) setHistoryError(true); }
  }, []);

  const refreshAgentConfigs = useCallback(async () => {
    try {
      const items = await getPipelineAgents();
      if (mounted.current) { setAgentConfigs(Array.isArray(items) ? items : []); setConfigsError(false); }
    } catch { if (mounted.current) setConfigsError(true); }
  }, []);

  const connect = useCallback((runId) => {
    closeEventSource();
    const generation = sourceGenerationRef.current;
    const source = new EventSource(`${API_BASE_URL}/api/v1/pipeline-runs/${runId}/events`, { withCredentials: true });
    sourceRef.current = source;
    let finished = false;
    const current = () => mounted.current && sourceGenerationRef.current === generation;
    function applyRun(next) {
      if (!current() || finished || next?.id !== runId) return;
      setLiveRun(next);
      if (!terminal.has(next.status)) return;
      finished = true;
      source.close();
      getConversationBySessionNumber(sessionNumber).then((data) => {
        if (current() && data?.sessionNumber === sessionNumber) setConversation(data);
      }).catch(() => {});
      void refreshSessions();
    }
    const update = (event) => {
      try {
        const payload = JSON.parse(event.data);
        applyRun(payload.run || payload);
      } catch { /* The next valid snapshot will resume updates. */ }
    };
    ["snapshot", "run_started", "stage_started", "stage_completed", "stage_failed", "candidate_ready", "run_completed", "run_queued"]
      .forEach((name) => source.addEventListener(name, update));
    source.onerror = () => {
      if (current() && !finished) getPipelineRun(runId).then((next) => {
        if (terminal.has(next?.status)) applyRun(next);
      }).catch(() => {});
    };
  }, [closeEventSource, refreshSessions, sessionNumber]);

  const loadSession = useCallback(async () => {
    if (!sessionNumber) return;
    setLoading(true);
    setSessionError(null);
    try {
      const data = await getConversationBySessionNumber(sessionNumber);
      if (!mounted.current) return;
      if (data?.sessionNumber !== sessionNumber) throw new Error("Сервер вернул другую сессию.");
      setConversation(data);
      const latest = data.runs?.[0] || null;
      setLiveRun(latest);
      if (latest && !terminal.has(latest.status)) connect(latest.id);
    } catch (err) {
      if (mounted.current) setSessionError(err);
    } finally {
      if (mounted.current) setLoading(false);
    }
  }, [connect, sessionNumber]);

  useEffect(() => {
    mounted.current = true;
    void loadSession();
    void refreshSessions();
    void refreshAgentConfigs();
    getLatestTrendReport().then((value) => {
      if (mounted.current) setTrendReport(value);
    }).catch(() => {});
    return () => { mounted.current = false; closeEventSource(); };
  }, [closeEventSource, loadSession, refreshSessions, refreshAgentConfigs]);

  async function submit(event) {
    event.preventDefault();
    if (!text.trim() || submitLock.current || (sessionNumber && !conversation)) return;
    submitLock.current = true;
    setSending(true);
    setError("");
    try {
      const activeConversation = conversation || createdConversation.current || await createConversation();
      if (!mounted.current) return;
      if (!sessionNumber) createdConversation.current = activeConversation;
      const response = await sendChatMessage(activeConversation.id, text.trim());
      drafts.current.delete(draftKey);
      if (!mounted.current) return;
      setText("");
      if (!sessionNumber) {
        onNavigateSession(activeConversation.sessionNumber);
        return;
      }
      setSelectedRunId(null);
      connect(response.pipelineRunId);
      getConversationBySessionNumber(sessionNumber).then((data) => {
        if (mounted.current && data?.sessionNumber === sessionNumber) setConversation(data);
      }).catch(() => {});
      void refreshSessions();
    } catch (err) {
      if (mounted.current) setError(err.message);
    } finally {
      submitLock.current = false;
      if (mounted.current) setSending(false);
    }
  }

  async function retry() {
    if (!run || submitLock.current) return;
    submitLock.current = true;
    setSending(true);
    setError("");
    try {
      const next = await retryPipelineRun(run.id);
      if (!mounted.current) return;
      setSelectedRunId(null);
      setLiveRun(next);
      connect(next.id);
    } catch (err) {
      if (mounted.current) setError(err.message);
    } finally {
      submitLock.current = false;
      if (mounted.current) setSending(false);
    }
  }

  async function createDraft(candidateId) {
    if (!run || draftLock.current) return;
    const key = `${run.id}:${candidateId}`;
    draftLock.current = true;
    setCreatingDraft(key);
    setError("");
    try {
      const created = await createPipelineDraft(run.id, candidateId);
      if (mounted.current) setSavedDrafts((drafts) => ({ ...drafts, [key]: created.id }));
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

  async function removeSession() {
    if (!deletingSession || deleting) return;
    setDeleting(true);
    setDeleteError("");
    try {
      await deleteConversation(deletingSession.id);
      drafts.current.delete(deletingSession.sessionNumber);
      setDeletingSession(null);
      if (deletingSession.sessionNumber === sessionNumber) onNavigateSession(null);
      else await refreshSessions();
    } catch (err) {
      setDeleteError(err.message);
    } finally {
      setDeleting(false);
    }
  }

  const stages = run?.stages?.length ? run.stages : agentConfigs.length ? agentConfigs : defaultStages;
  const completed = stages.filter((stage) => stage.status === "completed").length;
  const activeStage = stages.find((stage) => stage.status === "running");
  const togglePanel = (name) => setMobilePanel((current) => current === name ? "" : name);

  return <>
    <PageHeader title="AI Studio" description="От задачи до черновика для X."
      actions={sessionNumber ? <Button icon={Plus} onClick={() => onNavigateSession(null)}>Новая сессия</Button> : null} />
    {error ? <Notice tone="danger">{error}</Notice> : null}
    <div className="studio-switches">
      <Button icon={History} aria-expanded={mobilePanel === "history"} aria-controls="studio-history" onClick={() => togglePanel("history")}>История</Button>
      <Button icon={Bot} aria-expanded={mobilePanel === "pipeline"} aria-controls="studio-pipeline" onClick={() => togglePanel("pipeline")}>Этапы {run ? `· ${completed}/${stages.length}` : ""}</Button>
    </div>
    <div className="studio-workspace" data-open={mobilePanel}>
      <aside className="panel session-history" id="studio-history" aria-label="История сессий">
        <PanelHeader title="Сессии"><button className="button button-icon" type="button" aria-label="Новая сессия" onClick={() => { onNavigateSession(null); taskInput.current?.focus(); }}><Plus size={19} aria-hidden="true" /></button></PanelHeader>
        {historyError ? <Notice tone="warning">История недоступна. <Button variant="quiet" onClick={refreshSessions}>Повторить</Button></Notice> : null}
        {sessions.length ? <ul className="session-list">
          {sessions.map((session) => <li className={session.sessionNumber === sessionNumber ? "current" : ""} key={session.id}>
            <button type="button" className="session-select" aria-current={session.sessionNumber === sessionNumber ? "page" : undefined}
              onClick={() => { onNavigateSession(session.sessionNumber); setMobilePanel(""); }}>
              <MessageSquare size={16} aria-hidden="true" /><span><strong>{session.title}</strong><small>{dateTime(session.updatedAt)}</small></span>
            </button>
            <button type="button" className="button button-icon session-delete" aria-label={`Удалить сессию №${session.sessionNumber}`}
              onClick={() => { setDeleteError(""); setDeletingSession(session); }}><Trash2 size={16} aria-hidden="true" /></button>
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
                onChange={(event) => changeText(event.target.value)} placeholder="Опишите тему, аудиторию и цель поста" /></div>
            <div className="compose-footer"><small>{text.length} / 4 000</small>
              <Button type="submit" variant="primary" icon={Send} disabled={sending || !text.trim()}>{sending ? "Запускаю…" : "Запустить генерацию"}</Button>
            </div>
          </form> : null}
          {!sessionNumber && !text && !sending ? <div className="studio-examples">
            <span>Начать с идеи</span>{sampleTasks.map((task) => <Button key={task} variant="quiet" icon={ArrowRight} onClick={() => { changeText(task); taskInput.current?.focus(); }}>{task}</Button>)}
          </div> : null}
          {conversation?.messages?.length ? <div className="chat-history" aria-label="Переписка">
            {conversation.messages.map((message) => {
              const messageRun = message.role === "user" ? conversation.runs?.find((item) => item.messageId === message.id) : null;
              return <article className={`chat-message ${message.role}`} key={message.id}><strong>{message.role === "user" ? "Вы" : "AI Studio"}</strong>
                <p>{message.content}</p>
                {messageRun ? <Button variant="quiet" icon={ArrowDown} onClick={() => setSelectedRunId(messageRun.id)}>Открыть результат</Button> : null}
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
                    {creatingDraft === key ? "Сохраняю…" : "Сохранить черновик"}
                  </Button>}
              </article>;
            })}
          </div> : <EmptyState icon={FileText} title="Вариантов пока нет">Результаты появятся по мере генерации.</EmptyState>}
        </section> : null}

        {trendReport?.status === "completed" ? <section className="panel studio-radar">
          <span className="icon-tile tile-accent"><Radar size={20} aria-hidden="true" /></span>
          <div><small>Из Радара</small><strong>{trendReport.topic}</strong></div>
          <Button variant="quiet" icon={ArrowRight} onClick={onNavigateTrendRadar}>Открыть</Button>
        </section> : null}
      </div>

      <aside className="panel pipeline-panel" id="studio-pipeline" aria-label="Этапы генерации">
        <PanelHeader title="Этапы"><Bot size={19} aria-hidden="true" /></PanelHeader>
        {conversation?.runs?.length ? <div className="field run-picker"><label htmlFor="studio-run">Генерация</label>
          <select id="studio-run" value={run?.id || ""} onChange={(event) => setSelectedRunId(event.target.value)}>
            {liveRun && !conversation.runs.some((item) => item.id === liveRun.id) ? <option value={liveRun.id}>Текущая генерация</option> : null}
            {conversation.runs.map((item) => <option key={item.id} value={item.id}>{dateTime(item.createdAt)} · {statusLabel(item.status)}</option>)}
          </select></div> : null}
        <div className="pipeline-overview"><strong>{activeStage?.russianName || (run ? statusLabel(run.status) : "Ожидание задачи")}</strong><span>{completed} / {stages.length}</span></div>
        <progress aria-label="Прогресс генерации" value={completed} max={stages.length} />
        {run?.usage?.model ? <div className="pipeline-cost"><span>Расход генерации</span><strong>{run.usage.pricingAvailable ? formatUsd(run.usage.totalCostUsd) : "Цена не задана"}</strong>
          <small>{formatTokens((run.usage.inputTokens || 0) + (run.usage.outputTokens || 0))} токенов</small></div> : null}
        {configsError ? <Notice tone="warning">Настройки агентов недоступны. <Button variant="quiet" onClick={refreshAgentConfigs}>Повторить</Button></Notice> : null}
        {agentConfigNotice ? <Notice tone="positive">{agentConfigNotice}</Notice> : null}
        <div className="agent-cards">
          {stages.map((stage) => {
            const editable = agentConfigs.find((item) => item.id === stage.id);
            return <details className="agent-card" data-status={stage.status || "pending"} key={stage.id}>
              <summary><span className="stage-marker" aria-hidden="true" /><span><strong>{stage.russianName || stage.name}</strong><small>{statusLabel(stage.status || "pending")}</small></span><ChevronDown size={15} aria-hidden="true" /></summary>
              <div className="agent-card-body">
                <p>{stage.description || stage.role}</p>
                {stage.summary ? <p>{stage.summary}</p> : null}
                {stage.error ? <Notice tone="danger">{stage.error}</Notice> : null}
                {stage.warnings?.length ? <Notice tone="warning">{stage.warnings.join(" ")}</Notice> : null}
                {stage.artifacts?.length ? <div className="agent-sources">{stage.artifacts.map((artifact, index) => <PipelineSource key={index} artifact={artifact} />)}</div> : null}
                {stage.usage?.model ? <small>{stage.usage.model} · {formatTokens((stage.usage.inputTokens || 0) + (stage.usage.outputTokens || 0))} токенов
                  {stage.usage.pricingAvailable ? ` · ${formatUsd(stage.usage.totalCostUsd)}` : ""}</small> : null}
                {stage.instructions ? <details className="agent-technical"><summary>Инструкция</summary><pre>{stage.instructions}</pre></details> : null}
                {Object.keys(stage.output || {}).length ? <details className="agent-technical"><summary>Структурированный результат</summary><pre>{JSON.stringify(stage.output, null, 2)}</pre></details> : null}
                {editable ? <Button variant="quiet" icon={Pencil} onClick={() => beginAgentEdit(editable)}>Настроить агента</Button> : null}
              </div>
            </details>;
          })}
        </div>
        {run?.status === "failed" ? <Button icon={RefreshCw} disabled={sending} onClick={retry}>Повторить этап</Button> : null}
      </aside>
    </div>
    {deletingSession ? <Dialog title="Удалить сессию" busy={deleting} onClose={() => setDeletingSession(null)}
      footer={<Button variant="danger" disabled={deleting} onClick={removeSession}>Удалить</Button>}>
      <p>Сессия №{deletingSession.sessionNumber} и её история будут удалены.</p>
      {deleteError ? <Notice tone="danger">{deleteError}</Notice> : null}
    </Dialog> : null}
    {editingAgentId && agentDraft ? <Dialog title="Настройки агента" busy={Boolean(savingAgent)} onClose={cancelAgentEdit}
      footer={<Button variant="primary" type="submit" form="agent-settings" disabled={Boolean(savingAgent)}>{savingAgent ? "Сохраняю…" : "Сохранить"}</Button>}>
      <form className="agent-editor" id="agent-settings" onSubmit={saveAgentConfig}>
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
