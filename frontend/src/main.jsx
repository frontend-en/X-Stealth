import React, { useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity, ArrowRight, Check, ChevronRight, CircleDot,
  ClipboardList, Layers3, LayoutDashboard, LogOut, Plus, Radar, RefreshCw,
  Search, Send, Settings2, ShieldCheck, Sparkles
} from "lucide-react";
import {
  approveQueueItem, connectXAccount, disconnectXAccount, getAuthSession, getHealth, getQueue,
  getRuns, getSettings, getXAccounts, loginWithPassword, logout, reconcilePublish, rejectQueueItem, setUnauthorizedHandler,
  skipQueueItem, startDryRun, startPublish, startXLogin, updateQueueItem
} from "./api/client";
import AiStudio from "./components/AiStudio";
import { ThemeProvider, ThemeToggle } from "./components/ThemeProvider";
import TrendRadar from "./components/TrendRadar";
import { Badge, Brand, Button, dateTime, Dialog, EmptyState, Loading, Notice, PageHeader, PanelHeader, SignalArtwork, statusLabel } from "./components/ui";
import "@fontsource-variable/manrope";
import "./styles.css";

const sections = [
  { id: "overview", href: "/", label: "Обзор", icon: LayoutDashboard },
  { id: "queue", href: "/#queue", label: "Очередь", icon: Layers3 },
  { id: "studio", href: "/ai-studio", label: "AI Studio", icon: Sparkles },
  { id: "radar", href: "/trend-radar", label: "Радар", icon: Radar },
  { id: "settings", href: "/#settings", label: "Настройки", icon: Settings2 },
];

const pillars = { cases: "Кейсы", errors: "Ошибки", breakdowns: "Разборы", mini_guides: "Мини-гайды", personal_experience: "Личный опыт" };
const ctas = { checklist: "Чек-лист", audit: "Аудит", consultation: "Консультация", template: "Шаблон", case_study: "Кейс", newsletter: "Рассылка", none: "Без призыва" };
const risks = { low: "Низкий", medium: "Средний", high: "Высокий" };
const editableStatuses = new Set(["draft", "queued", "blocked", "failed", "dry_run_completed", "dry_run_passed", "approved"]);
const queueActions = { dry: startDryRun, approve: approveQueueItem, skip: skipQueueItem, reject: rejectQueueItem };

function readRoute() {
  const { pathname, hash } = window.location;
  const studio = pathname.match(/^\/ai-studio(?:\/s\/(\d+))?\/?$/);
  if (studio) return { page: "studio", session: studio[1] ? Number(studio[1]) : null };
  if (/^\/trend-radar\/?$/.test(pathname)) return { page: "radar" };
  return { page: hash === "#queue" ? "queue" : hash === "#settings" ? "settings" : "overview" };
}

function useRoute() {
  const [route, setRoute] = useState(readRoute);
  useEffect(() => {
    const sync = () => setRoute(readRoute());
    window.addEventListener("popstate", sync);
    window.addEventListener("hashchange", sync);
    return () => {
      window.removeEventListener("popstate", sync);
      window.removeEventListener("hashchange", sync);
    };
  }, []);
  function navigate(href) {
    if (href === window.location.pathname + window.location.hash) return;
    window.history.pushState(null, "", href);
    setRoute(readRoute());
  }
  return [route, navigate];
}

function RouteLink({ href, navigate, children, ...props }) {
  return <a href={href} {...props} onClick={(event) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(href);
  }}>{children}</a>;
}

function Workspace({ route, navigate, health, user, onLogout, children }) {
  const current = sections.find((item) => item.id === route.page);
  useEffect(() => {
    window.scrollTo(0, 0);
    document.getElementById("page-content")?.focus({ preventScroll: true });
  }, [route.page]);

  const accountLabel = user?.username ? `@${user.username}` : "Оператор";
  const initial = (user?.name || user?.username || "X").trim().charAt(0).toUpperCase();
  return <div className="workspace">
    <a className="skip-link" href="#page-content" onClick={(event) => {
      event.preventDefault();
      document.getElementById("page-content")?.focus();
    }}>К содержанию</a>
    <aside className="navigation">
      <RouteLink className="brand-link" href="/" navigate={navigate}><Brand /></RouteLink>
      <nav aria-label="Основная навигация">
        {sections.map(({ id, href, label, icon: Icon }) => <RouteLink key={id} href={href} navigate={navigate} aria-current={route.page === id ? "page" : undefined}>
          <Icon size={20} aria-hidden="true" /><span>{label}</span>
        </RouteLink>)}
      </nav>
      <div className="navigation-footer"><span className="avatar" aria-hidden="true">{initial}</span>
        <strong title={accountLabel}>{accountLabel}</strong>
        <button type="button" className="button button-icon" onClick={onLogout} aria-label="Выйти"><LogOut size={18} aria-hidden="true" /></button>
      </div>
    </aside>
    <div className="workspace-body">
      <header className="topbar">
        <div className="breadcrumb"><span>Рабочее пространство</span><ChevronRight size={15} aria-hidden="true" /><strong>{current.label}</strong></div>
        <div className="mobile-brand"><Brand /></div>
        <div className="topbar-actions">
          <Badge tone={health?.status === "ok" ? "positive" : health === null ? "neutral" : "warning"}>
            {health?.status === "ok" ? "Бэкенд доступен" : health === null ? "Проверка бэкенда" : "Бэкенд недоступен"}
          </Badge>
          <ThemeToggle />
          <button type="button" className="button button-icon mobile-logout" onClick={onLogout} aria-label="Выйти"><LogOut size={18} aria-hidden="true" /></button>
        </div>
      </header>
      <main id="page-content" tabIndex={-1} className={`page page-${route.page}`}>{children}</main>
    </div>
  </div>;
}

function RunHistory({ runs }) {
  return runs.length ? <ul className="activity-list">
    {runs.slice(0, 6).map((run) => <li key={run.id}>
      <span className="activity-icon"><Activity size={17} aria-hidden="true" /></span>
      <span><strong>{run.mode === "publish" ? "Публикация" : "Пробный запуск"}</strong><small>{dateTime(run.startedAt)}</small></span>
      <Badge status={run.status} />
    </li>)}
  </ul> : <EmptyState icon={Activity} title="Запусков пока нет">История появится после первой проверки поста.</EmptyState>;
}

function Overview({ queue, runs, settings, accounts, navigate, loading, failures }) {
  const working = queue.filter((item) => !["posted", "rejected", "skipped"].includes(item.status));
  const approved = working.filter((item) => item.status === "approved").length;
  const review = working.filter((item) => item.status === "dry_run_passed").length;
  const blocked = working.filter((item) => ["blocked", "publish_unknown", "failed"].includes(item.status)).length;
  const posted = queue.filter((item) => item.status === "posted").length;
  const ready = accounts.filter((item) => item.status === "active").length;
  const queueKnown = !loading && !failures.includes("очередь");
  const accountKnown = !loading && !failures.includes("аккаунты X");
  const mode = settings?.postingEnabled && !settings.dryRun ? "Публикация включена" : settings?.dryRun ? "Режим проверки" : "Публикация отключена";
  const metrics = [
    { icon: Layers3, label: "В работе", value: working.length, suffix: "постов в очереди", tone: "accent" },
    { icon: ClipboardList, label: "На согласовании", value: review, suffix: "прошли проверку", tone: "blue" },
    { icon: Check, label: "Готовы к публикации", value: approved, suffix: "согласовано", tone: "green" },
    { icon: Send, label: "Опубликовано", value: posted, suffix: "в загруженной очереди", tone: "amber" },
  ];
  const distribution = [
    { label: "Подготовка", count: working.length - approved - review - blocked, tone: "accent" },
    { label: "На согласовании", count: review, tone: "blue" },
    { label: "Готовы", count: approved, tone: "green" },
    { label: "Требуют внимания", count: blocked, tone: "amber" },
  ];

  return <>
    <PageHeader title="Обзор" description="Очередь публикаций и состояние рабочего пространства."
      actions={<RouteLink href="/ai-studio" navigate={navigate} className="button button-primary"><Plus size={17} aria-hidden="true" /> Новая сессия</RouteLink>} />
    <section className="overview-hero" aria-label="Следующий шаг">
      <SignalArtwork />
      <div className="hero-copy">
        <span className="hero-status"><CircleDot size={15} aria-hidden="true" />{settings ? mode : "Режим публикации уточняется"}</span>
        <h2>{queueKnown && working.length ? "Очередь публикаций" : "Подготовка контента"}</h2>
        <p>{!queueKnown ? "Откройте очередь или начните новую задачу в AI Studio."
          : working.length ? `В работе — ${working.length}. На согласовании — ${review}. Готовы к публикации — ${approved}.`
          : "Создайте черновик в AI Studio или найдите тему для поста в Радаре."}</p>
        <RouteLink href={working.length || !queueKnown ? "/#queue" : "/ai-studio"} navigate={navigate} className="button button-inverse">
          {working.length || !queueKnown ? "Открыть очередь" : "Открыть AI Studio"} <ArrowRight size={17} aria-hidden="true" />
        </RouteLink>
      </div>
    </section>
    <section className="metric-grid" aria-label="Показатели очереди">
      {metrics.map(({ icon: Icon, label, value, suffix, tone }) => <article className="metric-card" key={label}>
        <span className={`icon-tile tile-${tone}`}><Icon size={19} aria-hidden="true" /></span>
        <p>{label}</p><strong>{queueKnown ? new Intl.NumberFormat("ru-RU").format(value) : "—"}</strong><small>{suffix}</small>
      </article>)}
    </section>
    <div className="overview-grid">
      <section className="panel">
        <PanelHeader title="Состояние очереди" description="Посты, которые ещё в работе">
          <RouteLink href="/#queue" navigate={navigate} className="button button-quiet">Очередь <ArrowRight size={16} aria-hidden="true" /></RouteLink>
        </PanelHeader>
        {queueKnown ? <ul className="distribution">
          {distribution.map(({ label, count, tone }) => <li key={label}>
            <div><span>{label}</span><strong>{count}</strong></div>
            <span className="distribution-track" aria-hidden="true"><i className={`bar-${tone}`} style={{ width: `${working.length ? count / working.length * 100 : 0}%` }} /></span>
          </li>)}
        </ul> : <EmptyState title="Очередь пока недоступна" />}
      </section>
      <section className="panel">
        <PanelHeader title="Последние запуски" description="Проверки и публикации" />
        {failures.includes("запуски") && !runs.length ? <EmptyState title="История пока недоступна" /> : <RunHistory runs={runs} />}
      </section>
    </div>
    <section className="panel readiness-panel">
      <span className="icon-tile tile-accent"><ShieldCheck size={21} aria-hidden="true" /></span>
      <div><h2>Подключение к X</h2><p>{!accountKnown ? "Состояние уточняется" : ready ? `Активных аккаунтов — ${ready}` : "Нужен аккаунт для публикаций"}</p></div>
      <RouteLink href="/#settings" navigate={navigate} className="button button-secondary">Настройки <ChevronRight size={17} aria-hidden="true" /></RouteLink>
    </section>
  </>;
}

function QueueDetails({ item, runs }) {
  const attempts = runs.filter((run) => run.queueItemId === item.id).slice(0, 5);
  return <details className="queue-details">
    <summary>Детали поста</summary>
    <dl className="detail-grid">
      <div><dt>Идентификатор</dt><dd>{item.id}</dd></div><div><dt>Источник</dt><dd>{item.source || "—"}</dd></div>
      <div><dt>Длина в X</dt><dd>{item.textLength ?? "—"} / 280</dd></div>
      <div><dt>Качество</dt><dd>{item.qualityScore ?? "—"}</dd></div><div><dt>Риск</dt><dd>{risks[item.risk] || "—"}</dd></div>
      <div><dt>Призыв к действию</dt><dd>{ctas[item.ctaType] || "—"}</dd></div>
      <div><dt>UTM</dt><dd>{item.utmUrl ? <a href={item.utmUrl} target="_blank" rel="noreferrer">Открыть ссылку</a> : "—"}</dd></div>
    </dl>
    {attempts.length ? <ul className="activity-list">
      {attempts.map((run) => <li key={run.id}><span><strong>{statusLabel(run.status)}</strong>
        <small>{run.message || dateTime(run.startedAt)}</small></span></li>)}
    </ul> : null}
  </details>;
}

function QueuePage({ queue, runs, accounts, settings, busy, loading, failed, onReload, onAction, onAccount, onConfirm }) {
  const [query, setQuery] = useState("");
  const [pillar, setPillar] = useState("");
  const [status, setStatus] = useState("");
  const term = query.trim().toLocaleLowerCase("ru");
  const filtered = queue.filter((item) => (!pillar || item.pillar === pillar) && (!status || item.status === status)
    && (item.text.toLocaleLowerCase("ru").includes(term) || item.id.toLowerCase().includes(term)));
  const activeAccounts = accounts.filter((account) => account.status === "active");

  return <>
    <PageHeader title="Очередь публикаций" description="Проверьте черновик, согласуйте текст и выберите аккаунт X."
      actions={<Button icon={RefreshCw} onClick={onReload}>Обновить</Button>} />
    <section className="panel queue-panel">
      <div className="queue-filters">
        <div className="field"><label htmlFor="queue-search">Поиск по постам</label>
          <div className="search-input"><Search size={18} aria-hidden="true" /><input id="queue-search" value={query} onChange={(event) => setQuery(event.target.value)} type="search" placeholder="Текст или ID" /></div>
        </div>
        <div className="field"><label htmlFor="queue-pillar">Рубрика</label><select id="queue-pillar" value={pillar} onChange={(event) => setPillar(event.target.value)}>
          <option value="">Все рубрики</option>{Object.entries(pillars).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
        </select></div>
        <div className="field"><label htmlFor="queue-status">Статус</label><select id="queue-status" value={status} onChange={(event) => setStatus(event.target.value)}>
          <option value="">Все статусы</option>{[...new Set(queue.map((item) => item.status))].map((value) => <option key={value} value={value}>{statusLabel(value)}</option>)}
        </select></div>
      </div>
      {loading ? <Loading>Загружаю очередь…</Loading> : !filtered.length ? <EmptyState icon={Layers3}
        title={failed ? "Очередь недоступна" : queue.length ? "По фильтрам ничего не найдено" : "Очередь пока пуста"}>
        {failed ? "Обновите данные и попробуйте ещё раз." : queue.length ? "Измените запрос или сбросьте фильтры." : "Черновики из AI Studio появятся здесь."}
      </EmptyState> : <>
        <div className="queue-heading" aria-hidden="true"><span>Пост</span><span>Статус</span><span>Аккаунт X</span><span>Действие</span></div>
        {filtered.map((item) => {
          const editable = editableStatuses.has(item.status);
          const approved = item.status === "approved";
          const checked = item.status === "dry_run_passed";
          const account = accounts.find((entry) => entry.id === item.xAccountId);
          const accountReady = account?.status === "active";
          const ready = settings?.postingEnabled && !settings.dryRun;
          const reason = approved && (!ready ? "Публикация отключена." : !accountReady ? "Выберите активный аккаунт." : "");
          return <article className="queue-row" key={item.id} aria-label={`Пост ${item.id}`}>
            <div className="queue-post"><small>{pillars[item.pillar] || "Без рубрики"}{item.textLength ? ` · ${item.textLength} симв.` : ""}</small>
              <p>{item.text}</p><QueueDetails item={item} runs={runs} /></div>
            <div><Badge status={item.status} /></div>
            <div>{!editable ? <span className="quiet-text">{account?.username ? `@${account.username}` : "—"}</span> :
              <select aria-label={`Аккаунт X для поста ${item.id}`} value={item.xAccountId || ""} disabled={busy} onChange={(event) => onAccount(item, event.target.value)}>
                <option value="">Выбрать аккаунт</option>
                {item.xAccountId && !accountReady ? <option value={item.xAccountId}>{account?.username ? `@${account.username} · недоступен` : "Аккаунт недоступен"}</option> : null}
                {activeAccounts.map((entry) => <option value={entry.id} key={entry.id}>@{entry.username}</option>)}
              </select>}</div>
            <div className="queue-row-actions">
              {editable ? <>
                <Button variant={approved ? "primary" : "secondary"} disabled={busy || Boolean(reason)} icon={approved ? Send : checked ? Check : ShieldCheck}
                  onClick={() => approved ? onConfirm({ type: "publish", item, account }) : onAction(checked ? "approve" : "dry", item.id)}>
                  {approved ? "Опубликовать" : checked ? "Согласовать" : "Пробный запуск"}
                </Button>
                {reason ? <small>{reason}</small> : null}
                {item.status === "blocked" ? <small>Текст требует проверки. Результат пробного запуска будет в деталях поста.</small> : null}
                <details className="queue-more"><summary>Другие действия</summary><div>
                  <Button variant="quiet" disabled={busy} onClick={() => onAction("skip", item.id)}>Пропустить</Button>
                  <Button variant="quiet" disabled={busy} onClick={() => onAction("reject", item.id)}>Отклонить</Button>
                </div></details>
              </> : item.status === "publish_unknown" ? <>
                <small>Проверьте результат в X.</small>
                <Button disabled={busy} onClick={() => onConfirm({ type: "reconcile", item, account })}>Сверить публикацию</Button>
              </> : item.status === "publishing" ? <span role="status">Отправляется…</span> : null}
            </div>
          </article>;
        })}
      </>}
    </section>
  </>;
}

function PublishTiming({ settings }) {
  const [now, setNow] = useState(() => Date.now());
  const availableAt = Date.parse(settings?.nextPublishAllowedAt);
  const duration = settings?.minPostIntervalMinutes * 60_000;
  const waiting = settings?.postingEnabled && !settings.dryRun && availableAt > now;
  useEffect(() => {
    if (!waiting) return undefined;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [waiting]);
  if (!settings) return "—";
  if (!settings.postingEnabled || settings.dryRun) return "Отключена";
  if (!waiting) return "Доступна";
  const total = Math.ceil((availableAt - now) / 1000);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor(total / 60) % 60;
  const seconds = total % 60;
  const remaining = [hours ? `${hours} ч` : "", hours || minutes ? `${minutes} мин` : "", `${seconds} с`].filter(Boolean).join(" ");
  return <div className="publish-timing">
    <span>Осталось {remaining}</span>
    {duration > 0 ? <progress aria-label="Интервал до следующей публикации"
      value={Math.max(0, duration - (availableAt - now))} max={duration} /> : null}
    <small>Доступна {dateTime(settings.nextPublishAllowedAt)}</small>
  </div>;
}

function SettingsPage({ settings, health, accounts, queue, busy, loading, accountsFailed, onReload, onConfirm }) {
  return <>
    <PageHeader title="Настройки" description="Аккаунты X, режим публикации и готовность системы."
      actions={<Button icon={RefreshCw} onClick={onReload}>Обновить</Button>} />
    <div className="settings-grid">
      <section className="panel">
        <PanelHeader title="Аккаунты X" description="Аккаунты, которые можно назначить постам">
          <Button variant="primary" icon={Plus} disabled={!settings?.xOAuthConfigured || busy} onClick={connectXAccount}>Подключить</Button>
        </PanelHeader>
        {settings && !settings.xOAuthConfigured ? <Notice tone="warning">Подключение недоступно, пока на сервере не настроен OAuth X.</Notice> : null}
        {loading ? <Loading>Загружаю аккаунты…</Loading> : accounts.length ? <ul className="accounts-list">
          {accounts.map((account) => <li key={account.id}>
            <span className="avatar" aria-hidden="true">{account.username?.[0]?.toUpperCase() || "X"}</span>
            <span className="account-name"><strong>@{account.username}</strong><small>{account.name}</small></span>
            <Badge status={account.status} />
            {account.status !== "disconnected" ? <Button variant="quiet" disabled={busy} onClick={() => onConfirm({
              type: "disconnect", account, assigned: queue.filter((item) => item.xAccountId === account.id && editableStatuses.has(item.status)).length,
            })}>Отключить</Button> : null}
          </li>)}
        </ul> : <EmptyState title={accountsFailed ? "Аккаунты недоступны" : "Аккаунтов пока нет"} />}
      </section>
      <section className="panel">
        <PanelHeader title="Состояние системы" />
        <dl className="settings-list">
          <div><dt>Бэкенд</dt><dd>{health?.status === "ok" ? "Доступен" : health === null ? "Проверяется" : "Недоступен"}</dd></div>
          <div><dt>Пробный режим</dt><dd>{settings ? settings.dryRun ? "Включён" : "Выключен" : "—"}</dd></div>
          <div><dt>Реальные публикации</dt><dd>{settings ? settings.postingEnabled && !settings.dryRun ? "Разрешены" : "Отключены" : "—"}</dd></div>
          <div><dt>Интервал публикаций</dt><dd>{settings?.minPostIntervalMinutes == null ? "—" : `${settings.minPostIntervalMinutes} мин`}</dd></div>
          <div><dt>Следующая публикация</dt><dd><PublishTiming settings={settings} /></dd></div>
        </dl>
      </section>
    </div>
  </>;
}

function Dashboard({ user, onLogout }) {
  const [route, navigate] = useRoute();
  const [data, setData] = useState({ health: null, settings: null, queue: [], runs: [], accounts: [] });
  const [loading, setLoading] = useState(true);
  const [failures, setFailures] = useState([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirmation, setConfirmation] = useState(null);
  const request = useRef(0);
  const actionLock = useRef(false);
  const studioDrafts = useRef(new Map());

  const refresh = useCallback(async () => {
    const id = ++request.current;
    const results = await Promise.allSettled([getHealth(), getSettings(), getQueue(), getRuns(), getXAccounts()]);
    if (id !== request.current) return;
    const [health, settings, queue, runs, accounts] = results;
    setData((previous) => ({
      health: health.status === "fulfilled" ? health.value : false,
      settings: settings.status === "fulfilled" ? settings.value : null,
      queue: queue.status === "fulfilled" ? queue.value.items || [] : previous.queue,
      runs: runs.status === "fulfilled" ? runs.value.items || [] : previous.runs,
      accounts: accounts.status === "fulfilled" ? accounts.value || [] : previous.accounts,
    }));
    const labels = ["бэкенд", "настройки", "очередь", "запуски", "аккаунты X"];
    setFailures(labels.filter((_, index) => results[index].status === "rejected"));
    setLoading(false);
  }, []);

  useEffect(() => { void refresh(); return () => { request.current += 1; }; }, [refresh]);
  useEffect(() => { setNotice(""); setError(""); setConfirmation(null); }, [route.page]);
  const hasPublishing = data.queue.some((item) => item.status === "publishing");
  useEffect(() => {
    if (!hasPublishing) return undefined;
    const timer = window.setInterval(refresh, 2500);
    return () => window.clearInterval(timer);
  }, [hasPublishing, refresh]);

  async function perform(operation, message) {
    if (actionLock.current) return;
    actionLock.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await operation();
      setConfirmation(null);
      setNotice(typeof message === "function" ? message(result) : message);
      await refresh();
    } catch (err) {
      setError(err.message || "Действие не выполнено.");
      if (err.status === 409) {
        setConfirmation(null);
        await refresh();
      }
    } finally {
      actionLock.current = false;
      setBusy(false);
    }
  }

  function confirm(outcome) {
    const { type, item, account } = confirmation;
    if (type === "publish") {
      return perform(() => startPublish(item.id, true, item.updatedAt), "Запрос на публикацию отправлен.");
    }
    if (type === "reconcile") {
      return perform(() => reconcilePublish(item.id, outcome), "Итог сверки сохранён.");
    }
    return perform(() => disconnectXAccount(account.id), "Аккаунт отключён.");
  }

  const { queue, accounts, runs, settings, health } = data;
  return <Workspace route={route} navigate={navigate} health={health} user={user} onLogout={onLogout}>
    {route.page !== "studio" && route.page !== "radar" ? <>
      {failures.length ? <Notice tone="warning">Не удалось обновить: {failures.join(", ")}. <Button variant="quiet" onClick={refresh}>Повторить</Button></Notice> : null}
      {error && !confirmation ? <Notice tone="danger">{error}</Notice> : null}
      {notice ? <Notice tone="positive">{notice}</Notice> : null}
    </> : null}
    {route.page === "overview" ? <Overview {...data} loading={loading} failures={failures} navigate={navigate} /> : null}
    {route.page === "queue" ? <QueuePage {...{ queue, accounts, runs, settings, loading, busy }} failed={failures.includes("очередь")} onReload={refresh}
      onAction={(action, id) => perform(() => queueActions[action](id), (result) => action !== "dry" ? "Статус поста обновлён."
        : result?.status === "completed" ? "Проверка пройдена. Пост можно согласовать."
        : "Проверка не пройдена. Причина указана в деталях поста.")}
      onAccount={(item, xAccountId) => perform(() => updateQueueItem(item.id, { xAccountId: xAccountId || null }), "Аккаунт поста обновлён.")}
      onConfirm={(value) => { setError(""); setConfirmation(value); }} /> : null}
    {route.page === "settings" ? <SettingsPage {...{ settings, health, accounts, queue, busy, loading }} accountsFailed={failures.includes("аккаунты X")}
      onReload={refresh} onConfirm={(value) => { setError(""); setConfirmation(value); }} /> : null}
    {route.page === "studio" ? <AiStudio key={route.session ?? "new"} drafts={studioDrafts} sessionNumber={route.session} onNavigateSession={(number) => navigate(number ? `/ai-studio/s/${number}` : "/ai-studio")}
      onNavigateTrendRadar={() => navigate("/trend-radar")} onDraftCreated={() => { navigate("/#queue"); void refresh(); }} /> : null}
    {route.page === "radar" ? <TrendRadar /> : null}
    {confirmation ? <Dialog title={confirmation.type === "publish" ? "Подтвердить публикацию"
      : confirmation.type === "reconcile" ? "Сверить публикацию" : "Отключить аккаунт X"} busy={busy}
      onClose={() => { setError(""); setConfirmation(null); }}
      footer={confirmation.type === "reconcile" ? <>
        <Button disabled={busy} onClick={() => confirm("not_posted")}>Поста в X нет</Button>
        <Button variant="primary" disabled={busy} onClick={() => confirm("posted")}>Пост опубликован</Button>
      </> : <Button variant={confirmation.type === "publish" ? "primary" : "danger"} disabled={busy} onClick={() => confirm()}>
        {busy ? "Выполняю…" : confirmation.type === "publish" ? "Опубликовать в X" : "Отключить аккаунт"}
      </Button>}>
      <p>Аккаунт <strong>{confirmation.account?.username ? `@${confirmation.account.username}` : "X"}</strong></p>
      {confirmation.item ? <blockquote>{confirmation.item.text}</blockquote> :
        <p>{confirmation.assigned ? `Назначенных постов в загруженной очереди — ${confirmation.assigned}. ` : ""}Чтобы публиковать назначенные посты, понадобится переподключить аккаунт или выбрать другой.</p>}
      {confirmation.type === "reconcile" ? <p>Проверьте, появился ли этот пост в X. Если поста нет, запись вернётся в согласованные и снова будет доступна для плановой отправки.</p> : null}
      {error ? <Notice tone="danger">{error}</Notice> : null}
    </Dialog> : null}
  </Workspace>;
}

function LoginLayout({ title, description, children }) {
  return <main className="login-page">
    <div className="login-cover"><Brand /><SignalArtwork /><p>Рабочее пространство<br />для публикаций в X</p></div>
    <section className="login-card" aria-labelledby="login-title">
      <div className="login-controls"><div className="login-brand"><Brand /></div><ThemeToggle /></div>
      <h1 id="login-title">{title}</h1>{description ? <p>{description}</p> : null}{children}
    </section>
  </main>;
}

function PasswordLogin({ onAccepted }) {
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    try { onAccepted(await loginWithPassword(password)); }
    catch (err) { setError(err.message || "Не удалось войти."); }
    finally { setBusy(false); }
  }
  return <LoginLayout title="Вход" description="Введите пароль рабочего пространства.">
    <form className="login-form" onSubmit={submit}>
      <div className="field"><label htmlFor="password">Пароль</label><input id="password" type="password" autoComplete="current-password"
        required value={password} disabled={busy} onChange={(event) => setPassword(event.target.value)} /></div>
      {error ? <Notice tone="danger">{error}</Notice> : null}
      <Button type="submit" variant="primary" icon={ArrowRight} disabled={busy}>{busy ? "Проверяю…" : "Продолжить"}</Button>
    </form>
  </LoginLayout>;
}

function App() {
  const [session, setSession] = useState(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    setUnauthorizedHandler(() => {
      if (active) { setError(""); setSession({ passwordAccepted: false, authenticated: false }); }
    });
    getAuthSession().then((value) => {
      if (!active) return;
      if (typeof value?.passwordAccepted !== "boolean" || typeof value?.authenticated !== "boolean") {
        setError("Сервер вернул неожиданный ответ.");
      } else setSession(value);
    }).catch((err) => {
      if (active && err.name !== "AuthenticationError") setError("Сервис авторизации временно недоступен.");
    });
    return () => { active = false; setUnauthorizedHandler(null); };
  }, [attempt]);

  if (error) return <LoginLayout title="Не удалось проверить сессию"><Notice tone="danger">{error}</Notice>
    <Button icon={RefreshCw} onClick={() => { setError(""); setAttempt((value) => value + 1); }}>Повторить</Button>
  </LoginLayout>;
  if (session === null) return <LoginLayout title="Вход"><Loading>Проверяю сессию…</Loading></LoginLayout>;
  if (!session.passwordAccepted) return <PasswordLogin onAccepted={setSession} />;
  if (!session.authenticated) {
    const callbackError = new URLSearchParams(window.location.search).get("oauth_error");
    return <LoginLayout title="Вход через X" description="Подтвердите личность. Аккаунт для публикаций можно подключить в настройках.">
      {callbackError ? <Notice tone="danger">{callbackError}</Notice> : null}
      <Button variant="primary" icon={ArrowRight} onClick={startXLogin}>Продолжить с X</Button>
    </LoginLayout>;
  }
  return <Dashboard key={session.user?.id || "operator"} user={session.user} onLogout={async () => {
    try { await logout(); } finally { setSession({ authenticated: false, passwordAccepted: false }); }
  }} />;
}

const root = globalThis.__xStealthRoot || createRoot(document.getElementById("root"));
globalThis.__xStealthRoot = root;
root.render(<ThemeProvider><App /></ThemeProvider>);
