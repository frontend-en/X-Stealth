import React, { useCallback, useEffect, useRef, useState } from "react";
import { ArrowUpRight, RefreshCw } from "lucide-react";
import { getLatestTrendReport, getTrendReports, runTrendRadar } from "../api/client";

const dateFormat = new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
const dateKey = new Intl.DateTimeFormat("sv-SE", { timeZone: "Europe/Moscow" });
const statuses = {
  running: "Запуск в процессе", failed: "Ошибка обновления",
  insufficient_data: "Нужны источники", completed: "Завершён"
};
const platformLabels = { reddit: "Reddit", web: "Веб-поиск", x: "X" };

function reportDate(value) {
  const date = /^\d{4}-\d{2}-\d{2}$/.test(value || "") ? new Date(value + "T12:00:00Z") : new Date(NaN);
  return Number.isFinite(date.getTime()) ? dateFormat.format(date) : "Дата неизвестна";
}

function confidenceLabel(value) {
  return { high: "Высокая", medium: "Средняя", low: "Низкая" }[value] || "Низкая";
}

function SourceLink({ source }) {
  let url;
  try { url = new URL(source.url); } catch { return null; }
  if (!["http:", "https:"].includes(url.protocol)) return null;
  return <a href={url.href} target="_blank" rel="noreferrer">
    <span className={`source-platform ${source.platform}`}>{platformLabels[source.platform] || "Источник"}</span>
    <span><strong>{source.title || url.hostname}</strong>{source.summary ? <small>{source.summary}</small> : null}</span>
    <ArrowUpRight size={16} aria-hidden="true" />
  </a>;
}

function RadarReport({ report, historical }) {
  const sources = report.sources || [];
  const dates = [reportDate(report.reportDate), report.windowHours ? "Окно сбора " + report.windowHours + " ч" : null].filter(Boolean);
  const age = historical ? "Архивный" : report.reportDate === dateKey.format(new Date()) ? "Свежий" : "Архивный";
  return <>
    <article className="trend-lead">
      <div className="trend-lead-title">
        <p>{dates.join(" · ")} <span className="badge info">{age}</span></p>
        <h2>{report.topic || "Недостаточно подтверждённых сигналов"}</h2>
        {report.summary ? <p>{report.summary}</p> : null}
        {report.focusQuery ? <small className="focus-query">Запрос: {report.focusQuery}</small> : null}
      </div>
      <div className="trend-confidence"><span>Уверенность</span><strong>{confidenceLabel(report.confidence)}</strong>
        <small>{sources.length} подтверждённых источников</small>
      </div>
    </article>

    <article className="source-ledger">
      <h2>На чём основан вывод</h2>
      <div className="source-list">
        {sources.slice(0, 3).map((source) => <SourceLink key={source.url} source={source} />)}
        {!sources.length ? <p>Подтверждённых источников по теме пока нет.</p> : null}
      </div>
      {Object.keys(report.providerCounts || {}).length ? <ul className="radar-provider-status">
        {Object.entries(platformLabels).map(([key, label]) => {
          const count = report.providerCounts[key];
          return <li key={key}><strong>{label}</strong><span>{count == null ? "Источник недоступен" : count === 0 ? "0 результатов" : String(count)}</span></li>;
        })}
      </ul> : null}
      {report.warnings?.length ? <p className="trend-warnings">{report.warnings.join(" ")}</p> : null}
    </article>

    <article className="opportunity-card">
      <div className="opportunity-card-title"><h2>Как проверить гипотезу</h2></div>
      <div><span>Кому</span><strong>{report.opportunity?.audience || "Аудитория уточняется"}</strong></div>
      <div><span>Что предложить</span><strong>{report.opportunity?.offer || "Нужны дополнительные источники"}</strong></div>
      <div><span>Как зарабатывать</span><strong>{report.opportunity?.revenueModel || "Модель дохода уточняется"}</strong></div>
      {report.opportunity?.validationSteps?.length ? <div className="opportunity-steps"><span>Шаги проверки</span>
        <ol>{report.opportunity.validationSteps.map((item, index) => <li key={index}>{item}</li>)}</ol>
      </div> : null}
      {report.opportunity?.risks?.length ? <div className="opportunity-risks"><span>Риски</span><p>{report.opportunity.risks.join(" · ")}</p></div> : null}
    </article>

    {(report.precursors?.length || report.whyItRose?.length || report.moodClusters?.length || sources.length > 3) ? <details className="panel radar-more">
      <summary>Дополнительные сигналы и источники</summary>
      {report.precursors?.length || report.whyItRose?.length ? <ul>{[...(report.precursors || []), ...(report.whyItRose || [])].map((item, index) => <li key={index}>{item}</li>)}</ul> : null}
      {report.moodClusters?.length ? <ul>{report.moodClusters.map((item) => <li key={item.label}><strong>{item.label}</strong> {item.description}</li>)}</ul> : null}
      {sources.length > 3 ? <div className="source-list">{sources.slice(3).map((source) => <SourceLink key={source.url} source={source} />)}</div> : null}
    </details> : null}
  </>;
}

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

  const isResult = (report) => ["completed", "insufficient_data"].includes(report?.status);
  const historical = reports.find((report) => report.id === archivedId && isResult(report));
  const recent = [latest, lastSuccessfulManual].filter(isResult)
    .sort((left, right) => (right.createdAt || "").localeCompare(left.createdAt || ""))[0];
  const current = historical || (isResult(manualReport) ? manualReport : recent);
  const lastAttempt = manualReport || reports[0] || latest;
  const failure = runError || (lastAttempt?.status === "failed" ? lastAttempt.error || "Исследование завершилось с ошибкой." : "");
  const automaticRun = !running && (reports.find((report) => report.status === "running") || (latest?.status === "running" && latest));
  const retryQuery = lastAttempt?.focusQuery || query;

  return <section className="trend-radar-page" aria-label="Радар AI-возможностей">
    <header className="trend-radar-header">
      <div><h1>Радар AI-возможностей</h1><p>Проверяйте спрос на продукты и услуги с ИИ по публичным источникам.</p></div>
    </header>
    <form className="trend-query" onSubmit={(event) => { event.preventDefault(); void run(query); }}>
      <label htmlFor="trend-query-input"><span>Тема <small>(необязательно)</small></span>
        <small id="trend-query-hint">Оставьте поле пустым для общего обзора.</small></label>
      <input id="trend-query-input" aria-describedby="trend-query-hint" value={query}
        onChange={(event) => setQuery(event.target.value)} maxLength={600} placeholder="Например, AI-ассистенты для риелторов" disabled={running} />
      <button type="submit" className="primary-button" disabled={running}>{running ? "Исследую…" : "Исследовать"}</button>
    </form>
    <div role="status">
      {running ? <p className="state-banner">Запуск в процессе{query.trim() ? " · " + query.trim() : ""}</p> : null}
      {automaticRun ? <p className="state-banner">Запуск в процессе{automaticRun.focusQuery ? " · " + automaticRun.focusQuery : ""}</p> : null}
      {loading ? <p className="state-banner">Загружаю отчёт…</p> : null}
    </div>
    {failure ? <div className="state-banner error" role="alert">
      <span>Ошибка обновления. {failure}</span>
      <button className="ghost-button" type="button" disabled={running} onClick={() => run(retryQuery)}>Повторить запуск</button>
    </div> : null}
    {reportError ? <div className="state-banner error" role="alert">Отчёт временно недоступен.
      <button className="ghost-button" type="button" onClick={refresh}>Обновить отчёт</button>
    </div> : null}
    <div ref={reportHeading} tabIndex={-1} className="radar-results">
      {historical ? <div className="radar-history-selection"><strong>Просмотр архивного отчёта</strong>
        <button className="ghost-button" type="button" onClick={() => setArchivedId(null)}>К последнему отчёту</button>
      </div> : null}
      {current ? <RadarReport report={current} historical={Boolean(historical)} /> : null}
      {!loading && !current && !failure && !reportError && !anyRunning ? <div className="trend-empty">
        <h2>Исследований пока нет</h2><p>Укажите тему или запустите общий обзор.</p>
      </div> : null}
    </div>
    <section className="panel trend-history">
      <div className="panel-header"><h2>Архив исследований</h2></div>
      {archiveError ? <div className="state-banner error" role="alert">Архив временно недоступен.
        <button type="button" className="ghost-button" onClick={refresh}><RefreshCw size={16} aria-hidden="true" /> Повторить</button>
      </div> : null}
      <div className="radar-history-list">
        {reports.map((report) => <details key={report.id}>
          <summary><span>{reportDate(report.reportDate)}</span><strong>{report.topic || report.focusQuery || "Общий обзор"}</strong>
            <span className={`badge ${report.status === "failed" ? "warning" : "info"}`}>{statuses[report.status] || "Запись"}</span></summary>
          <div>
            {report.summary ? <p>{report.summary}</p> : null}
            {report.error ? <p>{report.error}</p> : null}
            {isResult(report) ? <button type="button" className="row-button" onClick={() => {
              setArchivedId(report.id);
              requestAnimationFrame(() => reportHeading.current?.focus());
            }}>Открыть отчёт</button> : null}
          </div>
        </details>)}
        {!reports.length && !archiveError ? <p>Здесь появятся завершённые и прерванные исследования.</p> : null}
      </div>
    </section>
  </section>;
}
