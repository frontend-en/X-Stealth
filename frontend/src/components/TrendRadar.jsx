import React, { useEffect, useRef, useState } from "react";
import { ArrowDown, ArrowUpRight, BookOpen, ChevronDown, Globe2, Radar, RefreshCw, Search, Target } from "lucide-react";
import { getLatestTrendReport, getTrendReports, runTrendRadar } from "../api/client";
import { Badge, Button, EmptyState, Loading, Notice, PageHeader, PanelHeader, SignalArtwork } from "./ui";

const platforms = { reddit: "Reddit", x: "X", web: "Веб" };
const confidence = { high: ["Высокая", "positive"], medium: ["Средняя", "accent"], low: ["Низкая", "warning"] };

function reportDate(value) {
  if (!value) return "Дата неизвестна";
  const date = new Date(value.length === 10 ? value + "T12:00:00" : value);
  return Number.isFinite(date.getTime())
    ? new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "long", year: "numeric" }).format(date) : "Дата неизвестна";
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
          {archived ? <Badge>Архив</Badge> : null}
        </div>
        <h2>{report.topic || "Тема пока не подтверждена"}</h2>
        {report.summary ? <p>{report.summary}</p> : null}
        {report.focusQuery ? <p className="quiet-text">Запрос — {report.focusQuery}</p> : null}
        <div className="report-stats"><div><span>Уверенность</span><Badge tone={tone}>{level}</Badge></div>
          <div><span>Источники</span><strong>{sources.length}</strong></div>
          <div><span>Выборка X</span><strong>{report.xSignal?.availability === "unavailable" ? "Недоступна" : report.xSignal?.postsCount ?? "—"}</strong></div>
        </div>
        {archived ? <Button variant="quiet" onClick={onLatest}>К свежему отчёту</Button> : null}
      </article>
      <article className="panel evidence-panel">
        <PanelHeader title="Ключевые источники"><BookOpen size={20} aria-hidden="true" /></PanelHeader>
        <Sources sources={sources.slice(0, 3)} />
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
  const [report, setReport] = useState(null);
  const [archive, setArchive] = useState([]);
  const [archiveId, setArchiveId] = useState(null);
  const [attempt, setAttempt] = useState(null);
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [failures, setFailures] = useState({});
  const lock = useRef(false);
  const request = useRef(0);
  const reportRegion = useRef(null);

  async function refresh() {
    const id = ++request.current;
    const [latest, history] = await Promise.allSettled([getLatestTrendReport(), getTrendReports()]);
    if (id !== request.current) return;
    if (latest.status === "fulfilled") {
      if (isResult(latest.value)) setReport(latest.value);
      setAttempt(latest.value);
    }
    if (history.status === "fulfilled") {
      const items = history.value?.items || [];
      setArchive(items);
      if (!isResult(latest.value)) setReport((current) => items.find(isResult) || current);
    }
    setFailures((previous) => ({ ...previous, report: latest.status === "rejected", archive: history.status === "rejected" }));
    setLoading(false);
  }

  useEffect(() => { void refresh(); return () => { request.current += 1; }; }, []);
  useEffect(() => {
    if (attempt?.status !== "running" || running) return undefined;
    const timer = window.setInterval(refresh, 4000);
    return () => window.clearInterval(timer);
  }, [attempt?.status, running]);

  async function run(event) {
    event.preventDefault();
    if (lock.current) return;
    lock.current = true;
    setRunning(true);
    setArchiveId(null);
    setFailures((previous) => ({ ...previous, run: "" }));
    try {
      const result = await runTrendRadar(query.trim());
      if (isResult(result)) setReport(result);
      setAttempt(result);
      const history = await getTrendReports().catch(() => null);
      if (history) setArchive(history.items || []);
      setFailures((previous) => ({ ...previous, archive: !history }));
    } catch (err) {
      setFailures((previous) => ({ ...previous, run: err.message || "Попробуйте запустить исследование ещё раз." }));
    } finally {
      lock.current = false;
      setRunning(false);
    }
  }

  const archived = archive.find((item) => item.id === archiveId && isResult(item));
  const busy = running || attempt?.status === "running";
  return <>
    <PageHeader title="Радар" description="Поиск тем и проверка спроса по публичным источникам."
      actions={<Button icon={RefreshCw} onClick={refresh}>Обновить отчёты</Button>} />
    <section className="radar-cover">
      <SignalArtwork />
      <div className="radar-cover-inner">
        <span className="cover-icon"><Radar size={24} aria-hidden="true" /></span>
        <h2>Исследовать тему</h2>
        <form className="radar-form" onSubmit={run}>
          <div className="field"><label htmlFor="radar-query">Тема исследования <small>необязательно</small></label>
            <input id="radar-query" placeholder="Например, AI-ассистенты для риелторов" value={query} maxLength={600}
              onChange={(event) => setQuery(event.target.value)} disabled={busy} /></div>
          <Button type="submit" variant="inverse" icon={Search} disabled={busy}>{busy ? "Исследую…" : "Исследовать"}</Button>
        </form>
      </div>
    </section>
    {busy ? <Loading>Исследование в процессе…</Loading> : null}
    {loading ? <Loading>Загружаю отчёты…</Loading> : null}
    {failures.run || attempt?.status === "failed" ? <Notice tone="danger">Исследование завершилось с ошибкой. {failures.run || attempt.error || "Попробуйте повторить запуск."}</Notice> : null}
    {failures.report ? <Notice tone="warning">Последний отчёт временно недоступен. <Button variant="quiet" onClick={refresh}>Повторить</Button></Notice> : null}
    <div ref={reportRegion} tabIndex={-1} className="report-region">
      {archived || report ? <Report report={archived || report} archived={Boolean(archived)} onLatest={() => { setArchiveId(null); reportRegion.current?.focus(); }} /> :
        !loading && !busy && !failures.report ? <div className="panel"><EmptyState icon={Globe2} title="Исследований пока нет">Укажите тему или запустите общий обзор.</EmptyState></div> : null}
    </div>
    <section className="panel archive-panel">
      <PanelHeader title="Архив исследований" />
      {failures.archive ? <Notice tone="warning">Архив временно недоступен. <Button variant="quiet" onClick={refresh}>Повторить</Button></Notice> : null}
      {archive.length ? <div className="archive-list">{archive.map((item) => <details key={item.id} className="archive-row">
        <summary><span>{reportDate(item.reportDate)}</span><strong>{item.topic || item.focusQuery || "Общий обзор"}</strong><Badge status={item.status} /><ChevronDown size={17} aria-hidden="true" /></summary>
        <div>{item.summary || item.error ? <p>{item.summary || item.error}</p> : null}
          {isResult(item) ? <Button variant="quiet" icon={ArrowDown} onClick={() => { setArchiveId(item.id); reportRegion.current?.focus(); }}>Читать отчёт</Button> : null}
        </div>
      </details>)}</div> : !loading && !failures.archive ? <p className="quiet-text">Сохранённые исследования появятся здесь.</p> : null}
    </section>
  </>;
}
