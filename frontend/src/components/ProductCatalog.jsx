import React, { useLayoutEffect, useRef, useState } from "react";
import { Pencil, Plus } from "lucide-react";
import { saveProduct } from "../api/client";
import { Badge, Button, Notice } from "./ui";

const fields = [
  { key: "name", label: "Название", maxLength: 120, required: true },
  { key: "description", label: "Описание", hint: "Что делает продукт и какую задачу решает?", maxLength: 2000, required: true, multiline: true },
  { key: "audience", label: "Кому подходит", maxLength: 1000, multiline: true },
  { key: "offer", label: "Что предлагаем", maxLength: 1000, multiline: true },
  { key: "cta", label: "Следующий шаг для читателя", maxLength: 300 },
  { key: "targetUrl", label: "Ссылка", maxLength: 2000, type: "url" },
  { key: "guidance", label: "Пожелания к постам", maxLength: 2000, multiline: true }
];

export function ProductBriefDetails({ product }) {
  return <details className="chat-custom-prompt">
    <summary>Продукт · {product.name}</summary>
    <dl className="product-brief">
      {fields.filter(({ key }) => key !== "name" && product[key]).map(({ key, label }) => (
        <div key={key}>
          <dt>{label}</dt>
          <dd>{product[key]}</dd>
        </div>
      ))}
    </dl>
  </details>;
}

export default function ProductCatalog({ products, selectedId, loadError, onRetry, onSave }) {
  const [editor, setEditor] = useState(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const firstField = useRef(null);
  const editorDialog = useRef(null);
  const opener = useRef(null);
  const addButton = useRef(null);
  const savingRef = useRef(false);
  const restoreFocus = useRef(false);

  function edit(product, trigger) {
    setError("");
    setNotice("");
    opener.current = trigger;
    setEditor(product);
  }

  const editing = Boolean(editor);
  useLayoutEffect(() => {
    if (!editing) return undefined;
    const dialog = editorDialog.current;
    dialog.showModal();
    firstField.current?.focus();
    return () => dialog.close();
  }, [editing]);

  useLayoutEffect(() => {
    if (editing || saving || !restoreFocus.current) return;
    restoreFocus.current = false;
    const target = opener.current?.isConnected ? opener.current : addButton.current;
    target?.focus();
  }, [editing, saving]);

  function closeEditor() {
    restoreFocus.current = true;
    setEditor(null);
  }

  async function submit(event) {
    event.preventDefault();
    if (savingRef.current) return;
    if (!editor.name?.trim() || !editor.description?.trim()) {
      setError("Укажите название и описание продукта.");
      return;
    }
    const brief = Object.fromEntries(fields.map(({ key }) => [key, editor[key]?.trim() || ""]));
    setError("");
    savingRef.current = true;
    setSaving(true);
    try {
      const product = await saveProduct({ ...brief, targetUrl: brief.targetUrl || null }, editor.id);
      onSave(product, !editor.id);
      setNotice("Бриф сохранён.");
      closeEditor();
    } catch (err) {
      setError(err.message);
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  }

  return <details className="studio-products">
    <summary>Продукты</summary>
    <div className="product-catalog-body">
      {loadError ? <Notice tone="warning">Список продуктов может быть неполным. <Button variant="quiet" onClick={onRetry}>Повторить</Button></Notice> : null}
      {notice ? <p role="status">{notice}</p> : null}
      {products?.length ? <ul className="product-list">
        {products.map((product) => <li key={product.id}>
          <div><strong>{product.name}</strong><p>{product.audience || product.description}</p>
            {selectedId === product.id ? <Badge tone="accent">Выбран</Badge> : null}
          </div>
          <Button icon={Pencil} disabled={Boolean(editor)} onClick={(event) => edit(product, event.currentTarget)}
            aria-label={`Изменить ${product.name}`}>Изменить</Button>
        </li>)}
      </ul> : !loadError ? <p className="quiet-text">{products ? "В каталоге пока нет продуктов." : "Загружаю продукты…"}</p> : null}
      {editor ? <dialog ref={editorDialog} className="dialog product-dialog" aria-labelledby="product-editor-heading" onCancel={(event) => {
        event.preventDefault();
        if (!savingRef.current) closeEditor();
      }}>
      <header><h2 id="product-editor-heading">{editor.id ? `Редактирование · ${editor.name}` : "Новый продукт"}</h2></header>
      <form className="dialog-body agent-editor" id="product-editor" onSubmit={submit}>
        {fields.map(({ key, label, hint, maxLength, required, multiline, type }) => {
          const attributes = {
            name: key,
            value: editor[key] || "",
            maxLength,
            required,
            disabled: saving,
            onChange: (event) => setEditor({ ...editor, [key]: event.target.value })
          };
          return <div className="field" key={key}>
            <label htmlFor={`product-${key}`}>{label}</label>{hint ? <small id={`product-${key}-hint`}>{hint}</small> : null}
            {multiline ? <textarea {...attributes} id={`product-${key}`} rows={3} aria-describedby={hint ? `product-${key}-hint` : undefined} />
              : <input {...attributes} id={`product-${key}`} ref={key === "name" ? firstField : null} type={type || "text"} />}
          </div>;
        })}
        {error ? <Notice tone="danger">{error}</Notice> : null}
      </form>
      <footer>
        <Button disabled={saving} onClick={closeEditor}>Отмена</Button>
        <Button variant="primary" type="submit" form="product-editor" disabled={saving}>{saving ? "Сохраняю…" : "Сохранить продукт"}</Button>
      </footer></dialog> : <Button ref={addButton} icon={Plus} disabled={!products && !loadError} onClick={(event) => edit({}, event.currentTarget)}>
        Добавить продукт
      </Button>}
    </div>
  </details>;
}
