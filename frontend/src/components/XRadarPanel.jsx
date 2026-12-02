import React, { useEffect, useRef, useState } from "react";
import { ArrowUpRight, RefreshCw, Search } from "lucide-react";
import { getXRadarFeed, getXRadarLocations, refreshXRadarFeed } from "../api/client";
import { Button, Notice, PanelHeader } from "./ui";

const sources = {
  news: "Новости X", trends: "Тренды региона", watch: "Ключевой запрос",
  search: "Поиск постов", stream: "Поток постов", powerstream: "Powerstream", activity_news: "Новый сюжет", activity_trend: "Новый тренд",
};
const tabs = { topics: "Темы", posts: "Посты", events: "События" };
const numbers = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 });
const dollars = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "USD", maximumFractionDigits: 3 });
const times = new Intl.DateTimeFormat("ru-RU", { dateStyle: "short", timeStyle: "short" });

function SignalRow({ signal, onResearch }) {
  const timestamp = signal.publishedAt || signal.observedAt;
  const hasVolume = signal.recentPosts != null;
  const hasReactions = signal.reactions != null;
  return <li className="x-radar-signal">
    <div className="x-radar-signal-meta">
      <span>{sources[signal.source]}{signal.location ? ` · ${signal.location}` : ""}</span>
      {timestamp ? <time dateTime={timestamp}>{times.format(new Date(timestamp))}</time> : null}
    </div>
    <strong>{signal.title}</strong>
    {signal.summary ? <p>{signal.summary}</p> : null}
    <div className="x-radar-signal-meta">
      {hasVolume ? <span><b>{numbers.format(signal.recentPosts)}</b> за 15 мин · ранее {numbers.format(signal.previousPosts)}</span> : null}
      {!hasVolume && signal.postsCount != null ? <span>{numbers.format(signal.postsCount)} постов по данным X</span> : null}
      {hasReactions ? <span>{numbers.format(signal.reactions)} реакций</span> : null}
      {signal.reactionsPerHour != null ? <span><b>{numbers.format(signal.reactionsPerHour)}</b> реакций/ч</span> : null}
      {signal.postIds?.length > 1 ? <span>{signal.postIds.length} связанных постов</span> : null}
    </div>
    <div className="x-radar-actions">
      {signal.url ? <a href={signal.url} target="_blank" rel="noreferrer">Открыть в X <ArrowUpRight size={15} aria-hidden="true" /></a> : null}
      {!hasReactions && !["search", "stream", "powerstream"].includes(signal.source)
        ? <Button variant="quiet" icon={Search} onClick={() => onResearch(signal.title)}>Исследовать тему</Button> : null}
    </div>
  </li>;
}

export default function XRadarPanel({ onResearch }) {
  const [feed, setFeed] = useState(null);
  const [tab, setTab] = useState("topics");
  const [refreshing, setRefreshing] = useState(false);
  const [feedError, setFeedError] = useState("");
  const [locations, setLocations] = useState(null);
  const [locationsBusy, setLocationsBusy] = useState(false);
  const [locationsError, setLocationsError] = useState("");
  const generation = useRef(0);
  const refreshLock = useRef(false);

  useEffect(() => {
    async function read() {
      if (refreshLock.current) return;
      const request = ++generation.current;
      try {
        const next = await getXRadarFeed();
        if (generation.current === request) {
          setFeed(next);
          setFeedError("");
        }
      } catch {
        if (generation.current === request) setFeedError("Лента сигналов X временно недоступна.");
      }
    }
    void read();
    const timer = window.setInterval(read, 30000);
    return () => {
      generation.current += 1;
      window.clearInterval(timer);
    };
  }, []);

  async function refresh() {
    if (refreshLock.current) return;
    refreshLock.current = true;
    const request = ++generation.current;
    setRefreshing(true);
    try {
      const next = await refreshXRadarFeed();
      if (generation.current === request) {
        setFeed(next);
        setFeedError("");
      }
    } catch (error) {
      if (generation.current === request) setFeedError(error.message || "Не удалось обновить сигналы X.");
    } finally {
      refreshLock.current = false;
      setRefreshing(false);
    }
  }

  async function loadLocations() {
    setLocationsBusy(true);
    setLocationsError("");
    try {
      const result = await getXRadarLocations();
      setLocations(result);
    } catch (error) {
      setLocationsError(error.message || "Не удалось получить локации.");
    } finally {
      setLocationsBusy(false);
    }
  }

  const items = feed?.[tab] || [];
  return <section className="panel x-radar-panel">
    <PanelHeader title="Сигналы X">
      {feed?.enabled ? <Button icon={RefreshCw} onClick={refresh} disabled={refreshing || feed.reservedMilliUsd >= feed.budgetMilliUsd}>
        {refreshing ? "Собираю…" : "Собрать сигналы"}
      </Button> : null}
    </PanelHeader>
    {feedError ? <Notice tone="warning">{feedError}</Notice> : null}
    {!feed && !feedError ? <p className="quiet-text">Загружаю сигналы…</p> : null}
    {feed && !(feed.enabled || feed.activityEnabled) ? <p className="quiet-text">Для сбора сигналов нужен токен X API.</p> : null}
    {feed && (feed.enabled || feed.activityEnabled) ? <>
      <div className="x-radar-signal-meta">
        {feed.updatedAt ? <time dateTime={feed.updatedAt}>Снимок {times.format(new Date(feed.updatedAt))}</time> : null}
        {feed.enabled ? <span>Резерв запросов {dollars.format(feed.reservedMilliUsd / 1000)} из {dollars.format(feed.budgetMilliUsd / 1000)} за сутки UTC</span> : null}
        {feed.pollingEnabled ? <span>Сбор по расписанию</span> : null}
        {feed.streamEnabled ? <span>{feed.streamMode === "powerstream" ? "Powerstream" : "Filtered Stream"} включён в настройках</span> : null}
        {feed.activityEnabled ? <span>Приём X Activity настроен</span> : null}
      </div>
      {feed.warnings?.length ? <Notice tone="warning">{feed.warnings.join(" ")}</Notice> : null}
      <div className="x-radar-tabs" role="group" aria-label="Виды сигналов X">
        {Object.entries(tabs).map(([id, label]) => <button key={id} type="button" aria-pressed={tab === id}
          onClick={() => setTab(id)}>{label} {feed[id]?.length || 0}</button>)}
      </div>
      {items.length ? <ul className="x-radar-list">{items.map((signal) =>
        <SignalRow key={`${signal.source}:${signal.id}`} signal={signal} onResearch={onResearch} />)}
      </ul> : <p className="quiet-text">{tab === "posts" ? "Посты появятся после замеров по активным темам." :
        tab === "events" ? "События появятся при поступлении данных из потока или X Activity." : "Сигналы появятся после первого сбора."}</p>}
      {feed.enabled ? <details className="radar-detail">
        <summary>Локации трендов X</summary>
        {!locations ? <Button variant="quiet" disabled={locationsBusy} onClick={loadLocations}>
          {locationsBusy ? "Загружаю…" : "Получить список"}
        </Button> : <>
          {locations.source === "configured" ? <p className="quiet-text">Каталог X недоступен. Показаны настроенные локации.</p> : null}
          {locations.items?.length ? <ul className="x-radar-locations">{locations.items.map((location) =>
            <li key={location.woeid}>{location.name} <small>{location.woeid}</small></li>)}</ul>
            : <p className="quiet-text">Список локаций пуст.</p>}
        </>}
        {locationsError ? <Notice tone="warning">{locationsError}</Notice> : null}
      </details> : null}
    </> : null}
  </section>;
}
