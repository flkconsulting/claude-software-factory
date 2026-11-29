"use strict";
// Renders only with createElement/textContent; server text is never parsed as HTML.
// Umlauts are \u escapes: source files stay ASCII.
const root = document.getElementById("root");
const V = window.WatcherView;
let last = null;
let tab = "yours"; // selected tab, see V.TABS
let project = null; // project filter, null = all
let fieldNo = 0; // counter for label/textarea ids within one render

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined && text !== null) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

// Per-key UI state that survives re-rendering on a new snapshot, tab change and filter.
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

function button(text, disabled, onClick, cls) {
  const b = el("button", text, cls);
  b.type = "button";
  b.disabled = !!disabled;
  b.addEventListener("click", onClick);
  return b;
}

// A labelled textarea; dataset.key/field let render() restore focus after a new snapshot.
function field(box, label, key, name, value, off, max, rows) {
  const id = `f${++fieldNo}`;
  const lab = el("label", label, "label");
  lab.htmlFor = id;
  const ta = el("textarea");
  ta.id = id;
  ta.maxLength = max;
  ta.rows = rows || 2;
  ta.value = value;
  ta.disabled = off;
  ta.dataset.key = key;
  ta.dataset.field = name;
  box.appendChild(lab);
  box.appendChild(ta);
  return ta;
}

function row(cls) {
  return el("div", null, cls || "buttons");
}

function reviewControls(box, i, off) {
  const d = draft(i.key);
  const imgs = i.images || [];
  const data = imageData.get(i.key) || new Map();
  const loading = imageLoading.has(i.key);
  if (imgs.length && data.size < imgs.length) {
    const r = row();
    r.appendChild(button(loading ? "l\u00e4dt \u2026" : "Bilder laden", off || loading, () => loadImages(i)));
    box.appendChild(r);
  }
  if (imageErrors.has(i.key)) box.appendChild(el("div", imageErrors.get(i.key), "result bad"));
  const send = button("Anmerkungen senden", true, () => runAct(i.key, "remarks", remarksValue(d)), "primary");
  const sync = () => { send.disabled = off || !hasRemarks(d); };
  if (imgs.length) {
    const gal = el("div", null, "gallery");
    for (const img of imgs) {
      const shot = el("div", null, "shot");
      const title = img.caption || img.name;
      shot.appendChild(el("div", title, "shot-title"));
      const url = data.get(img.name);
      if (url) {
        const th = document.createElement("img");
        th.src = url;
        th.className = "thumb";
        th.alt = title;
        th.addEventListener("click", () => showZoom(url));
        shot.appendChild(th);
      }
      const ta = field(shot, `Anmerkung zu ${title}`, i.key, `img:${img.name}`, d.images[img.name] || "", off, 1000);
      ta.addEventListener("input", () => { d.images[img.name] = ta.value; sync(); });
      gal.appendChild(shot);
    }
    box.appendChild(gal);
  }
  const gen = field(box, "Allgemeine Anmerkung", i.key, "general", d.general, off, 1000);
  gen.addEventListener("input", () => { d.general = gen.value; sync(); });
  const r = row();
  if ((i.actions || []).includes("accept")) r.appendChild(button("Abgenommen", off, () => runAct(i.key, "accept"), "primary"));
  r.appendChild(send);
  box.appendChild(r);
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
  if (acts.includes("answer") && i.recommendation) {
    const e = el("div", null, "empf");
    e.appendChild(el("b", "Empfehlung: "));
    e.appendChild(document.createTextNode(i.recommendation));
    box.appendChild(e);
  }
  if (i.background) {
    const det = el("details");
    det.appendChild(el("summary", "Hintergrund"));
    det.appendChild(el("div", i.background, "detail"));
    box.appendChild(det);
  }
  if (acts.includes("answer")) {
    const d = draft(i.key);
    const ta = field(box, "Deine Antwort", i.key, "text", d.text, off, 2000, 3);
    ta.addEventListener("input", () => { d.text = ta.value; });
    const r = row();
    r.appendChild(button("Antworten", off, () => runAct(i.key, "answer", d.text), "primary"));
    if (i.recommendation) {
      r.appendChild(button("Empfehlung \u00fcbernehmen", off, () => runAct(i.key, "answer", i.recommendation)));
    }
    box.appendChild(r);
  }
  if (acts.includes("accept") || acts.includes("remarks")) reviewControls(box, i, off);
  const r = row();
  if (acts.includes("grant")) r.appendChild(button("Freigeben", off, () => runAct(i.key, "grant"), "primary"));
  if (acts.includes("approve")) {
    const d = draft(i.key);
    const go = button("Freigeben", off || d.choice === null, () => runAct(i.key, "approve", d.choice), "primary");
    const cands = el("div", null, "choices");
    for (const c of i.candidates || []) {
      const label = el("label", null, "choice");
      const radio = el("input");
      radio.type = "radio";
      radio.name = `cand-${i.key}`;
      radio.checked = d.choice === c;
      radio.disabled = off;
      radio.addEventListener("change", () => { d.choice = c; go.disabled = off; });
      label.appendChild(radio);
      label.appendChild(document.createTextNode(` ${c}`));
      cands.appendChild(label);
    }
    box.appendChild(cands);
    r.appendChild(go);
  }
  for (const [act, label, title] of [["reject", "Ablehnen", "Begr\u00fcndung (nur zum Ablehnen)"], ["note", "Senden", "Nachricht an den Supervisor"]]) {
    if (!acts.includes(act)) continue;
    const d = draft(i.key);
    const ta = field(box, title, i.key, "text", d.text, off, 2000);
    const go = button(label, off || !d.text.trim(), () => runAct(i.key, act, d.text), act === "note" ? "primary" : "");
    ta.addEventListener("input", () => { d.text = ta.value; go.disabled = off || !d.text.trim(); });
    r.appendChild(go);
  }
  if (acts.includes("suspend")) r.appendChild(button("Zug aussetzen", off, () => runAct(i.key, "suspend")));
  if (acts.includes("done")) r.appendChild(button("Erledigt", off, () => runAct(i.key, "done")));
  if (acts.includes("dismiss")) r.appendChild(button("Wegklicken", off, () => runAct(i.key, "dismiss")));
  if (r.childNodes.length) box.appendChild(r);
  return box;
}

function when(iso) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return "";
  return d.toLocaleString("de-DE", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function card(i) {
  const c = el("article", null, `card t-${tab}`);
  const head = el("div", null, "card-head");
  head.appendChild(el("span", V.kindLabel(i.kind), "badge"));
  if (i.project) { const pc = el("span", i.project, "chip"); pc.title = i.project; head.appendChild(pc); }
  const ref = V.refLabel(i);
  if (ref) head.appendChild(el("span", ref, "ref"));
  const right = el("span", null, "right");
  if (i.priority === "high") right.appendChild(el("span", "hoch", "prio"));
  const t = when(i.since);
  if (t) right.appendChild(el("time", t));
  head.appendChild(right);
  c.appendChild(head);
  c.appendChild(el("div", i.title, "card-title"));
  if (i.facts && i.facts.length) c.appendChild(el("div", i.facts.join(" \u00b7 "), "detail"));
  if (i.link) {
    const r = row("linkrow");
    r.appendChild(button("Link \u00f6ffnen", false, () => window.watcher.openLink(i.key, i.link)));
    if (i.link_text) r.appendChild(el("span", i.link_text, "detail"));
    c.appendChild(r);
  }
  if (i.detail) c.appendChild(el("div", i.detail, "detail"));
  (i.commands || []).forEach((cmd, index) => {
    const r = el("div", null, "cmd");
    r.appendChild(el("code", cmd));
    r.appendChild(button("Kopieren", false, () => window.watcher.copy(i.key, index)));
    c.appendChild(r);
  });
  if (!i.pending && i.key && (i.actions || []).length) c.appendChild(controls(i, busy.has(i.key)));
  const res = results.get(i.key);
  if (i.pending || res) {
    const foot = el("div", null, "card-foot");
    if (res) foot.appendChild(el("div", res.message, res.ok ? "result" : "result bad"));
    else foot.appendChild(el("div", "gesendet, wartet auf Server", "result"));
    c.appendChild(foot);
  }
  return c;
}

function keysOf(snapshot) {
  const keys = new Set();
  for (const p of (snapshot && snapshot.projects) || []) {
    for (const g of GROUPS) for (const i of p[g] || []) keys.add(i.key);
  }
  for (const i of (snapshot && snapshot.reminders) || []) keys.add(i.key);
  return keys;
}

function usd(v) {
  return Number(v).toFixed(2);
}

function projectInfo(p) {
  const box = el("div", null, "pinfo");
  box.appendChild(el("b", p.name));
  const c = p.cost;
  if (c && typeof c.usd_today === "number") {
    const hasBudget = typeof c.budget_usd_day === "number";
    const text = `Kosten heute ${usd(c.usd_today)} USD` + (hasBudget ? ` von ${usd(c.budget_usd_day)}` : "");
    box.appendChild(el("span", text, hasBudget && c.usd_today > c.budget_usd_day ? "warm" : ""));
  }
  const b = p.board;
  if (b && b.quota) box.appendChild(el("span", b.quota, "warm"));
  if (b && b.note) box.appendChild(el("span", b.note, "note"));
  return box.childNodes.length > 1 ? box : null;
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
  fieldNo = 0;
  const { snapshot, error, running, serverLines } = state;

  const head = el("header", null, "head");
  const left = el("div", null, "head-left");
  left.appendChild(el("strong", "Software-Factory-Watcher", "title"));
  for (const s of serverLines || []) left.appendChild(el("div", s.text, s.stale ? "server stale" : "server"));
  head.appendChild(left);
  head.appendChild(button(running ? "l\u00e4uft \u2026" : "Jetzt aktualisieren", !!running, () => window.watcher.refresh()));
  root.appendChild(head);

  const alerts = [];
  if (error) alerts.push(error);
  for (const t of (snapshot && snapshot.problems) || []) alerts.push(t);
  if (alerts.length) {
    const a = el("div", null, "alert");
    for (const t of alerts) a.appendChild(el("div", t));
    root.appendChild(a);
  }
  if (!snapshot) return;

  project = V.effectiveProject(snapshot, project);
  const counts = V.tabCounts(snapshot, project);
  const tabs = el("nav", null, "tabs");
  tabs.setAttribute("role", "tablist");
  for (const t of V.TABS) {
    const b = button(`${t.label} (${counts[t.id]})`, false, () => { tab = t.id; render(last); }, t.id === tab ? "tab on" : "tab");
    b.setAttribute("role", "tab");
    b.setAttribute("aria-selected", t.id === tab ? "true" : "false");
    tabs.appendChild(b);
  }
  root.appendChild(tabs);

  const names = V.projectNames(snapshot);
  const bar = el("div", null, "projects");
  const chips = el("div", null, "chips");
  chips.appendChild(button("alle", false, () => { project = null; render(last); }, project === null ? "chip on" : "chip"));
  for (const n of names) {
    const b = button(n, false, () => { project = n; render(last); }, project === n ? "chip on" : "chip");
    b.title = n;
    chips.appendChild(b);
  }
  bar.appendChild(chips);
  for (const p of snapshot.projects || []) {
    if (project !== null && p.name !== project) continue;
    const info = projectInfo(p);
    if (info) bar.appendChild(info);
  }
  root.appendChild(bar);

  const items = V.tabItems(snapshot, tab, project);
  const list = el("main", null, "cards");
  if (!items.length) {
    const label = (V.TABS.find((t) => t.id === tab) || {}).label || "";
    list.appendChild(el("p", `Nichts in \u201e${label}\u201c.`, "empty"));
  }
  for (const i of items) list.appendChild(card(i));
  root.appendChild(list);
}

window.watcher.onState(render);
window.watcher.onShown(() => { tab = "yours"; if (last) render(last); });
render({ snapshot: null, error: null, running: true, serverLines: [] });
