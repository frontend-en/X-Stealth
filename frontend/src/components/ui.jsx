import React, { useLayoutEffect, useRef } from "react";
import { AlertCircle, Inbox, LoaderCircle, X, Zap } from "lucide-react";

const statusDetails = {
  approved: ["Согласовано", "positive"], posted: ["Опубликовано", "positive"], completed: ["Завершено", "positive"],
  active: ["Подключён", "positive"], dry_run_passed: ["Проверка пройдена", "positive"], dry_run_completed: ["Проверка пройдена", "positive"],
  draft: ["Черновик", "neutral"], pending: ["Ожидание", "neutral"], cancelled: ["Отменено", "neutral"],
  skipped: ["Пропущено", "neutral"], disconnected: ["Отключён", "neutral"],
  queued: ["В очереди", "accent"], running: ["В работе", "accent"], publishing: ["Публикуется", "accent"],
  blocked: ["Заблокировано", "warning"], interrupted: ["Прервано", "warning"],
  reauthorization_required: ["Требуется переподключение", "warning"], publish_unknown: ["Требуется сверка", "warning"], unknown: ["Исход неизвестен", "warning"],
  insufficient_data: ["Мало данных", "warning"], failed: ["Ошибка", "danger"], rejected: ["Отклонено", "danger"],
};

export function statusLabel(status) {
  return statusDetails[status]?.[0] || status || "Нет данных";
}

export function Badge({ status, tone, children }) {
  return <span className={`badge tone-${tone || statusDetails[status]?.[1] || "neutral"}`}>
    <i aria-hidden="true" />{children ?? statusLabel(status)}
  </span>;
}

export function Button({ variant = "secondary", icon: Icon, children, ...props }) {
  return <button type="button" className={`button button-${variant}`} {...props}>
    {Icon ? <Icon size={17} aria-hidden="true" /> : null}{children}
  </button>;
}

export function Brand() {
  return <div className="brand"><span className="brand-mark"><Zap size={21} fill="currentColor" aria-hidden="true" /></span>
    <span><strong>X Stealth</strong><small>AutoPoster</small></span>
  </div>;
}

export function PageHeader({ title, description, actions }) {
  return <header className="page-header">
    <div><h1>{title}</h1>{description ? <p>{description}</p> : null}</div>
    {actions ? <div className="page-actions">{actions}</div> : null}
  </header>;
}

export function PanelHeader({ title, description, children }) {
  return <header className="panel-header">
    <div><h2>{title}</h2>{description ? <p>{description}</p> : null}</div>{children}
  </header>;
}

export function Notice({ tone = "neutral", children }) {
  const Icon = tone === "danger" ? AlertCircle : null;
  return <div className={`notice tone-${tone}`} role={tone === "danger" ? "alert" : "status"}>
    {Icon ? <Icon size={19} aria-hidden="true" /> : null}<div>{children}</div>
  </div>;
}

export function EmptyState({ icon: Icon = Inbox, title, children }) {
  return <div className="empty-state"><span className="icon-tile"><Icon size={22} aria-hidden="true" /></span>
    <strong>{title}</strong>{children ? <p>{children}</p> : null}
  </div>;
}

export function Loading({ children = "Загружаю данные…" }) {
  return <div className="loading-state" role="status"><LoaderCircle size={19} className="spin" aria-hidden="true" /> {children}</div>;
}

export function Dialog({ title, children, footer, busy = false, onClose }) {
  const dialogRef = useRef(null);
  const closeRef = useRef(null);
  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    const origin = document.activeElement;
    dialog.showModal();
    closeRef.current?.focus();
    return () => {
      dialog.close();
      queueMicrotask(() => {
        if (origin?.isConnected && !origin.disabled) origin.focus();
        else document.getElementById("page-content")?.focus();
      });
    };
  }, []);
  return <dialog ref={dialogRef} className="dialog" aria-labelledby="dialog-title" onCancel={(event) => {
    event.preventDefault();
    if (!busy) onClose();
  }}>
    <header><h2 id="dialog-title">{title}</h2><button ref={closeRef} type="button" className="button button-icon" aria-label="Закрыть" disabled={busy} onClick={onClose}><X size={20} aria-hidden="true" /></button></header>
    <div className="dialog-body">{children}</div>
    <footer><Button onClick={onClose} disabled={busy}>Отмена</Button>{footer}</footer>
  </dialog>;
}

export function SignalArtwork() {
  return <div className="signal-art" aria-hidden="true">
    <span className="signal-ring ring-outer" /><span className="signal-ring ring-middle" />
    <span className="signal-ring ring-inner" /><span className="signal-sweep" />
    <span className="signal-node node-one" /><span className="signal-node node-two" />
    <span className="signal-node node-three" /><span className="signal-center"><Zap size={25} /></span>
  </div>;
}

export function dateTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? new Intl.DateTimeFormat("ru-RU", {
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"
  }).format(date) : "—";
}
