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

// Per-key UI state that survives re-rendering on a new snapshot.
const drafts = new Map(); // key -> {text, choice}
const results = new Map(); // key -> {ok, message}
const busy = new Set(); // keys with a running action

function draft(key) {
  if (!drafts.has(key)) drafts.set(key, { text: "", choice: null });
  return drafts.get(key);
}

async function runAct(key, action, value) {
  busy.add(key);
  results.delete(key);
  render(last);
  let r;
  try {
    r = await window.watcher.act(key, action, value);
  } catch (e) {
    r = { ok: false, message: String(e && e.message ? e.message : e) };
  }
  busy.delete(key);
  results.set(key, { ok: !!(r && r.ok), message: String((r && r.message) || "") });
  if (r && r.ok) drafts.delete(key);
  render(last);
}

function button(text, disabled, onClick) {
  const b = el("button", text);
  b.disabled = !!disabled;
  b.addEventListener("click", onClick);
  return b;
}

function controls(i, off) {
  const box = el("div", null, "actions");
  const acts = i.actions || [];
  if (acts.includes("answer")) {
    const d = draft(i.key);
    if (i.background || i.recommendation) {
      const det = el("details");
      det.appendChild(el("summary", "Hintergrund und Empfehlung"));
      if (i.background) det.appendChild(el("div", i.background, "detail"));
      if (i.recommendation) det.appendChild(el("div", i.recommendation, "detail"));
      box.appendChild(det);
    }
    const ta = el("textarea");
    ta.maxLength = 2000;
    ta.rows = 3;
    ta.value = d.text;
    ta.disabled = off;
    ta.dataset.key = i.key;
    ta.addEventListener("input", () => { d.text = ta.value; });
    box.appendChild(ta);
    box.appendChild(button("Antworten", off, () => runAct(i.key, "answer", d.text)));
  }
  if (acts.includes("approve")) {
    const d = draft(i.key);
    const go = button("Freigeben", off || d.choice === null, () => runAct(i.key, "approve", d.choice));
    for (const c of i.candidates || []) {
      const label = el("label", null, "choice");
      const r = el("input");
      r.type = "radio";
      r.name = `cand-${i.key}`;
      r.checked = d.choice === c;
      r.disabled = off;
      r.addEventListener("change", () => { d.choice = c; go.disabled = off; });
      label.appendChild(r);
      label.appendChild(document.createTextNode(` ${c}`));
      box.appendChild(label);
    }
    box.appendChild(go);
  }
  if (acts.includes("suspend")) box.appendChild(button("Zug aussetzen", off, () => runAct(i.key, "suspend")));
  if (acts.includes("done")) box.appendChild(button("Erledigt", off, () => runAct(i.key, "done")));
  if (acts.includes("dismiss")) box.appendChild(button("Wegklicken", off, () => runAct(i.key, "dismiss")));
  return box;
}

function itemList(items) {
  const ul = el("ul");
  for (const i of items) {
    const li = el("li", i.title);
    if (i.detail) li.appendChild(el("div", i.detail, "detail"));
    (i.commands || []).forEach((cmd, index) => {
      const row = el("div", null, "cmd");
      row.appendChild(el("code", cmd));
      row.appendChild(button("Kopieren", false, () => window.watcher.copy(i.key, index)));
      li.appendChild(row);
    });
    if (i.pending) {
      li.appendChild(el("div", "gesendet, wartet auf Server", "detail"));
    } else if (i.key && (i.actions || []).length) {
      li.appendChild(controls(i, busy.has(i.key)));
    }
    const res = results.get(i.key);
    if (res) li.appendChild(el("div", res.message, res.ok ? "result" : "result bad"));
    ul.appendChild(li);
  }
  return ul;
}

function keysOf(snapshot) {
  const keys = new Set();
  for (const p of (snapshot && snapshot.projects) || []) {
    for (const g of ["running", "yours", "done"]) for (const i of p[g] || []) keys.add(i.key);
  }
  return keys;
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
  const keys = keysOf(state.snapshot);
  for (const m of [drafts, results]) for (const k of [...m.keys()]) if (!keys.has(k) && !busy.has(k)) m.delete(k);
  const ae = document.activeElement;
  const focusKey = ae && ae.tagName === "TEXTAREA" ? ae.dataset.key : null;
  const sel = focusKey ? [ae.selectionStart, ae.selectionEnd] : null;
  renderInner(state);
  if (focusKey) {
    const ta = [...document.querySelectorAll("textarea")].find((t) => t.dataset.key === focusKey);
    if (ta && !ta.disabled) {
      ta.focus();
      ta.setSelectionRange(sel[0], sel[1]);
    }
  }
}

function renderInner(state) {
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
