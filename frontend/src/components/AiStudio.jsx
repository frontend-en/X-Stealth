import React, { useCallback, useEffect, useRef, useState } from "react";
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
  retryPipelineRun,
  sendChatMessage,
  updatePipelineAgent
} from "../api/client";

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
  return new Intl.DateTimeFormat("ru-RU", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }).format(new Date(value));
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

export default function AiStudio({ sessionNumber, onNavigateSession, onNavigateTrendRadar, onDraftCreated }) {
  const [sessions, setSessions] = useState([]);
  const [conversation, setConversation] = useState(null);
  const [run, setRun] = useState(null);
  const [text, setText] = useState("");
  const [loading, setLoading] = useState(true);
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

  const closeEventSource = useCallback((source = sourceRef.current, invalidate = true) => {
    source?.close();
    if (sourceRef.current === source) sourceRef.current = null;
    if (invalidate) sourceGenerationRef.current += 1;
  }, []);

  const refreshSessions = useCallback(async () => {
    const data = await getConversations();
    setSessions(data.items || []);
  }, []);

  const refreshAgentConfigs = useCallback(async () => {
    const items = await getPipelineAgents();
    setAgentConfigs(items || []);
  }, []);

  const connect = useCallback((runId, conversationNumber = sessionNumber) => {
    closeEventSource();
    const generation = sourceGenerationRef.current;
    const source = new EventSource(`${API_BASE_URL}/api/v1/pipeline-runs/${runId}/events`, { withCredentials: true });
    sourceRef.current = source;
    const isCurrentGeneration = () => sourceGenerationRef.current === generation;
    const refreshTerminalState = async () => {
      try {
        const [sessionsData, latestConversation] = await Promise.all([
          getConversations(),
          conversationNumber ? getConversationBySessionNumber(conversationNumber) : Promise.resolve(null)
        ]);
        if (!isCurrentGeneration()) return;
        setSessions(sessionsData.items || []);
        if (latestConversation) setConversation(latestConversation);
      } catch {
        // A replacement stream or unmount must never surface stale state.
      }
    };
    const update = (event) => {
      if (!isCurrentGeneration()) return;
      const payload = JSON.parse(event.data);
      const next = payload.run || payload;
      setRun(next);
      if (["completed", "failed", "interrupted"].includes(next.status)) {
        closeEventSource(source, false);
        void refreshTerminalState();
      }
    };
    ["snapshot", "run_started", "stage_started", "stage_completed", "stage_failed", "candidate_ready", "run_completed", "run_queued"].forEach((name) => source.addEventListener(name, update));
    source.onerror = async () => {
      if (!isCurrentGeneration()) return;
      try {
        const next = await getPipelineRun(runId);
        if (!isCurrentGeneration()) return;
        setRun(next);
        if (["completed", "failed", "interrupted"].includes(next.status)) {
          closeEventSource(source, false);
          await refreshTerminalState();
        }
      } catch {
        // EventSource reconnects while the backend is available.
      }
    };
  }, [closeEventSource, refreshSessions, sessionNumber]);

  const loadSession = useCallback(async (number) => {
    const data = await getConversationBySessionNumber(number);
    setConversation(data);
    const latestRun = data.runs?.[0] || null;
    setRun(latestRun);
    if (latestRun && !["completed", "failed", "interrupted"].includes(latestRun.status)) connect(latestRun.id, data.sessionNumber);
    return data;
  }, [connect]);

  useEffect(() => {
    let cancelled = false;
    closeEventSource();
    setLoading(true);
    setError("");
    setConversation(null);
    setRun(null);

    async function initialise() {
      try {
        await Promise.all([refreshSessions(), refreshAgentConfigs()]);
        if (sessionNumber) await loadSession(sessionNumber);
      } catch (err) {
        if (!cancelled) setError(err.message);
      } finally {
        if (!cancelled) setLoading(false);
      }
    }

    initialise();
    return () => {
      cancelled = true;
      closeEventSource();
    };
  }, [closeEventSource, sessionNumber, loadSession, refreshAgentConfigs, refreshSessions]);

  useEffect(() => {
    getLatestTrendReport().then(setTrendReport).catch(() => setTrendReport(null));
  }, []);

  async function submit(event) {
    event.preventDefault();
    if (!text.trim() || sending) return;
    setSending(true);
    setError("");
    try {
      let activeConversation = conversation;
      if (!activeConversation) {
        const created = await createConversation();
        activeConversation = { id: created.id, sessionNumber: created.sessionNumber, messages: [], runs: [] };
        setConversation(activeConversation);
        onNavigateSession?.(created.sessionNumber);
      }
      const response = await sendChatMessage(activeConversation.id, text.trim());
      setText("");
      const next = await getPipelineRun(response.pipelineRunId);
      setRun(next);
      await loadSession(activeConversation.sessionNumber);
      await refreshSessions();
      connect(response.pipelineRunId, activeConversation.sessionNumber);
    } catch (err) {
      setError(err.message);
    } finally {
      setSending(false);
    }
  }

  async function retry() {
    if (!run) return;
    setError("");
    try {
      const next = await retryPipelineRun(run.id);
      setRun(next);
      connect(next.id, conversation?.sessionNumber);
    } catch (err) {
      setError(err.message);
    }
  }

  async function createDraft(candidateId) {
    if (!run) return;
    setCreatingDraft(candidateId);
    setError("");
    try {
      const created = await createPipelineDraft(run.id, candidateId);
      onDraftCreated?.(created.id);
    } catch (err) {
      setError(err.message);
    } finally {
      setCreatingDraft("");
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
    setRun(selected);
    if (!["completed", "failed", "interrupted"].includes(selected.status)) connect(selected.id);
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
      if (session.sessionNumber === sessionNumber) {
        setConversation(null);
        setRun(null);
        onNavigateSession?.(null);
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setDeletingSession("");
    }
  }

  return (
    <section className="ai-studio" aria-label="AI Studio">
      <header className="studio-header">
        <div>
          <p className="eyebrow">AI Studio</p>
          <h1>{conversation ? `Сессия №${conversation.sessionNumber}` : "Новая сессия"}</h1>
          <p>Исследование, редактура и проверка создают черновик. Публикация всегда остаётся отдельным ручным шагом.</p>
        </div>
        <Sparkles size={28} aria-hidden="true" />
      </header>

      {error ? <div className="state-banner error"><XCircle size={18} />{error}</div> : null}

      <div className="studio-workspace">
        <aside className="panel session-history" aria-label="История сессий">
          <div className="panel-header">
            <div><p className="eyebrow">История</p><h2>Сессии</h2></div>
            <button type="button" className="icon-button" aria-label="Новая сессия" title="Новая сессия" onClick={() => onNavigateSession?.(null)}><Plus size={18} /></button>
          </div>
          <button type="button" className="ghost-button session-new-button" onClick={() => onNavigateSession?.(null)}><Plus size={16} />Новая сессия</button>
          <div className="session-list">
            {sessions.map((session) => (
              <div className={`session-card ${session.sessionNumber === sessionNumber ? "active" : ""}`} key={session.sessionNumber}>
                <button type="button" className="session-card-open" onClick={() => onNavigateSession?.(session.sessionNumber)}>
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
            {!sessions.length && !loading ? <div className="empty-state">История появится после первой генерации.</div> : null}
          </div>
        </aside>

        <div className="studio-main">
          {sessionNumber && !conversation && !loading ? <div className="state-banner">Сессия №{sessionNumber} не найдена. Выберите существующую или начните новую.</div> : null}
          {trendReport?.status === "completed" ? <section className="studio-trend-context">
            <div><p className="eyebrow">Контекст Радара AI-возможностей</p><strong>{trendReport.topic}</strong><span>{trendReport.opportunity?.revenueModel || "Модель дохода уточняется"} · {trendReport.sources?.length || 0} источников</span></div>
            <button type="button" className="ghost-button" onClick={() => onNavigateTrendRadar?.()}>Открыть радар</button>
          </section> : null}
          <div className="studio-grid">
            <article className="panel studio-chat">
              <div className="panel-header"><div><p className="eyebrow">Диалог</p><h2>{conversation?.title || "Задача для главного агента"}</h2></div><MessageSquare size={20} /></div>
              <div className="chat-history">
                {conversation?.messages?.map((message) => {
                  const messageRun = message.role === "user" ? conversation.runs?.find((item) => item.messageId === message.id) : null;
                  return (
                    <div className={`chat-message ${message.role}`} key={message.id}>
                      <strong>{message.role === "user" ? "Вы" : "Chief Agent"}</strong>
                      <p>{message.content}</p>
                      {messageRun ? <button type="button" className="chat-run-link" onClick={() => selectRun(messageRun.id)}>Открыть генерацию</button> : null}
                    </div>
                  );
                })}
                {!conversation?.messages?.length && !loading ? <div className="empty-state">Опишите идею, аудиторию или ссылку на исследование. Первая отправка создаст новую сессию.</div> : null}
              </div>
              <form className="chat-compose" onSubmit={submit}>
                <textarea value={text} onChange={(event) => setText(event.target.value)} maxLength={4000} placeholder="Например: подготовь пост о типичной ошибке в B2B-воронке…" />
                <button className="primary-button" type="submit" disabled={sending || loading || !text.trim()}>
                  <Send size={16} /> {sending ? "Запускаю" : conversation ? "Запустить pipeline" : "Создать сессию и запустить"}
                </button>
              </form>
            </article>

            <aside className="panel pipeline-panel">
              <div className="panel-header"><div><p className="eyebrow">Pipeline</p><h2>Агенты и прогресс</h2></div><Bot size={20} /></div>
              {conversation?.runs?.length ? <label className="run-picker">Генерация<select value={run?.id || ""} onChange={(event) => selectRun(event.target.value)}>{conversation.runs.map((item) => <option key={item.id} value={item.id}>{formatSessionDate(item.createdAt)} · {statusLabel(item.status)}</option>)}</select></label> : null}
              <div className="pipeline-progress"><span style={{ width: `${run?.progress || 0}%` }} /></div>
              <p className="progress-label">{run ? `${run.progress}% · ${statusLabel(run.status)}` : "Ожидание задачи"}</p>
              {run?.usage?.model ? <section className={`pipeline-cost ${run.usage.pricingAvailable ? "" : "pipeline-cost-unpriced"}`}>
                <div><p className="eyebrow">Расход генерации</p><strong>{run.usage.pricingAvailable ? formatUsd(run.usage.totalCostUsd) : "Цена не задана"}</strong></div>
                <span>{formatTokens(run.usage.inputTokens + run.usage.outputTokens)} токенов · {run.usage.webSearchCalls ? `${run.usage.webSearchCalls} поиск` : "без поиска"}</span>
              </section> : null}
              <div className="agent-cards">
                {(run?.stages || (agentConfigs.length ? agentConfigs : defaultStages)).map((stage) => {
                  const profile = agentProfiles[stage.id] || { tint: "#64748b", shade: "#e7edf4" };
                  const editableConfig = agentConfigs.find((item) => item.id === stage.id) || stage;
                  const isEditing = editingAgentId === stage.id && agentDraft?.id === stage.id;
                  return (
                    <details className={`agent-card ${stage.status || "pending"}`} key={stage.id} open={openAgentId === stage.id} onToggle={(event) => setOpenAgentId(event.currentTarget.open ? stage.id : "")}>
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
                          <button className="ghost-button agent-edit-button" type="button" onClick={() => beginAgentEdit(editableConfig)}><Pencil size={15} />Редактировать</button>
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
              {run?.status === "failed" ? <button type="button" className="ghost-button" onClick={retry}><RefreshCw size={16} />Повторить упавший этап</button> : null}
            </aside>
          </div>

          <section className="panel candidates-panel">
            <div className="panel-header"><div><p className="eyebrow">Финальный результат</p><h2>Выберите вариант для черновика</h2></div></div>
            {run?.finalRecommendation ? <p className="chief-summary">{run.finalRecommendation}</p> : null}
            <div className="candidate-grid">
              {run?.candidates?.map((candidate, index) => (
                <article className="candidate" key={candidate.id}>
                  <span>Вариант {index + 1} · оценка {candidate.score}</span>
                  <p>{candidate.text}</p>
                  {candidate.rationale ? <small>{candidate.rationale}</small> : null}
                  {candidate.warnings?.length ? <small className="agent-error">{candidate.warnings.join(" ")}</small> : null}
                  <button className="primary-button" type="button" disabled={creatingDraft === candidate.id || run?.status !== "completed"} onClick={() => createDraft(candidate.id)}>
                    {creatingDraft === candidate.id ? "Создаю…" : "Создать черновик"}
                  </button>
                </article>
              ))}
              {!run?.candidates?.length ? <div className="empty-state">После работы Ghostwriter и Chief Agent здесь появятся варианты.</div> : null}
            </div>
          </section>
        </div>
      </div>
    </section>
  );
}
