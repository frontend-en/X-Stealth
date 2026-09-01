import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis
} from "recharts";
import {
  AlertTriangle,
  BarChart3,
  CalendarClock,
  Check,
  CheckCircle2,
  Clock3,
  FileText,
  Gauge,
  LogOut,
  LoaderCircle,
  Play,
  RefreshCw,
  RadioTower,
  Search,
  Send,
  ShieldCheck,
  Sparkles,
  TerminalSquare,
  XCircle
} from "lucide-react";
import {
  approveQueueItem,
  getQueue,
  getRuns,
  getSettings,
  getHealth,
  getAuthSession,
  loginWithPassword,
  logout,
  rejectQueueItem,
  skipQueueItem,
  startDryRun,
  startPublish,
  startXLogin,
  getXAccounts,
  connectXAccount,
  disconnectXAccount,
  updateQueueItem,
  setUnauthorizedHandler
} from "./api/client";
import AiStudio from "./components/AiStudio";
import TrendRadar from "./components/TrendRadar";
import "./styles.css";

const statusLabels = {
  queued: "В очереди",
  draft: "Черновик",
  blocked: "Заблокировано",
  posted: "Опубликовано",
  failed: "Ошибка",
  dry_run_completed: "Пробный запуск успешен",
  running: "Выполняется",
  completed: "Завершено",
  cancelled: "Отменено"
};

Object.assign(statusLabels, {
  dry_run_passed: "Dry-run passed",
  approved: "Approved",
  skipped: "Skipped",
  rejected: "Rejected"
});

const riskLabels = {
  low: "низкий",
  medium: "средний",
  high: "высокий"
};

const pillarLabels = {
  cases: "Cases",
  errors: "Errors",
  breakdowns: "Breakdowns",
  mini_guides: "Mini guides",
  personal_experience: "Personal"
};

const ctaLabels = {
  checklist: "Checklist",
  audit: "Audit",
  consultation: "Consult",
  template: "Template",
  case_study: "Case study",
  newsletter: "Newsletter",
  none: "None"
};

const queueColors = {
  queued: "#2563eb",
  blocked: "#dc2626",
  posted: "#16a34a",
  failed: "#dc2626",
  dry_run_completed: "#0f766e",
  draft: "#f59e0b"
};

Object.assign(queueColors, {
  dry_run_passed: "#0f766e",
  approved: "#16a34a",
  skipped: "#64748b",
  rejected: "#dc2626"
});

function formatNumber(value) {
  return new Intl.NumberFormat("ru-RU").format(value);
}

function formatRemainingTime(milliseconds) {
  const totalSeconds = Math.max(0, Math.ceil(milliseconds / 1000));
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  const parts = [];

  if (hours) parts.push(`${hours} ч`);
  if (minutes || hours) parts.push(`${minutes} мин`);
  parts.push(`${seconds} с`);
  return parts.join(" ");
}

function publishTiming(settings, now) {
  const intervalMinutes = settings?.minPostIntervalMinutes;
  const allowedAt = settings?.nextPublishAllowedAt ? Date.parse(settings.nextPublishAllowedAt) : NaN;

  if (!intervalMinutes || Number.isNaN(allowedAt)) {
    return { available: true, progress: 100, message: "Доступна сейчас", detail: "Предыдущих попыток публикации нет." };
  }

  const intervalMs = intervalMinutes * 60 * 1000;
  const remainingMs = Math.max(0, allowedAt - now);
  const progress = Math.min(100, Math.max(0, ((now - (allowedAt - intervalMs)) / intervalMs) * 100));
  const availableAt = new Intl.DateTimeFormat("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit"
  }).format(new Date(allowedAt));

  return remainingMs > 0
    ? { available: false, progress, message: `Осталось ${formatRemainingTime(remainingMs)}`, detail: `Доступна ${availableAt}` }
    : { available: true, progress: 100, message: "Доступна сейчас", detail: `Интервал завершился ${availableAt}` };
}

function statusTone(status) {
  if (status === "posted" || status === "completed" || status === "dry_run_completed") return "success";
  if (status === "approved" || status === "dry_run_passed") return "success";
  if (status === "queued" || status === "running") return "info";
  if (status === "blocked" || status === "failed" || status === "rejected") return "warning";
  return "draft";
}

function StatusBadge({ status }) {
  return <span className={`badge ${statusTone(status)}`}>{statusLabels[status] || status}</span>;
}

function MetricCard({ icon: Icon, label, value, trend, tone }) {
  return (
    <section className="metric-card">
      <div className={`metric-icon ${tone}`}>
        <Icon size={20} aria-hidden="true" />
      </div>
      <div>
        <p>{label}</p>
        <strong>{value}</strong>
        <span>{trend}</span>
      </div>
    </section>
  );
}

function QueueItemActions({ item, runningAction, settings, accounts = [], onAccountAssign, onDryRun, onQueueAction, onPublish }) {
  const isPublishing = runningAction === `publish-${item.id}`;

  return (
    <div className="queue-item-actions">
      <select className="account-select" aria-label="X account for this post" value={item.xAccountId || ""} disabled={runningAction === `account-${item.id}`} onChange={(event) => onAccountAssign?.(item.id, event.target.value)}>
        <option value="">Choose X account</option>
        {accounts.filter((account) => account.status === "active").map((account) => <option key={account.id} value={account.id}>@{account.username}</option>)}
      </select>
      <button
        type="button"
        className="row-button"
        disabled={runningAction === `dry-${item.id}` || item.status === "rejected" || item.status === "skipped"}
        onClick={() => onDryRun(item.id)}
      >
        <Play size={15} aria-hidden="true" />
        Dry-run
      </button>
      <div className="row-actions">
        <button
          type="button"
          className="row-button success"
          aria-label="Approve after dry-run"
          disabled={runningAction === `approve-${item.id}` || item.status !== "dry_run_passed"}
          onClick={() => onQueueAction(item.id, "approve")}
          title="Approve after dry-run"
        >
          <Check size={15} aria-hidden="true" />
        </button>
        <button
          type="button"
          className="row-button"
          aria-label="Skip post"
          disabled={runningAction === `skip-${item.id}` || item.status === "posted"}
          onClick={() => onQueueAction(item.id, "skip")}
          title="Skip"
        >
          Skip
        </button>
        <button
          type="button"
          className="row-button warning"
          aria-label="Reject post"
          disabled={runningAction === `reject-${item.id}` || item.status === "posted"}
          onClick={() => onQueueAction(item.id, "reject")}
          title="Reject"
        >
          <XCircle size={15} aria-hidden="true" />
        </button>
        <button
          type="button"
          className="row-button publish"
          aria-label={isPublishing ? "Publishing post" : "Publish approved post"}
          aria-busy={isPublishing}
          disabled={isPublishing || item.status !== "approved" || settings?.dryRun || !settings?.postingEnabled}
          onClick={() => onPublish(item.id)}
          title={isPublishing ? "Publishing post" : "Publish approved post"}
        >
          {isPublishing ? <LoaderCircle className="publish-spinner" size={15} aria-hidden="true" /> : <Send size={15} aria-hidden="true" />}
        </button>
      </div>
    </div>
  );
}

function QueueCard({ item, runningAction, settings, accounts, onAccountAssign, onDryRun, onQueueAction, onPublish }) {
  const riskTone = item.risk === "low" ? "low" : "medium";

  return (
    <article className="queue-card">
      <div className="queue-card-header">
        <div className="queue-card-tags">
          <span>{pillarLabels[item.pillar] || item.pillar || "Без рубрики"}</span>
          <span>#{item.id}</span>
        </div>
        <StatusBadge status={item.status} />
      </div>
      <p className="queue-card-copy">{item.text}</p>
      <div className="queue-card-meta">
        <div>
          <span>Риск</span>
          <strong className={`risk ${riskTone}`}>
            {item.risk === "low" ? <CheckCircle2 size={15} /> : <AlertTriangle size={15} />}
            {riskLabels[item.risk] || item.risk}
          </strong>
        </div>
        <div>
          <span>CTA</span>
          <strong>{ctaLabels[item.ctaType] || item.ctaType || "—"}</strong>
        </div>
        <div>
          <span>Качество</span>
          <strong>{item.qualityScore ?? "—"}</strong>
        </div>
        <div>
          <span>Длина</span>
          <strong>{item.textLength ?? "—"}</strong>
        </div>
      </div>
      <details className="queue-card-details">
        <summary>Детали поста</summary>
        <dl>
          <div><dt>Источник</dt><dd>{item.source || "—"}</dd></div>
          <div><dt>UTM</dt><dd>{item.utmUrl ? <a className="utm-link" href={item.utmUrl} target="_blank" rel="noreferrer">Открыть ссылку</a> : "—"}</dd></div>
        </dl>
      </details>
      <QueueItemActions
        item={item}
        runningAction={runningAction}
        settings={settings}
        accounts={accounts}
        onAccountAssign={onAccountAssign}
        onDryRun={onDryRun}
        onQueueAction={onQueueAction}
        onPublish={onPublish}
      />
    </article>
  );
}

function buildQueueMix(items) {
  const counts = items.reduce((acc, item) => {
    acc[item.status] = (acc[item.status] || 0) + 1;
    return acc;
  }, {});

  return Object.entries(counts).map(([name, value]) => ({
    name: statusLabels[name] || name,
    value,
    color: queueColors[name] || "#64748b"
  }));
}

function buildRunChart(runs) {
  const counts = runs.reduce((acc, run) => {
    acc[run.status] = (acc[run.status] || 0) + 1;
    return acc;
  }, {});

  return Object.entries(counts).map(([status, count]) => ({
    status: statusLabels[status] || status,
    count
  }));
}

function routeFromLocation() {
  const match = window.location.pathname.match(/^\/ai-studio\/s\/(\d+)\/?$/);
  if (match) return { view: "studio", sessionNumber: Number(match[1]) };
  if (window.location.pathname === "/ai-studio" || window.location.pathname === "/ai-studio/") {
    return { view: "studio", sessionNumber: null };
  }
  if (window.location.pathname === "/trend-radar" || window.location.pathname === "/trend-radar/") {
    return { view: "trend", sessionNumber: null };
  }
  return { view: "dashboard", sessionNumber: null };
}

function PasswordLoginScreen({ onAccepted }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(event) {
    event.preventDefault();
    setSubmitting(true);
    setError("");
    try {
      onAccepted(await loginWithPassword(password));
      setPassword("");
    } catch (submitError) {
      setError(submitError.message || "Не удалось выполнить вход.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <main className="login-page">
      <section className="login-card" aria-labelledby="password-login-title">
        <div className="login-mark"><ShieldCheck size={30} aria-hidden="true" /></div>
        <p className="eyebrow">X Stealth AutoPoster</p>
        <h1 id="password-login-title">Вход в дашборд</h1>
        <p className="login-hint">Введите пароль оператора, затем подтвердите личность через X.</p>
        <form className="login-form" onSubmit={handleSubmit}>
          <label htmlFor="dashboard-password">Пароль</label>
          <input
            id="dashboard-password"
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            autoComplete="current-password"
            required
            disabled={submitting}
          />
          {error ? <p className="login-error" role="alert">{error}</p> : null}
          <button className="primary-button login-submit" type="submit" disabled={submitting}>
            {submitting ? "Проверяю…" : "Продолжить"}
          </button>
        </form>
      </section>
    </main>
  );
}

function XLoginScreen() {
  const callbackError = new URLSearchParams(window.location.search).get("oauth_error");
  return (
    <main className="login-page">
      <section className="login-card" aria-labelledby="login-title">
        <div className="login-mark"><ShieldCheck size={30} aria-hidden="true" /></div>
        <p className="eyebrow">X Stealth AutoPoster</p>
        <h1 id="login-title">Войдите через X</h1>
        <p className="login-hint">X подтвердит вашу личность. Аккаунт для публикации подключается отдельно.</p>
        {callbackError ? <p className="login-error" role="alert">{callbackError}</p> : null}
        <button className="primary-button login-submit" type="button" onClick={startXLogin}>Продолжить с X</button>
      </section>
    </main>
  );
}

function Dashboard({ onLogout, identityKey }) {
  const [settings, setSettings] = useState(null);
  const [queue, setQueue] = useState([]);
  const [runs, setRuns] = useState([]);
  const [health, setHealth] = useState(null);
  const [query, setQuery] = useState("");
  const [pillarFilter, setPillarFilter] = useState("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [runningAction, setRunningAction] = useState("");
  const publishRequestLock = useRef(false);
  const [route, setRoute] = useState(routeFromLocation);
  const [pendingSection, setPendingSection] = useState("");
  const [now, setNow] = useState(() => Date.now());
  const [accounts, setAccounts] = useState([]);
  const [accountBusy, setAccountBusy] = useState(false);
  const view = route.view;

  const refresh = useCallback(async () => {
    setError("");
    const [healthData, settingsData, queueData, runsData, accountsData] = await Promise.all([
      getHealth(),
      getSettings(),
      getQueue(),
      getRuns(),
      getXAccounts()
    ]);

    setHealth(healthData);
    setSettings(settingsData);
    setQueue(queueData.items || []);
    setRuns(runsData.items || []);
    setAccounts(accountsData || []);
  }, []);

  useEffect(() => {
    refresh()
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false));
  }, [refresh]);

  useEffect(() => {
    if (view !== "dashboard" || !pendingSection) return;
    document.getElementById(pendingSection)?.scrollIntoView({ behavior: "smooth", block: "start" });
    setPendingSection("");
  }, [view, pendingSection]);

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    const syncRoute = () => setRoute(routeFromLocation());
    window.addEventListener("popstate", syncRoute);
    return () => window.removeEventListener("popstate", syncRoute);
  }, []);

  function showDashboardSection(section) {
    window.history.replaceState(null, "", `#${section}`);
    setPendingSection(section);
    setRoute({ view: "dashboard", sessionNumber: null });
  }

  function openStudio(sessionNumber = null) {
    const path = sessionNumber ? `/ai-studio/s/${sessionNumber}` : "/ai-studio";
    window.history.pushState(null, "", path);
    setRoute({ view: "studio", sessionNumber });
  }

  function openDashboard() {
    window.history.pushState(null, "", "/");
    setRoute({ view: "dashboard", sessionNumber: null });
  }

  function openTrendRadar() {
    window.history.pushState(null, "", "/trend-radar");
    setRoute({ view: "trend", sessionNumber: null });
  }

  const filteredQueue = useMemo(() => {
    const normalized = query.trim().toLowerCase();
    return queue.filter((item) => {
      const matchesPillar = pillarFilter === "all" || item.pillar === pillarFilter;
      const matchesQuery = !normalized || item.text.toLowerCase().includes(normalized) || item.id.includes(normalized);
      return matchesPillar && matchesQuery;
    });
  }, [queue, query, pillarFilter]);

  const queueMix = useMemo(() => buildQueueMix(queue), [queue]);
  const runChart = useMemo(() => buildRunChart(runs), [runs]);
  const blockedCount = queue.filter((item) => item.status === "blocked").length;
  const approvedCount = queue.filter((item) => item.status === "approved").length;
  const latestRun = runs[0];
  const nextPublishTiming = publishTiming(settings, now);

  async function handleDryRun(itemId) {
    setRunningAction(`dry-${itemId}`);
    setError("");
    try {
      await startDryRun(itemId);
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setRunningAction("");
    }
  }

  async function handleQueueAction(itemId, action) {
    setRunningAction(`${action}-${itemId}`);
    setError("");
    const calls = {
      approve: approveQueueItem,
      skip: skipQueueItem,
      reject: rejectQueueItem
    };
    try {
      await calls[action](itemId);
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setRunningAction("");
    }
  }

  async function handlePublish(itemId) {
    if (publishRequestLock.current) return;

    publishRequestLock.current = true;
    setRunningAction(`publish-${itemId}`);
    setError("");
    try {
      await startPublish(itemId, true);
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setRunningAction("");
      publishRequestLock.current = false;
    }
  }

  async function handleAccountAssignment(itemId, xAccountId) {
    setRunningAction(`account-${itemId}`);
    setError("");
    try {
      await updateQueueItem(itemId, { xAccountId: xAccountId || null });
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setRunningAction("");
    }
  }

  return (
    <main className="app-shell">
      <aside className="sidebar" aria-label="Навигация панели">
        <div className="brand">
          <div className="brand-mark">
            <ShieldCheck size={24} aria-hidden="true" />
          </div>
          <div>
            <strong>X Stealth</strong>
            <span>AutoPoster</span>
          </div>
        </div>

        <nav>
          <button type="button" aria-label="Обзор" className={view === "dashboard" ? "active" : ""} onClick={openDashboard}>
            <BarChart3 size={18} aria-hidden="true" />
            Обзор
          </button>
          <button type="button" aria-label="AI Studio" className={view === "studio" ? "active" : ""} onClick={() => openStudio()}>
            <Sparkles size={18} aria-hidden="true" />
            AI Studio
          </button>
          <button type="button" aria-label="Радар AI-возможностей" className={view === "trend" ? "active" : ""} onClick={openTrendRadar}>
            <RadioTower size={18} aria-hidden="true" />
            Радар AI-возможностей
          </button>
          <button type="button" aria-label="Очередь" onClick={() => showDashboardSection("queue")}>
            <CalendarClock size={18} aria-hidden="true" />
            Очередь
          </button>
        </nav>
        <div className="sidebar-footer">
          <button type="button" className="sidebar-logout" onClick={onLogout}>
            <LogOut size={18} aria-hidden="true" />
            Выйти
          </button>
        </div>
      </aside>

      {view === "studio" ? (
          <section className="content"><AiStudio key={`ai-studio-${identityKey}`} sessionNumber={route.sessionNumber} onNavigateSession={openStudio} onNavigateTrendRadar={openTrendRadar} onDraftCreated={() => { window.history.pushState(null, "", "/#queue"); setPendingSection("queue"); setRoute({ view: "dashboard", sessionNumber: null }); refresh().catch((err) => setError(err.message)); }} /></section>
      ) : view === "trend" ? (
        <section className="content"><TrendRadar /></section>
      ) : (
      <section className="content" id="overview">
        <header className="topbar">
          <div>
            <p className="eyebrow">Живая панель</p>
            <h1>Очередь, пробные запуски и состояние бэкенда</h1>
          </div>
          <div className="topbar-actions">
            <label className="search-box">
              <Search size={18} aria-hidden="true" />
              <input
                type="search"
                placeholder="Поиск по очереди"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </label>
            <label className="select-box">
              <select value={pillarFilter} onChange={(event) => setPillarFilter(event.target.value)}>
                <option value="all">All pillars</option>
                {Object.entries(pillarLabels).map(([value, label]) => (
                  <option key={value} value={value}>{label}</option>
                ))}
              </select>
            </label>
            <button
              type="button"
              className="icon-button"
              aria-label="Обновить данные"
              onClick={() => refresh().catch((err) => setError(err.message))}
            >
              <RefreshCw size={18} aria-hidden="true" />
            </button>
          </div>
        </header>

        {error ? (
          <section className="state-banner error">
            <AlertTriangle size={18} aria-hidden="true" />
            <span>{error}</span>
          </section>
        ) : null}

        {loading ? (
          <section className="state-banner">
            <Clock3 size={18} aria-hidden="true" />
            <span>Загружаю данные backend...</span>
          </section>
        ) : null}

        <section className="metrics-grid" aria-label="Ключевые метрики">
          <MetricCard
            icon={FileText}
            label="Постов в очереди"
            value={formatNumber(queue.length)}
            trend={`${blockedCount} заблокировано валидацией`}
            tone="blue"
          />
          <MetricCard
            icon={Gauge}
            label="Пробный режим"
            value={settings?.dryRun ? "Вкл" : "Выкл"}
            trend={settings?.postingEnabled ? "Публикация включена" : "Публикация выключена"}
            tone={settings?.dryRun ? "green" : "amber"}
          />
          <MetricCard
            icon={TerminalSquare}
            label="Запуски"
            value={formatNumber(runs.length)}
            trend={latestRun ? `Последний: ${statusLabels[latestRun.status] || latestRun.status}` : "Запусков пока нет"}
            tone="amber"
          />
        </section>

        <section className="panel account-panel" aria-labelledby="x-accounts-title">
          <div className="panel-header">
            <div>
              <p className="eyebrow">X publishing</p>
              <h2 id="x-accounts-title">Connected X accounts</h2>
            </div>
            <button className="primary-button" type="button" onClick={connectXAccount}>Connect account</button>
          </div>
          {accounts.length ? (
            <div className="account-list">
              {accounts.map((account) => (
                <div className="account-row" key={account.id}>
                  <div><strong>@{account.username}</strong><span>{account.name}</span></div>
                  <span className={`badge ${account.status === "active" ? "success" : "warning"}`}>{account.status === "active" ? "Ready" : "Reconnect"}</span>
                  <button className="row-button warning" type="button" disabled={accountBusy} onClick={async () => {
                    setAccountBusy(true);
                    try { await disconnectXAccount(account.id); await refresh(); }
                    catch (err) { setError(err.message); }
                    finally { setAccountBusy(false); }
                  }}>Disconnect</button>
                </div>
              ))}
            </div>
          ) : <div className="empty-state">Connect an X account before assigning it to a post.</div>}
        </section>

        <section className="dashboard-grid">
          <article className="panel chart-panel">
            <div className="panel-header">
              <div>
                <p className="eyebrow">История запусков</p>
                <h2>Запуски по статусам</h2>
              </div>
            </div>
            <div className="chart-box">
              {runChart.length ? (
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={runChart} margin={{ top: 12, right: 16, left: 0, bottom: 0 }}>
                    <CartesianGrid stroke="#dbe3ef" strokeDasharray="4 4" vertical={false} />
                    <XAxis dataKey="status" axisLine={false} tickLine={false} />
                    <YAxis allowDecimals={false} axisLine={false} tickLine={false} width={46} />
                    <Tooltip />
                    <Bar dataKey="count" name="Запуски" fill="#0f766e" radius={[6, 6, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              ) : (
                <div className="empty-state">Запусков пока нет. Запустите пробный запуск из очереди.</div>
              )}
            </div>
          </article>

          <article className="panel compact-panel">
            <div className="panel-header">
              <div>
                <p className="eyebrow">Состав очереди</p>
                <h2>Статусы</h2>
              </div>
            </div>
            <div className="donut-wrap">
              {queueMix.length ? (
                <>
                  <ResponsiveContainer width="100%" height={210}>
                    <PieChart>
                      <Pie data={queueMix} dataKey="value" nameKey="name" innerRadius={54} outerRadius={78} paddingAngle={4}>
                        {queueMix.map((entry) => (
                          <Cell key={entry.name} fill={entry.color} />
                        ))}
                      </Pie>
                      <Tooltip />
                    </PieChart>
                  </ResponsiveContainer>
                  <div className="legend-list">
                    {queueMix.map((entry) => (
                      <span key={entry.name}>
                        <i style={{ background: entry.color }} />
                        {entry.name}
                      </span>
                    ))}
                  </div>
                </>
              ) : (
                <div className="empty-state">В очереди пока нет постов.</div>
              )}
            </div>
          </article>

          <article className="panel compact-panel">
            <div className="panel-header">
              <div>
                <p className="eyebrow">Состояние бэкенда</p>
                <h2>Ограничители запуска</h2>
              </div>
            </div>
            <div className="settings-list">
              <span>OAuth X: <strong>{settings?.xOAuthConfigured ? "configured" : "not configured"}</strong></span>
              <span>X accounts: <strong>{accounts.length}</strong></span>
              <span>Мин. интервал: <strong>{settings?.minPostIntervalMinutes ?? "-"} мин</strong></span>
              <div className="publish-timing" aria-live="polite">
                <div className="publish-timing-header">
                  <span>Следующая публикация</span>
                  <strong className={nextPublishTiming.available ? "available" : "waiting"}>{nextPublishTiming.message}</strong>
                </div>
                <div className="publish-progress" aria-hidden="true"><span style={{ width: `${nextPublishTiming.progress}%` }} /></div>
                <small>{nextPublishTiming.detail}</small>
              </div>
            </div>
          </article>
        </section>

        <section className="panel table-panel" id="queue">
          <div className="panel-header">
            <div>
              <p className="eyebrow">Очередь</p>
              <h2>Посты из источника данных бэкенда</h2>
            </div>
            <div className="table-actions">
              <button type="button" className="ghost-button" onClick={() => refresh().catch((err) => setError(err.message))}>
                <RefreshCw size={16} aria-hidden="true" />
                Обновить
              </button>
            </div>
          </div>

          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Pillar</th>
                  <th>CTA</th>
                  <th>Quality</th>
                  <th>UTM</th>
                  <th>Текст</th>
                  <th>Статус</th>
                  <th>Длина</th>
                  <th>Риск</th>
                  <th>Источник</th>
                  <th>Действие</th>
                </tr>
              </thead>
              <tbody>
                {filteredQueue.map((item) => (
                  <tr key={item.id}>
                    <td data-label="ID">{item.id}</td>
                    <td data-label="Рубрика">{pillarLabels[item.pillar] || item.pillar || "-"}</td>
                    <td data-label="CTA">{ctaLabels[item.ctaType] || item.ctaType || "-"}</td>
                    <td data-label="Качество">{item.qualityScore ?? "-"}</td>
                    <td data-label="UTM">
                      {item.utmUrl ? (
                        <a className="utm-link" href={item.utmUrl} target="_blank" rel="noreferrer">Preview</a>
                      ) : (
                        "-"
                      )}
                    </td>
                    <td data-label="Текст" data-field="content">
                      <div className="post-title">
                        <strong>{item.text}</strong>
                      </div>
                    </td>
                    <td data-label="Статус">
                      <StatusBadge status={item.status} />
                    </td>
                    <td data-label="Длина">{item.textLength}</td>
                    <td data-label="Риск">
                      <span className={`risk ${item.risk === "low" ? "low" : "medium"}`}>
                        {item.risk === "low" ? <CheckCircle2 size={15} /> : <AlertTriangle size={15} />}
                        {riskLabels[item.risk] || item.risk}
                      </span>
                    </td>
                    <td data-label="Источник">{item.source}</td>
                    <td data-label="Действия" data-field="actions">
                      <QueueItemActions
                        item={item}
                        runningAction={runningAction}
                        settings={settings}
                        accounts={accounts}
                        onAccountAssign={handleAccountAssignment}
                        onDryRun={handleDryRun}
                        onQueueAction={handleQueueAction}
                        onPublish={handlePublish}
                      />
                    </td>
                  </tr>
                ))}
                {!filteredQueue.length ? (
                  <tr>
                    <td colSpan="11">
                      <div className="empty-state">По текущему фильтру постов нет.</div>
                    </td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          </div>
          <div className="queue-cards" aria-label="Посты в очереди">
            {filteredQueue.map((item) => (
              <QueueCard
                key={item.id}
                item={item}
                runningAction={runningAction}
                settings={settings}
                accounts={accounts}
                onAccountAssign={handleAccountAssignment}
                onDryRun={handleDryRun}
                onQueueAction={handleQueueAction}
                onPublish={handlePublish}
              />
            ))}
            {!filteredQueue.length ? <div className="empty-state">По текущему фильтру постов нет.</div> : null}
          </div>
        </section>

      </section>
      )}
    </main>
  );
}

function App() {
  const [session, setSession] = useState(null);

  useEffect(() => {
    let active = true;
    setUnauthorizedHandler(() => {
      if (active) setSession({ authenticated: false, passwordAccepted: false });
    });
    getAuthSession()
      .then((nextSession) => {
        if (active) setSession(nextSession);
      })
      .catch(() => {
        if (active) setSession({ authenticated: false, passwordAccepted: false });
      });
    return () => {
      active = false;
      setUnauthorizedHandler(null);
    };
  }, []);

  if (session === null) {
    return <main className="login-page"><div className="state-banner">Проверяю сессию…</div></main>;
  }
  if (!session.passwordAccepted) return <PasswordLoginScreen onAccepted={setSession} />;
  if (!session.authenticated) return <XLoginScreen />;
  const identityKey = session.user?.id || "authenticated-user";
  return <Dashboard key={`dashboard-${identityKey}`} identityKey={identityKey} onLogout={async () => {
    try {
      setSession(await logout());
    } finally {
      setSession({ authenticated: false, passwordAccepted: false });
    }
  }} />;
}

const rootElement = document.getElementById("root");
const root = globalThis.__xStealthRoot || createRoot(rootElement);
globalThis.__xStealthRoot = root;
root.render(<App />);
