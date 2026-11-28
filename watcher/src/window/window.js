"use strict";
// Renders only with createElement/textContent; server text is never parsed as HTML.
// Umlauts are \u escapes: source files stay ASCII.
const root = document.getElementById("root");
let last = null;

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined && text !== null) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

function itemList(items) {
  const ul = el("ul");
  for (const i of items) {
    const li = el("li", i.title);
    if (i.detail) li.appendChild(el("div", i.detail, "detail"));
    ul.appendChild(li);
  }
  return ul;
}

function group(label, items) {
  if (!items || items.length === 0) return null;
  const box = el("div");
  box.appendChild(el("h3", `${label} (${items.length})`));
  box.appendChild(itemList(items));
  return box;
}

function render(state) {
  last = state;
  root.replaceChildren();
  const { snapshot, error, running, serverLines } = state;

  const top = el("div", null, "row");
  top.appendChild(el("strong", "Software-Factory-Watcher"));
  const btn = el("button", running ? "l\u00e4uft \u2026" : "Jetzt aktualisieren");
  btn.disabled = !!running;
  btn.addEventListener("click", () => window.watcher.refresh());
  top.appendChild(btn);
  root.appendChild(top);

  if (error) root.appendChild(el("div", error, "banner"));
  if (!snapshot) return;

  for (const s of serverLines || []) root.appendChild(el("div", s.text, s.stale ? "server stale" : "server"));

  for (const p of snapshot.projects || []) {
    root.appendChild(el("h2", p.name));
    const yours = group("bei dir", p.yours);
    const run = group("l\u00e4uft", p.running);
    for (const g of [yours, run]) if (g) root.appendChild(g);
    if (p.done && p.done.length) {
      const d = el("details");
      d.appendChild(el("summary", `fertig (${p.done.length})`));
      d.appendChild(itemList(p.done));
      root.appendChild(d);
    }
  }

  if (snapshot.reminders && snapshot.reminders.length) {
    root.appendChild(el("h2", "Termine"));
    root.appendChild(itemList(snapshot.reminders));
  }
  if (snapshot.problems && snapshot.problems.length) {
    root.appendChild(el("h2", "Probleme"));
    const ul = el("ul");
    for (const t of snapshot.problems) ul.appendChild(el("li", t));
    root.appendChild(ul);
  }
  if (snapshot.notes && snapshot.notes.length) {
    root.appendChild(el("h2", "Hinweise"));
    const ul = el("ul");
    for (const t of snapshot.notes) ul.appendChild(el("li", t, "note"));
    root.appendChild(ul);
  }
}

window.watcher.onState(render);
render({ snapshot: null, error: null, running: true, serverLines: [] });
