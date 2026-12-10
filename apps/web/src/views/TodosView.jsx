import React, { useCallback, useEffect, useState } from "react";
import { request } from "../api.js";
import { ConfirmButton, EmptyState, ErrorState, SectionHead, Skeleton } from "../components/ui.jsx";

const pad = (value) => String(value).padStart(2, "0");
const isoDay = (date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;

export function dayLabel(due, today = isoDay(new Date())) {
  if (!due) return "";
  const tomorrow = new Date(); tomorrow.setDate(tomorrow.getDate() + 1);
  if (due === today) return "Today";
  if (due === isoDay(tomorrow)) return "Tomorrow";
  const label = new Date(`${due}T12:00:00`).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
  return due < today ? `Overdue · ${label}` : label;
}

export default function TodosView({ notify }) {
  const [items, setItems] = useState([]);
  const [status, setStatus] = useState("loading");
  const [error, setError] = useState("");
  const [title, setTitle] = useState("");
  const [due, setDue] = useState("");

  const refresh = useCallback(async () => {
    try { setItems(await request("/todos")); setStatus("ready"); setError(""); }
    catch (problem) { setError(problem.message); setStatus("error"); }
  }, []);
  useEffect(() => { refresh(); }, [refresh]);

  async function act(work, done) {
    try { await work(); if (done) notify(done); await refresh(); return true; }
    catch (problem) { notify(problem.message, "error"); return false; }
  }

  async function add(event) {
    event.preventDefault();
    if (!title.trim()) return;
    const body = JSON.stringify({ title: title.trim(), due_on: due || null });
    if (await act(() => request("/todos", { method: "POST", body }))) { setTitle(""); setDue(""); }
  }

  const today = isoDay(new Date());
  const open = items.filter((item) => !item.done_at);
  const done = items.filter((item) => item.done_at);
  const quick = [["Today", 0], ["Tomorrow", 1]];

  return <div className="page page-reading">
    <section>
      <form className="form" onSubmit={add}>
        <label>To-do
          <input required maxLength={500} value={title} onChange={(event) => setTitle(event.target.value)} placeholder="Example: renew the car insurance" />
        </label>
        <label>Due (optional)
          <input type="date" value={due} onChange={(event) => setDue(event.target.value)} />
        </label>
        <div className="row-actions">
          {quick.map(([label, days]) => <button key={label} type="button" className="btn btn-sm"
            onClick={() => { const date = new Date(); date.setDate(date.getDate() + days); setDue(isoDay(date)); }}>{label}</button>)}
          {due && <button type="button" className="btn btn-sm btn-quiet" onClick={() => setDue("")}>No date</button>}
        </div>
        <div><button className="btn btn-primary" disabled={!title.trim()}>Add to-do</button></div>
      </form>
      <p className="muted">You can also ask in Chat: “add buy milk to my to-dos”, “what’s on my list?”, “mark buy milk done”.</p>
    </section>

    {status === "loading" && !items.length ? <Skeleton rows={3} />
      : status === "error" && !items.length ? <ErrorState message={error} onRetry={refresh} />
        : <>
          <section>
            <SectionHead title="To do" count={`${open.length}`} />
            {open.length ? <ul className="rows">{open.map((item) => <li key={item.id}>
              <label className="todo">
                <input type="checkbox" checked={false} onChange={() => act(() => request(`/todos/${item.id}/done`, { method: "POST" }))}
                  aria-label={`Mark done: ${item.title}`} />
                <span><span>{item.title}</span>
                  {item.due_on && <span className={`muted todo-due${item.due_on < today ? " is-overdue" : ""}`}>{dayLabel(item.due_on, today)}</span>}</span>
              </label>
              <ConfirmButton label={`Delete to-do: ${item.title}`} confirmLabel="Delete it"
                onConfirm={() => act(() => request(`/todos/${item.id}`, { method: "DELETE" }))}>Delete</ConfirmButton>
            </li>)}</ul> : <EmptyState title="All clear">Nothing on your list. Add a to-do above or ask in Chat.</EmptyState>}
          </section>

          {done.length > 0 && <details className="disclosure">
            <summary>Done this week ({done.length})</summary>
            <ul className="rows rows-flush">{done.map((item) => <li key={item.id}>
              <label className="todo is-done">
                <input type="checkbox" checked onChange={() => act(() => request(`/todos/${item.id}/reopen`, { method: "POST" }))}
                  aria-label={`Mark not done: ${item.title}`} />
                <span>{item.title}</span>
              </label>
            </li>)}</ul>
          </details>}
        </>}
  </div>;
}
