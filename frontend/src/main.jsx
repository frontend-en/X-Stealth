import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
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
  Play,
  RefreshCw,
  RadioTower,
  Search,
  Send,
  ShieldCheck,
  Sparkles,
  TerminalSquare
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
  reconcilePublish,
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
  dry_run_passed: "Проверено",
  approved: "Согласовано",
  skipped: "Пропущено",
  rejected: "Отклонено",
  publishing: "Публикуется",
  publish_unknown: "Требуется сверка",
  unknown: "Исход неизвестен"
});

const riskLabels = {
  low: "низкий",
  medium: "средний",
  high: "высокий"
};

const pillarLabels = {
  cases: "Кейсы", errors: "Ошибки", breakdowns: "Разборы", mini_guides: "Мини-гайды", personal_experience: "Личный опыт"
};
const ctaLabels = {
  checklist: "Чек-лист", audit: "Аудит", consultation: "Консультация", template: "Шаблон",
  case_study: "Кейс", newsletter: "Рассылка", none: "Без призыва"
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
  if (status === "queued" || status === "running" || status === "publishing") return "info";
  if (status === "failed" || status === "rejected") return "error";
  if (status === "blocked" || status === "publish_unknown" || status === "unknown") return "warning";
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

const editableStatuses = new Set(["draft", "queued", "blocked", "failed", "dry_run_completed", "dry_run_passed", "approved"]);

function QueueAccount({ item, accounts, disabled, onChange }) {
  const active = accounts.filter((account) => account.status === "active");
  const selected = accounts.find((account) => account.id === item.xAccountId);
  if (!editableStatuses.has(item.status)) return <span>{selected ? "@" + selected.username : "—"}</span>;
  return <select className="account-select" aria-label="Аккаунт X для поста" value={item.xAccountId || ""} disabled={disabled} onChange={(event) => onChange(item.id, event.target.value)}>
    <option value="">Выбрать аккаунт X</option>
    {item.xAccountId && !active.some((account) => account.id === item.xAccountId) ?
      <option value={item.xAccountId}> {selected ? "@" + selected.username + " · требуется переподключение" : "Аккаунт недоступен"}</option> : null}
    {active.map((account) => <option key={account.id} value={account.id}>@{account.username}</option>)}
  </select>;
}

function QueueItemActions({ item, runningAction, settings, accounts, onDryRun, onQueueAction, onPublish, onReconcile }) {
  if (item.status === "publish_unknown") {
    return <div className="queue-item-actions">
      <p className="action-note">Проверьте аккаунт X перед повторной отправкой.</p>
      <button className="row-button" type="button" disabled={Boolean(runningAction)} onClick={() => onReconcile(item)}>Сверить публикацию</button>
    </div>;
  }
  if (item.status === "publishing") return <span role="status">Отправляется…</span>;
  if (!editableStatuses.has(item.status)) return <span>Работа завершена</span>;

  const isApproved = item.status === "approved";
  const hasAccount = accounts.some((account) => account.id === item.xAccountId && account.status === "active");
  const reason = !isApproved ? "" : settings?.dryRun || !settings?.postingEnabled ? "Публикация отключена в настройках."
    : !hasAccount ? "Выберите подключённый аккаунт X." : "";
  const mainAction = isApproved ? ["Опубликовать", Send, () => onPublish(item)]
    : item.status === "dry_run_passed" ? ["Согласовать", Check, () => onQueueAction(item.id, "approve")]
    : ["Пробный запуск", Play, () => onDryRun(item.id)];
  const [label, Icon, action] = mainAction;

  return <div className="queue-item-actions">
    <button className="primary-button" type="button" disabled={Boolean(runningAction || reason)} onClick={action}><Icon size={16} aria-hidden="true" />{label}</button>
    {reason ? <p className="action-note">{reason}</p> : null}
    {item.status === "blocked" ? <p className="action-note">Текст требует проверки. Результат пробного запуска будет в деталях поста.</p> : null}
    <details className="queue-secondary">
      <summary>Другие действия</summary>
      <div className="row-actions">
        <button className="row-button" type="button" disabled={Boolean(runningAction)} onClick={() => onQueueAction(item.id, "skip")}>Пропустить</button>
        <button className="row-button warning" type="button" disabled={Boolean(runningAction)} onClick={() => onQueueAction(item.id, "reject")}>Отклонить</button>
      </div>
    </details>
  </div>;
}

function QueueDetails({ item, runs }) {
  const history = runs.filter((run) => run.queueItemId === item.id).slice(0, 5);
  return <details className="queue-card-details">
    <summary>Детали поста</summary>
    <dl>
      <div><dt>ID</dt><dd>{item.id}</dd></div>
      <div><dt>Длина в X</dt><dd>{item.textLength ?? "—"} / 280</dd></div>
      <div><dt>Качество</dt><dd>{item.qualityScore ?? "—"}</dd></div>
      <div><dt>Риск</dt><dd>{riskLabels[item.risk] || "—"}</dd></div>
      <div><dt>Следующий шаг</dt><dd>{ctaLabels[item.ctaType] || "—"}</dd></div>
      <div><dt>UTM</dt><dd>{item.utmUrl ? <a className="utm-link" href={item.utmUrl} target="_blank" rel="noreferrer">Открыть ссылку с меткой</a> : "—"}</dd></div>
      <div><dt>Источник</dt><dd>{item.source || "—"}</dd></div>
      {history.length ? <div><dt>История запусков</dt><dd><ul>{history.map((run) => <li key={run.id}>{statusLabels[run.status] || run.status}{run.message ? " · " + run.message : ""}</li>)}</ul></dd></div> : null}
    </dl>
  </details>;
}

function ConfirmDialog({ title, children, controls, busy, onClose }) {
  const dialog = useRef(null);
  const cancel = useRef(null);
  useLayoutEffect(() => {
    const node = dialog.current;
    const trigger = document.activeElement;
    node.showModal();
    cancel.current?.focus();
    return () => {
      node.close();
      requestAnimationFrame(() => {
        if (trigger?.isConnected && !trigger.disabled) trigger.focus();
        else document.getElementById("queue")?.focus();
      });
    };
  }, []);

  return <dialog ref={dialog} className="confirm-dialog" aria-labelledby="confirm-title" onCancel={(event) => {
    event.preventDefault();
    if (!busy) onClose();
  }}>
    <h2 id="confirm-title">{title}</h2>
    {children}
    <div className="confirm-actions">
      <button ref={cancel} type="button" className="ghost-button" disabled={busy} onClick={onClose}>Отмена</button>
      {controls}
    </div>
  </dialog>;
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
  return { view: "dashboard", sessionNumber: null, section: window.location.hash === "#queue" ? "queue" : null };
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
  const [statusFilter, setStatusFilter] = useState("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [runningAction, setRunningAction] = useState("");
  const publishRequestLock = useRef(false);
  const [route, setRoute] = useState(routeFromLocation);
  const [confirmation, setConfirmation] = useState(null);
  const [notice, setNotice] = useState("");
  const studioDrafts = useRef(new Map());
  const refreshRequest = useRef(0);
  const [now, setNow] = useState(() => Date.now());
  const [accounts, setAccounts] = useState([]);
  const view = route.view;

  const refresh = useCallback(async () => {
    const request = ++refreshRequest.current;
    const results = await Promise.allSettled([
      getHealth(),
      getSettings(),
      getQueue(),
      getRuns(),
      getXAccounts()
    ]);

    if (request !== refreshRequest.current) return;
    const [healthData, settingsData, queueData, runsData, accountsData] = results;
    if (healthData.status === "fulfilled") setHealth(healthData.value);
    if (settingsData.status === "fulfilled") setSettings(settingsData.value);
    if (queueData.status === "fulfilled") setQueue(queueData.value.items || []);
    if (runsData.status === "fulfilled") setRuns(runsData.value.items || []);
    if (accountsData.status === "fulfilled") setAccounts(accountsData.value || []);
    const labels = ["бэкенд", "настройки", "очередь", "история запусков", "аккаунты X"];
    const unavailable = labels.filter((_, index) => results[index].status === "rejected");
    if (unavailable.length) throw new Error(`Не удалось обновить данные: ${unavailable.join(", ")}.`);
  }, []);

  useEffect(() => {
    refresh()
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false));
  }, [refresh]);

  useEffect(() => {
    if (view === "dashboard" && route.section === "queue") {
      const heading = document.getElementById("queue");
      heading?.scrollIntoView({ block: "start" });
      heading?.focus({ preventScroll: true });
    } else {
      window.scrollTo({ top: 0 });
    }
  }, [route, view]);

  useEffect(() => {
    if (view !== "dashboard" || route.section) return undefined;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [route.section, view]);

  useEffect(() => {
    const syncRoute = () => setRoute(routeFromLocation());
    window.addEventListener("popstate", syncRoute);
    window.addEventListener("hashchange", syncRoute);
    return () => {
      window.removeEventListener("popstate", syncRoute);
      window.removeEventListener("hashchange", syncRoute);
    };
  }, []);

  function navigate(path) {
    if (path !== window.location.pathname + window.location.hash) window.history.pushState(null, "", path);
    setRoute(routeFromLocation());
  }

  function showQueue() { navigate("/#queue"); }
  function openStudio(sessionNumber = null) { navigate(sessionNumber ? "/ai-studio/s/" + sessionNumber : "/ai-studio"); }
  function openDashboard() { navigate("/"); }
  function openTrendRadar() { navigate("/trend-radar"); }

  const filteredQueue = useMemo(() => {
    const normalized = query.trim().toLowerCase();
    return queue.filter((item) => {
      const matchesPillar = pillarFilter === "all" || item.pillar === pillarFilter;
      const matchesQuery = !normalized || item.text.toLowerCase().includes(normalized) || item.id.includes(normalized);
      return matchesPillar && matchesQuery && (statusFilter === "all" || item.status === statusFilter);
    });
  }, [queue, query, pillarFilter, statusFilter]);

  const queueMix = useMemo(() => buildQueueMix(queue), [queue]);
  const runChart = useMemo(() => buildRunChart(runs), [runs]);
  const blockedCount = queue.filter((item) => item.status === "blocked").length;
  const latestRun = runs[0];
  const nextPublishTiming = publishTiming(settings, now);
  const hasPublishing = queue.some((item) => item.status === "publishing");
  const needsAttention = queue.filter((item) => editableStatuses.has(item.status) || item.status === "publish_unknown");
  const needsReconciliation = queue.filter((item) => item.status === "publish_unknown").length;
  const emptyQueue = queue.length ? "По текущим фильтрам постов нет." : "В очереди пока нет постов.";

  useEffect(() => {
    if (!hasPublishing) return undefined;
    const timer = window.setInterval(() => refresh().catch((err) => setError(err.message)), 2500);
    return () => window.clearInterval(timer);
  }, [hasPublishing, refresh]);

  async function handleDryRun(itemId) {
    setRunningAction(`dry-${itemId}`);
    setError("");
    setNotice("");
    try {
      const result = await startDryRun(itemId);
      setNotice(result.status === "completed" ? "Проверка пройдена. Пост можно согласовать." : "Проверка не пройдена. Причина указана в деталях поста.");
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

  async function confirmPublish(outcome) {
    if (!confirmation || publishRequestLock.current) return;
    const { kind, item } = confirmation;
    publishRequestLock.current = true;
    setRunningAction(kind + "-" + item.id);
    setError("");
    setNotice("");
    try {
      if (kind === "publish") {
        await startPublish(item.id, true, item.updatedAt);
        setNotice("Публикация запущена.");
      } else if (kind === "reconcile") {
        await reconcilePublish(item.id, outcome);
        setNotice("Итог сверки сохранён.");
      } else {
        await disconnectXAccount(item.id);
        setNotice("Аккаунт отключён.");
      }
      setConfirmation(null);
      await refresh();
    } catch (err) {
      setError(err.message);
      setConfirmation(null);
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
          <button type="button" aria-label="Обзор" aria-current={view === "dashboard" && !route.section ? "page" : undefined} className={view === "dashboard" && !route.section ? "active" : ""} onClick={openDashboard}>
            <BarChart3 size={18} aria-hidden="true" />
            Обзор
          </button>
          <button type="button" aria-label="AI Studio" aria-current={view === "studio" ? "page" : undefined} className={view === "studio" ? "active" : ""} onClick={() => openStudio()}>
            <Sparkles size={18} aria-hidden="true" />
            AI Studio
          </button>
          <button type="button" aria-label="Радар AI-возможностей" aria-current={view === "trend" ? "page" : undefined} className={view === "trend" ? "active" : ""} onClick={openTrendRadar}>
            <RadioTower size={18} aria-hidden="true" />
            Радар
          </button>
          <button type="button" aria-label="Очередь" aria-current={route.section === "queue" ? "page" : undefined} className={route.section === "queue" ? "active" : ""} onClick={showQueue}>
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
          <section className="content"><AiStudio key={`ai-studio-${identityKey}-${route.sessionNumber ?? "new"}`} drafts={studioDrafts} sessionNumber={route.sessionNumber} onNavigateSession={openStudio} onNavigateTrendRadar={openTrendRadar} onDraftCreated={() => { setQuery(""); setPillarFilter("all"); setStatusFilter("all"); showQueue(); refresh().catch((err) => setError(err.message)); }} /></section>
      ) : view === "trend" ? (
        <section className="content"><TrendRadar /></section>
      ) : (
      <section className="content" id="overview">
        <header className="topbar">
          <h1>{route.section === "queue" ? "Очередь публикаций" : "Обзор"}</h1>
          <button type="button" className="ghost-button" onClick={() => { setError(""); refresh().catch((err) => setError(err.message)); }}>
            <RefreshCw size={16} aria-hidden="true" /> Обновить данные
          </button>
        </header>
        {error ? <section className="state-banner error" role="alert"><AlertTriangle size={18} aria-hidden="true" />{error}</section> : null}
        {notice ? <p className="state-banner" role="status">{notice}</p> : null}
        {loading ? <p className="state-banner" role="status">Загружаю данные…</p> : null}

        {!route.section ? <>
        <section className="overview-readiness" aria-label="Готовность сервисов">
          <span><i data-ready={Boolean(health?.status === "ok")} /> Бэкенд · {health?.status === "ok" ? "Доступен" : loading ? "Проверяю" : "Недоступен"}</span>
          <span><i data-ready={accounts.some((account) => account.status === "active")} /> X · {accounts.some((account) => account.status === "active") ? "Аккаунт готов" : "Требуется подключение"}</span>
        </section>
        <section className="panel attention-panel">
          <div>
            <h2>Требует внимания</h2>
            <p>{needsAttention.length ? "Постов к проверке и публикации: " + needsAttention.length : "Новых задач для очереди нет."}</p>
            {needsReconciliation ? <p>Требуется сверка с X: {needsReconciliation}</p> : null}
          </div>
          <button type="button" className="primary-button" onClick={needsAttention.length ? showQueue : () => openStudio()}>
            {needsAttention.length ? "Открыть очередь" : "Новая сессия"}
          </button>
        </section>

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
              <h2 id="x-accounts-title">Аккаунты X</h2>
            </div>
            <button className="primary-button" type="button" disabled={!settings?.xOAuthConfigured} onClick={connectXAccount}>Подключить аккаунт</button>
          </div>
          {settings && !settings.xOAuthConfigured ? <p className="action-note">Серверная настройка OAuth X ещё не завершена.</p> : null}
          {accounts.length ? (
            <div className="account-list">
              {accounts.map((account) => (
                <div className="account-row" key={account.id}>
                  <div><strong>@{account.username}</strong><span>{account.name}</span></div>
                  <span className={`badge ${account.status === "active" ? "success" : "warning"}`}>{account.status === "active" ? "Готов к публикации" : account.status === "disconnected" ? "Отключён" : "Требуется переподключение"}</span>
                  {account.status !== "disconnected" ? <button className="row-button warning" type="button" disabled={Boolean(runningAction)}
                    onClick={() => setConfirmation({ kind: "disconnect", item: account })}>Отключить</button> : null}
                </div>
              ))}
            </div>
          ) : <div className="empty-state">Подключите аккаунт X, чтобы назначать его постам.</div>}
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
                    <Bar dataKey="count" name="Запуски" fill="#4657bd" radius={[6, 6, 0, 0]} isAnimationActive={false} />
                  </BarChart>
                </ResponsiveContainer>
              ) : (
                <div className="empty-state">Запусков пока нет. Запустите пробный запуск из очереди.</div>
              )}
            </div>
            {runChart.length ? <ul className="numeric-legend">{runChart.map((entry) => <li key={entry.status}>{entry.status} <strong>{entry.count}</strong></li>)}</ul> : null}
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
                      <Pie data={queueMix} dataKey="value" nameKey="name" innerRadius={54} outerRadius={78} paddingAngle={4} isAnimationActive={false}>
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
                        {entry.name} <strong>{entry.value}</strong>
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
              <span>OAuth X <strong>{settings?.xOAuthConfigured ? "Настроен" : "Требуется настройка"}</strong></span>
              <span>Аккаунты X <strong>{accounts.length}</strong></span>
              <span>Мин. интервал: <strong>{settings?.minPostIntervalMinutes ?? "-"} мин</strong></span>
              <div className="publish-timing">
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

        </> : <section className="panel queue-panel" id="queue" tabIndex={-1} aria-label="Очередь">
          <div className="queue-filters">
            <label>Поиск по постам
              <span className="search-box"><Search size={17} aria-hidden="true" />
                <input type="search" value={query} onChange={(event) => setQuery(event.target.value)} />
              </span>
            </label>
            <label>Рубрика
              <select value={pillarFilter} onChange={(event) => setPillarFilter(event.target.value)}>
                <option value="all">Все рубрики</option>
                {Object.entries(pillarLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            <label>Статус
              <select value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)}>
                <option value="all">Все статусы</option>
                {[...new Set(queue.map((item) => item.status))].map((value) => <option key={value} value={value}>{statusLabels[value] || value}</option>)}
              </select>
            </label>
          </div>
          <div className="queue-list" aria-busy={loading}>
            {filteredQueue.length ? <div className="queue-columns" aria-hidden="true"><span>Пост</span><span>Статус</span><span>Аккаунт</span><span>Действие</span></div> : null}
            {filteredQueue.map((item) => <article className="queue-row" key={item.id}>
              <div className="queue-post">
                <small>{pillarLabels[item.pillar] || "Без рубрики"}</small>
                <p>{item.text}</p>
                <QueueDetails item={item} runs={runs} />
              </div>
              <div><StatusBadge status={item.status} /></div>
              <div><QueueAccount item={item} accounts={accounts} disabled={Boolean(runningAction)} onChange={handleAccountAssignment} /></div>
              <QueueItemActions item={item} runningAction={runningAction} accounts={accounts} settings={settings}
                onDryRun={handleDryRun} onQueueAction={handleQueueAction}
                onPublish={(item) => setConfirmation({ kind: "publish", item })}
                onReconcile={(item) => setConfirmation({ kind: "reconcile", item })} />
            </article>)}
            {!filteredQueue.length && !loading && !error ? <p className="empty-state">{emptyQueue}</p> : null}
          </div>
        </section>}

      </section>
      )}
      {confirmation ? <ConfirmDialog
        title={confirmation.kind === "publish" ? "Подтвердить публикацию" : confirmation.kind === "reconcile" ? "Сверить публикацию" : "Отключить аккаунт X"}
        busy={Boolean(runningAction)} onClose={() => setConfirmation(null)}
        controls={confirmation.kind === "reconcile" ? <>
          <button type="button" className="ghost-button" disabled={Boolean(runningAction)} onClick={() => confirmPublish("not_posted")}>Поста в X нет</button>
          <button type="button" className="primary-button" disabled={Boolean(runningAction)} onClick={() => confirmPublish("posted")}>Пост опубликован</button>
        </> : <button type="button" className="primary-button" disabled={Boolean(runningAction)} onClick={() => confirmPublish()}>
          {runningAction ? "Отправляю…" : confirmation.kind === "publish" ? "Опубликовать в X" : "Отключить аккаунт"}
        </button>}
      >
        {confirmation.kind === "disconnect" ? <p>Аккаунт @{confirmation.item.username} станет недоступен для назначенных постов. Чтобы опубликовать их, переподключите аккаунт или выберите другой.</p> : <>
          <p>Аккаунт {accounts.find((account) => account.id === confirmation.item.xAccountId)?.username
            ? "@" + accounts.find((account) => account.id === confirmation.item.xAccountId).username : "X"}</p>
          <blockquote>{confirmation.item.text}</blockquote>
          {confirmation.kind === "reconcile" ? <p>Проверьте, появился ли именно этот пост в X. При выборе «Поста в X нет» запись вернётся к согласованным и снова будет доступна для плановой отправки.</p> : null}
        </>}
      </ConfirmDialog> : null}
    </main>
  );
}

function App() {
  const [session, setSession] = useState(null);

  const [sessionError, setSessionError] = useState("");
  const [sessionRequest, setSessionRequest] = useState(0);

  useEffect(() => {
    let active = true;
    setSessionError("");
    setUnauthorizedHandler(() => {
      if (active) {
        setSessionError("");
        setSession({ authenticated: false, passwordAccepted: false });
      }
    });
    getAuthSession().then((nextSession) => {
      if (!active) return;
      if (typeof nextSession?.passwordAccepted !== "boolean" || typeof nextSession?.authenticated !== "boolean") {
        setSessionError("Сервис авторизации временно недоступен.");
      } else {
        setSession(nextSession);
      }
    }).catch((err) => {
      if (active && err.name !== "AuthenticationError") setSessionError("Сервис авторизации временно недоступен.");
    });
    return () => {
      active = false;
      setUnauthorizedHandler(null);
    };
  }, [sessionRequest]);

  if (sessionError) {
    return <main className="login-page"><section className="login-card" aria-labelledby="login-error-title">
      <h1 id="login-error-title">Сервис авторизации недоступен</h1><p role="alert">{sessionError}</p>
      <button className="primary-button" type="button" onClick={() => setSessionRequest((attempt) => attempt + 1)}>Повторить</button>
    </section></main>;
  }
  if (session === null) {
    return <main className="login-page"><div className="state-banner" role="status">Проверяю сессию…</div></main>;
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
