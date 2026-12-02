import React, { useCallback, useEffect, useRef, useState } from "react";
import { ArrowDown, ArrowUpRight, BookOpen, ChevronDown, Globe2, Radar, RefreshCw, Search, Target } from "lucide-react";
import { getLatestTrendReport, getTrendReports, runTrendRadar } from "../api/client";
import { Badge, Button, EmptyState, Loading, Notice, PageHeader, PanelHeader, SignalArtwork } from "./ui";
import XRadarPanel from "./XRadarPanel";

const platforms = { reddit: "Reddit", x: "X", web: "Веб" };
const confidence = { high: ["Высокая", "positive"], medium: ["Средняя", "accent"], low: ["Низкая", "warning"] };

const dateFormat = new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
const moscowDate = new Intl.DateTimeFormat("sv-SE", { timeZone: "Europe/Moscow" });

function reportDate(value) {
  const date = /^\d{4}-\d{2}-\d{2}$/.test(value || "") ? new Date(value + "T12:00:00Z") : new Date(NaN);
  return Number.isFinite(date.getTime()) ? dateFormat.format(date) : "Дата неизвестна";
}

function sourceUrl(value) {
  try {
    const url = new URL(value);
    return ["https:", "http:"].includes(url.protocol) ? url.href : null;
  } catch { return null; }
}

function Sources({ sources }) {
  if (!sources.length) return <p className="quiet-text">Подтверждённых источников пока нет.</p>;
  return <ul className="source-list">{sources.map((source, index) => {
    const href = sourceUrl(source.url);
    return <li key={`${source.url}:${index}`}>
      <span className="source-platform">{platforms[source.platform] || "Источник"}</span>
      {href ? <a href={href} target="_blank" rel="noreferrer"><strong>{source.title || new URL(href).hostname}</strong><ArrowUpRight size={17} aria-hidden="true" /></a>
        : <strong>{source.title || "Источник"}</strong>}
      {source.summary ? <p>{source.summary}</p> : null}
    </li>;
  })}</ul>;
}

function Report({ report, archived, onLatest }) {
  const [level, tone] = confidence[report.confidence] || confidence.low;
  const sources = report.sources || [];
  const signals = [...(report.precursors || []), ...(report.whyItRose || [])];
  const opportunity = report.opportunity || {};
  return <div className="report-content">
    <div className="report-grid">
      <article className="panel report-summary">
        <div className="report-meta" aria-label="Актуальность отчёта"><span>{reportDate(report.reportDate)}</span>
          {report.windowHours ? <span>Окно {report.windowHours} ч</span> : null}
          {archived || report.reportDate !== moscowDate.format(new Date()) ? <Badge>Архив</Badge> : null}
        </div>
        <h2>{report.topic || "Тема пока не подтверждена"}</h2>
        {report.summary ? <p>{report.summary}</p> : null}
        {report.focusQuery ? <p className="quiet-text">Запрос — {report.focusQuery}</p> : null}
        <div className="report-stats"><div><span>Уверенность</span><Badge tone={tone}>{level}</Badge></div>
          <div><span>Источники</span><strong>{sources.length}</strong></div>
          <div><span>{report.xSignal?.countMode === "total" ? "Посты в X за период" : "Выборка X"}</span>
            <strong>{report.xSignal?.availability === "unavailable" ? "—" : report.xSignal?.postsCount ?? "—"}</strong>
            {report.xSignal?.recentPosts != null ? <small>{report.xSignal.recentPosts} за 15 мин · ранее {report.xSignal.previousPosts}</small> : null}
          </div>
        </div>
        {archived ? <Button variant="quiet" onClick={onLatest}>К свежему отчёту</Button> : null}
      </article>
      <article className="panel evidence-panel">
        <PanelHeader title="Ключевые источники"><BookOpen size={20} aria-hidden="true" /></PanelHeader>
        <Sources sources={sources.slice(0, 3)} />
        {Object.keys(report.providerCounts || {}).length ? <ul className="radar-provider-status">
          {Object.entries(platforms).map(([key, label]) => {
            const count = report.providerCounts[key];
            return <li key={key}><strong>{label}</strong> {count == null ? "Недоступен" : count}</li>;
          })}
        </ul> : null}
        {sources.length > 3 ? <details className="radar-detail"><summary>Все источники <ChevronDown size={16} aria-hidden="true" /></summary><Sources sources={sources.slice(3)} /></details> : null}
      </article>
    </div>
    {report.warnings?.length ? <Notice tone="warning">{report.warnings.join(" ")}</Notice> : null}
    <article className="panel opportunity-panel">
      <PanelHeader title="Как проверить гипотезу"><Target size={20} aria-hidden="true" /></PanelHeader>
      <div className="opportunity-grid">
        <div><small>Аудитория</small><strong>{opportunity.audience || "Уточняется"}</strong></div>
        <div><small>Предложение</small><strong>{opportunity.offer || "Уточняется"}</strong></div>
        <div><small>Модель дохода</small><strong>{opportunity.revenueModel || "Уточняется"}</strong></div>
      </div>
      {opportunity.validationSteps?.length ? <div className="opportunity-extension"><h3>Шаги проверки</h3><ol>{opportunity.validationSteps.map((step, index) => <li key={index}>{step}</li>)}</ol></div> : null}
      {opportunity.risks?.length ? <div className="opportunity-extension"><h3>Риски</h3><ul>{opportunity.risks.map((risk, index) => <li key={index}>{risk}</li>)}</ul></div> : null}
    </article>
    {signals.length || report.moodClusters?.length ? <details className="panel radar-detail"><summary>Детали исследования <ChevronDown size={17} aria-hidden="true" /></summary>
      {signals.length ? <section><h3>Сигналы</h3><ul>{signals.map((signal, index) => <li key={index}>{signal}</li>)}</ul></section> : null}
      {report.moodClusters?.length ? <section><h3>Темы обсуждений</h3><ul>{report.moodClusters.map((cluster) => <li key={cluster.label}><strong>{cluster.label}</strong> {cluster.description}</li>)}</ul></section> : null}
    </details> : null}
  </div>;
}

const isResult = (value) => ["completed", "insufficient_data"].includes(value?.status);


export default function TrendRadar() {
  const [latest, setLatest] = useState(null);
  const [reports, setReports] = useState([]);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [reportError, setReportError] = useState("");
  const [archiveError, setArchiveError] = useState("");
  const [runError, setRunError] = useState("");
  const [manual, setManual] = useState(null);
  const [lastSuccessfulManual, setLastSuccessfulManual] = useState(null);
  const [archivedId, setArchivedId] = useState(null);
  const [query, setQuery] = useState("");
  const requests = useRef(0);
  const runLock = useRef(false);
  const reportHeading = useRef(null);

  const refresh = useCallback(() => {
    const request = ++requests.current;
    const current = () => request === requests.current;
    void getLatestTrendReport().then((report) => {
      if (!current()) return;
      setLatest(report);
      setReportError("");
    }).catch((err) => {
      if (current()) setReportError(err.message);
    }).finally(() => {
      if (current()) setLoading(false);
    });
    void getTrendReports().then((history) => {
      if (!current()) return;
      setReports(history.items || []);
      setArchiveError("");
    }).catch((err) => {
      if (current()) setArchiveError(err.message);
    });
  }, []);

  useEffect(() => {
    refresh();
    return () => { requests.current += 1; };
  }, [refresh]);

  const manualReport = manual?.status === "running" ? reports.find((report) => report.id === manual.id) || manual : manual;
  useEffect(() => {
    if (manualReport?.status === "completed") setLastSuccessfulManual(manualReport);
  }, [manualReport]);
  const running = submitting || manualReport?.status === "running";
  const anyRunning = running || latest?.status === "running" || reports.some((item) => item.status === "running");
  useEffect(() => {
    if (!anyRunning) return undefined;
    const timer = window.setInterval(refresh, 3500);
    return () => window.clearInterval(timer);
  }, [anyRunning, refresh]);

  async function run(focusQuery) {
    if (runLock.current || running) return;
    runLock.current = true;
    setSubmitting(true);
    setArchivedId(null);
    setRunError("");
    setManual(null);
    try {
      const report = await runTrendRadar(focusQuery.trim());
      setManual(report);
    } catch (err) {
      setRunError(err.message || "Не удалось запустить исследование.");
    } finally {
      setSubmitting(false);
      runLock.current = false;
      refresh();
    }
  }

  const historical = reports.find((report) => report.id === archivedId && isResult(report));
  const recent = [latest, lastSuccessfulManual].filter(isResult)
    .sort((left, right) => (right.createdAt || "").localeCompare(left.createdAt || ""))[0];
  const current = historical || (isResult(manualReport) ? manualReport : recent || reports.find(isResult));
  const lastAttempt = manualReport || reports[0] || latest;
  const failure = runError || (lastAttempt?.status === "failed" ? lastAttempt.error || "Исследование завершилось с ошибкой." : "");
  const automaticRun = !running && (reports.find((report) => report.status === "running") || (latest?.status === "running" && latest));
  const retryQuery = lastAttempt?.focusQuery || query;
  const busy = Boolean(running || automaticRun);


  return <>
    <PageHeader title="Радар" description="Поиск тем и проверка спроса по публичным источникам."
      actions={<Button icon={RefreshCw} onClick={refresh}>Обновить отчёты</Button>} />
    <section className="radar-cover">
      <SignalArtwork />
      <div className="radar-cover-inner">
        <span className="cover-icon"><Radar size={24} aria-hidden="true" /></span>
        <h2>Исследовать тему</h2>
        <form className="radar-form" onSubmit={(event) => { event.preventDefault(); void run(query); }}>
          <div className="field"><label htmlFor="radar-query">Тема исследования <small>необязательно</small></label>
            <input id="radar-query" placeholder="Например, AI-ассистенты для риелторов" value={query} maxLength={600}
              onChange={(event) => setQuery(event.target.value)} disabled={running} /></div>
          <Button type="submit" variant="inverse" icon={Search} disabled={running}>{running ? "Исследую…" : "Исследовать"}</Button>
        </form>
      </div>
    </section>
    <XRadarPanel onResearch={(topic) => {
      setQuery(topic);
      document.getElementById("radar-query")?.focus();
    }} />
    {busy ? <Loading>Исследование в процессе{(running ? query.trim() : automaticRun?.focusQuery) ? ` · ${running ? query.trim() : automaticRun.focusQuery}` : "…"}</Loading> : null}
    {loading ? <Loading>Загружаю отчёты…</Loading> : null}
    {failure ? <Notice tone="danger">Ошибка обновления. {failure}
      <Button variant="quiet" disabled={running} onClick={() => run(retryQuery)}>Повторить запуск</Button>
    </Notice> : null}
    {reportError ? <Notice tone="warning">Последний отчёт временно недоступен. <Button variant="quiet" onClick={refresh}>Повторить</Button></Notice> : null}
    <div ref={reportHeading} tabIndex={-1} className="report-region">
      {current ? <Report report={current} archived={Boolean(historical)} onLatest={() => { setArchivedId(null); reportHeading.current?.focus(); }} /> :
        !loading && !busy && !failure && !reportError ? <div className="panel"><EmptyState icon={Globe2} title="Исследований пока нет">Укажите тему или запустите общий обзор.</EmptyState></div> : null}
    </div>
    <section className="panel archive-panel">
      <PanelHeader title="Архив исследований" />
      {archiveError ? <Notice tone="warning">Архив временно недоступен. <Button variant="quiet" onClick={refresh}>Повторить</Button></Notice> : null}
      {reports.length ? <div className="archive-list">{reports.map((item) => <details key={item.id} className="archive-row">
        <summary><span>{reportDate(item.reportDate)}</span><strong>{item.topic || item.focusQuery || "Общий обзор"}</strong><Badge status={item.status} /><ChevronDown size={17} aria-hidden="true" /></summary>
        <div>{item.summary || item.error ? <p>{item.summary || item.error}</p> : null}
          {isResult(item) ? <Button variant="quiet" icon={ArrowDown} onClick={() => { setArchivedId(item.id); requestAnimationFrame(() => reportHeading.current?.focus()); }}>Читать отчёт</Button> : null}
        </div>
      </details>)}</div> : !loading && !archiveError ? <p className="quiet-text">Сохранённые исследования появятся здесь.</p> : null}
    </section>
  </>;
}
