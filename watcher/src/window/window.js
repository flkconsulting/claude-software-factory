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
const GROUPS = ["running", "yours", "done", "info"]; // keep equal to GROUPS in logic.js
const drafts = new Map(); // key -> {text, choice, general, images: {name: text}}
const results = new Map(); // key -> {ok, message}
const busy = new Set(); // keys with a running action
const imageData = new Map(); // key -> Map(name -> data URL from the main process)
const imageLoading = new Set(); // keys with images being fetched
const imageErrors = new Map(); // key -> message
let zoomUrl = null;

function draft(key) {
  if (!drafts.has(key)) drafts.set(key, { text: "", choice: null, general: "", images: {} });
  return drafts.get(key);
}

async function loadImages(i) {
  const have = imageData.get(i.key) || new Map();
  imageData.set(i.key, have);
  imageLoading.add(i.key);
  imageErrors.delete(i.key);
  render(last);
  for (const img of i.images || []) {
    if (have.has(img.name)) continue;
    let r;
    try {
      r = await window.watcher.image(i.key, img.name);
    } catch (e) {
      r = { ok: false, message: String(e && e.message ? e.message : e) };
    }
    if (r && r.ok && typeof r.dataUrl === "string") {
      have.set(img.name, r.dataUrl);
    } else {
      imageErrors.set(i.key, `${img.name}: ${String((r && r.message) || "Bild nicht geladen")}`);
      break;
    }
  }
  imageLoading.delete(i.key);
  render(last);
}

function showZoom(url) {
  zoomUrl = url;
  const old = document.getElementById("zoom");
  if (old) old.remove();
  if (!url) return;
  const box = el("div", null, "zoom");
  box.id = "zoom";
  const img = document.createElement("img");
  img.src = url;
  box.appendChild(img);
  box.addEventListener("click", () => showZoom(null));
  document.body.appendChild(box);
}

document.addEventListener("keydown", (e) => { if (e.key === "Escape" && zoomUrl) showZoom(null); });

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

function textarea(key, field, value, off, max) {
  const ta = el("textarea");
  ta.maxLength = max;
  ta.rows = 2;
  ta.value = value;
  ta.disabled = off;
  ta.dataset.key = key;
  ta.dataset.field = field;
  return ta;
}

function reviewControls(box, i, off) {
  const d = draft(i.key);
  const imgs = i.images || [];
  const data = imageData.get(i.key) || new Map();
  const loading = imageLoading.has(i.key);
  if (imgs.length && data.size < imgs.length) {
    box.appendChild(button(loading ? "l\u00e4dt \u2026" : "Bilder laden", off || loading, () => loadImages(i)));
  }
  if (imageErrors.has(i.key)) box.appendChild(el("div", imageErrors.get(i.key), "result bad"));
  const accept = (i.actions || []).includes("accept")
    ? button("Abgenommen", off, () => runAct(i.key, "accept")) : null;
  const send = button("Anmerkungen senden", true, () => runAct(i.key, "remarks", remarksValue(d)));
  const sync = () => { send.disabled = off || !hasRemarks(d); };
  for (const img of imgs) {
    const row = el("div", null, "shot");
    row.appendChild(el("div", img.caption || img.name, "detail"));
    const url = data.get(img.name);
    if (url) {
      const th = document.createElement("img");
      th.src = url;
      th.className = "thumb";
      th.alt = img.name;
      th.addEventListener("click", () => showZoom(url));
      row.appendChild(th);
    }
    const ta = textarea(i.key, `img:${img.name}`, d.images[img.name] || "", off, 1000);
    ta.addEventListener("input", () => { d.images[img.name] = ta.value; sync(); });
    row.appendChild(ta);
    box.appendChild(row);
  }
  const gen = textarea(i.key, "general", d.general, off, 1000);
  gen.placeholder = "Allgemeine Anmerkungen";
  gen.addEventListener("input", () => { d.general = gen.value; sync(); });
  box.appendChild(gen);
  if (accept) box.appendChild(accept);
  box.appendChild(send);
  sync();
}

function remarksValue(d) {
  const images = {};
  for (const [n, t] of Object.entries(d.images)) if (t.trim()) images[n] = t;
  return JSON.stringify({ general: d.general, images });
}

function hasRemarks(d) {
  return !!d.general.trim() || Object.values(d.images).some((t) => t.trim());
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
    ta.dataset.field = "text";
    ta.addEventListener("input", () => { d.text = ta.value; });
    box.appendChild(ta);
    box.appendChild(button("Antworten", off, () => runAct(i.key, "answer", d.text)));
  }
  if (acts.includes("accept") || acts.includes("remarks")) reviewControls(box, i, off);
  if (acts.includes("grant")) box.appendChild(button("Freigeben", off, () => runAct(i.key, "grant")));
  for (const [act, label] of [["reject", "Ablehnen"], ["note", "Senden"]]) {
    if (!acts.includes(act)) continue;
    const d = draft(i.key);
    const ta = textarea(i.key, "text", d.text, off, 2000);
    const go = button(label, off || !d.text.trim(), () => runAct(i.key, act, d.text));
    ta.addEventListener("input", () => { d.text = ta.value; go.disabled = off || !d.text.trim(); });
    box.appendChild(ta);
    box.appendChild(go);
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
    if (i.priority === "high") li.appendChild(el("span", " hoch", "prio"));
    if (i.facts && i.facts.length) li.appendChild(el("div", i.facts.join(" \u00b7 "), "detail"));
    if (i.link) {
      const row = el("div");
      row.appendChild(button("Link \u00f6ffnen", false, () => window.watcher.openLink(i.key, i.link)));
      if (i.link_text) row.appendChild(el("span", ` ${i.link_text}`, "detail"));
      li.appendChild(row);
    }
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
    for (const g of GROUPS) for (const i of p[g] || []) keys.add(i.key);
  }
  return keys;
}

function usd(v) {
  return Number(v).toFixed(2);
}

function projectHead(p) {
  const b = p.board;
  if (b) {
    if (b.note) root.appendChild(el("div", b.note, "board"));
    if (b.quota) root.appendChild(el("div", b.quota, "stale"));
    for (const t of b.tomorrow || []) root.appendChild(el("div", `Morgen: ${t}`, "detail"));
  }
  const c = p.cost;
  if (c && typeof c.usd_today === "number") {
    const hasBudget = typeof c.budget_usd_day === "number";
    const text = `Kosten heute ${usd(c.usd_today)} USD` + (hasBudget ? ` von ${usd(c.budget_usd_day)}` : "");
    root.appendChild(el("div", text, hasBudget && c.usd_today > c.budget_usd_day ? "stale" : "detail"));
  }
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
  for (const m of [drafts, results, imageData, imageErrors]) for (const k of [...m.keys()]) if (!keys.has(k) && !busy.has(k)) m.delete(k);
  const ae = document.activeElement;
  const focusKey = ae && ae.tagName === "TEXTAREA" ? ae.dataset.key : null;
  const focusField = focusKey ? ae.dataset.field : null;
  const sel = focusKey ? [ae.selectionStart, ae.selectionEnd] : null;
  renderInner(state);
  if (focusKey) {
    const ta = [...document.querySelectorAll("textarea")].find((t) => t.dataset.key === focusKey && t.dataset.field === focusField);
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
    projectHead(p);
    const yours = group("bei dir", p.yours);
    const run = group("l\u00e4uft", p.running);
    for (const g of [yours, run]) if (g) root.appendChild(g);
    for (const [g, label] of [["done", "fertig"], ["info", "Info"]]) {
      if (!p[g] || !p[g].length) continue;
      const d = el("details");
      d.appendChild(el("summary", `${label} (${p[g].length})`));
      d.appendChild(itemList(p[g]));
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
