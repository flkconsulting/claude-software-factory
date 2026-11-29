"use strict";

const APP = "Software-Factory-Watcher";
const GROUPS = ["running", "yours", "done", "info"];

function trayCount(snapshot) {
  const c = (snapshot && snapshot.counts) || {};
  return (c.yours || 0) + (c.reminders || 0);
}

function trayTooltip(snapshot, error) {
  if (error) return `${APP}: Fehler \u2013 ${error}`;
  const yours = (snapshot && snapshot.counts && snapshot.counts.yours) || 0;
  return `${APP}: ${yours} bei dir`;
}

function titleByKey(snapshot) {
  const map = new Map();
  for (const p of snapshot.projects || []) {
    for (const g of GROUPS) {
      for (const i of p[g] || []) if (!map.has(i.key)) map.set(i.key, i.project ? `${i.project}: ${i.title}` : i.title);
    }
  }
  for (const r of snapshot.reminders || []) if (!map.has(r.key)) map.set(r.key, r.title);
  return map;
}

function notification(snapshot) {
  const keys = (snapshot && snapshot.new) || [];
  if (keys.length === 0) return null;
  const titles = titleByKey(snapshot);
  const name = (k) => titles.get(k) || String(k);
  if (keys.length === 1) return { title: APP, body: name(keys[0]) };
  return {
    title: `${keys.length} neue Eintr\u00e4ge bei dir`,
    body: keys.slice(0, 3).map(name).join(" \u00b7 "),
  };
}

function age(s) {
  const a = s.age_seconds;
  return Number.isInteger(a) ? `Stand vor ${Math.floor(Math.max(a, 0) / 60)} min` : "Stand unbekannt";
}

// Mirrors _server in scripts/sf_status/watch/text.py.
function serverLine(s) {
  let line;
  if (!s.ok) {
    line = `${s.name}: nicht erreichbar` + (s.error ? `: ${s.error}` : "");
    if (Number.isInteger(s.age_seconds)) line += ` \u2013 ${age(s)} veraltet`;
  } else {
    line = `${s.name}: ${age(s)}`;
    if (s.stale) line += " veraltet";
  }
  if (s.format === "attention") line += " \u2013 ohne laufende Str\u00e4nge (sf-status zu alt)";
  return line;
}

const SSH_DEFAULT = 90;
const ANSWER_MAX = 3000; // UTF-8 bytes; keep equal to ANSWER_MAX in scripts/sf_status/watch/act.py
const REMARK_MAX = 1000; // keep equal to REMARK_MAX in scripts/sf_status/watch/act.py
const TEXT_MAX = 3000; // UTF-8 bytes, reject and note; keep equal to ANSWER_MAX in scripts/sf_status/watch/act.py
const KEY_MAX = 500;

function sshSeconds(snapshot) {
  const v = snapshot && snapshot.ssh_timeout_seconds;
  return Number.isInteger(v) && v > 0 ? v : SSH_DEFAULT;
}

// Two serial ssh calls (with the attention fallback) plus slack.
function coreTimeoutMs(snapshot) {
  return (2 * sshSeconds(snapshot) + 30) * 1000;
}

function actTimeoutMs(snapshot) {
  return (sshSeconds(snapshot) + 30) * 1000;
}

function findItem(snapshot, key) {
  for (const p of (snapshot && snapshot.projects) || []) {
    for (const g of GROUPS) {
      for (const i of p[g] || []) if (i.key === key) return i;
    }
  }
  return null;
}

function checkActRequest(snapshot, req) {
  const no = (error) => ({ ok: false, error });
  const stale = "Eintrag nicht mehr aktuell, bitte aktualisieren";
  if (!req || typeof req.key !== "string" || req.key.length < 1 || req.key.length > KEY_MAX) {
    return no("Ung\u00fcltige Anfrage");
  }
  const item = findItem(snapshot, req.key);
  if (!item) return no(stale);
  if (item.pending) return no("Aktion l\u00e4uft bereits, bitte warten");
  if (!Array.isArray(item.actions) || !item.actions.includes(req.action)) {
    return no("Aktion f\u00fcr diesen Eintrag nicht m\u00f6glich");
  }
  if (req.action === "answer") {
    const t = typeof req.value === "string" ? req.value.trim() : "";
    if (!t) return no("Antwort ist leer");
    if (Buffer.byteLength(t, "utf8") > ANSWER_MAX) return no(`Antwort ist zu lang (h\u00f6chstens ${ANSWER_MAX} Byte)`);
  } else if (req.action === "approve") {
    if (typeof req.value !== "string" || !Array.isArray(item.candidates) || !item.candidates.includes(req.value)) {
      return no(stale);
    }
  } else if (req.action === "reject" || req.action === "note") {
    const t = typeof req.value === "string" ? req.value.trim() : "";
    const what = req.action === "reject" ? "Begr\u00fcndung" : "Notiz";
    if (!t) return no(`${what} ist leer`);
    if (Buffer.byteLength(t, "utf8") > TEXT_MAX) return no(`${what} ist zu lang (h\u00f6chstens ${TEXT_MAX} Byte)`);
  } else if (req.action === "remarks") {
    const r = parseRemarks(item, req.value);
    if (r.error) return no(r.error);
  } else if (req.value !== undefined) {
    return no("Aktion f\u00fcr diesen Eintrag nicht m\u00f6glich");
  }
  return { ok: true, item };
}

// The remarks value is JSON {"general": str, "images": {name: str}} as act.py expects it.
function parseRemarks(item, value) {
  const bad = { error: "Anmerkungen sind ung\u00fcltig" };
  let raw;
  try { raw = JSON.parse(typeof value === "string" ? value : ""); } catch (_e) { return bad; }
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return bad;
  if (Object.keys(raw).some((k) => k !== "general" && k !== "images")) return bad;
  const general = raw.general === undefined ? "" : raw.general;
  const images = raw.images === undefined ? {} : raw.images;
  if (typeof general !== "string" || !images || typeof images !== "object" || Array.isArray(images)) return bad;
  const names = (item.images || []).map((i) => i.name);
  for (const [n, t] of Object.entries(images)) {
    if (!names.includes(n) || typeof t !== "string") return { error: "Anmerkung zu einem unbekannten Bild" };
  }
  const texts = [general, ...Object.values(images)];
  if (texts.some((t) => t.length > REMARK_MAX)) return { error: `Eine Anmerkung ist zu lang (h\u00f6chstens ${REMARK_MAX} Zeichen)` };
  if (!texts.some((t) => t.trim())) return { error: "Anmerkungen sind leer" };
  return { general, images };
}

function checkImageRequest(snapshot, req) {
  const no = (error) => ({ ok: false, error });
  if (!req || typeof req.key !== "string" || typeof req.name !== "string") return no("Ung\u00fcltige Anfrage");
  const item = findItem(snapshot, req.key);
  if (!item || item.kind !== "review") return no("Eintrag nicht mehr aktuell, bitte aktualisieren");
  if (!(item.images || []).some((i) => i.name === req.name)) return no("Unbekanntes Bild");
  return { ok: true, item };
}

function checkLink(snapshot, req) {
  const no = (error) => ({ ok: false, error });
  if (!req || typeof req.key !== "string" || typeof req.url !== "string") return no("Ung\u00fcltige Anfrage");
  const item = findItem(snapshot, req.key);
  if (!item || item.link !== req.url || !req.url.startsWith("https://")) return no("Link nicht erlaubt");
  return { ok: true, url: req.url };
}

function confirmText(item, req) {
  const project = item.project;
  switch (req.action) {
    case "answer": return { message: `Antwort an ${project}: \u201e${item.title}\u201c senden?`, detail: String(req.value).trim() };
    case "approve": return { message: `Zug ${project}: Version ${req.value} freigeben?`, detail: "" };
    case "suspend": return { message: `Zug ${project} aussetzen?`, detail: "" };
    case "done": return { message: `Aufgabe \u201e${item.title}\u201c als erledigt markieren?`, detail: "" };
    case "accept": return { message: `Abnahme ${project}: \u201e${item.title}\u201c abnehmen?`, detail: "" };
    case "remarks": {
      const r = parseRemarks(item, req.value);
      const lines = r.error ? [] : [r.general.trim(), ...Object.entries(r.images).filter(([, t]) => t.trim()).map(([n, t]) => `${n}: ${t.trim()}`)];
      return { message: `Anmerkungen zu \u201e${item.title}\u201c an den Strang senden?`, detail: lines.filter(Boolean).join("\n") };
    }
    case "grant": return {
      message: `${project}: Zeile ${(item.ref || {}).short} freigeben?`,
      detail: "Der Server tr\u00e4gt die Freigabe in den Wellenplan ein und committet ihn lokal.",
    };
    case "reject": return { message: `${project}: Zeile ${(item.ref || {}).short} ablehnen?`, detail: String(req.value).trim() };
    case "note": return { message: `Nachricht an den Supervisor von ${project} senden?`, detail: String(req.value).trim() };
    case "dismiss": return { message: `Hinweis \u201e${item.title}\u201c wegklicken?`, detail: "" };
    default: return { message: "Aktion ausf\u00fchren?", detail: "" };
  }
}

// Busy guard for acts: one act at a time (the core writes pending.json), never twice on one key.
// inFlight is a Set of keys. Returns null when free, else the refusal text.
function busyReason(inFlight, key) {
  if (inFlight.has(key)) return "Aktion l\u00e4uft bereits, bitte warten";
  if (inFlight.size > 0) return "Eine andere Aktion l\u00e4uft noch, bitte warten";
  return null;
}

// IPC sender check: only the main frame of our own window, showing our own index.html.
function isTrustedFrame(frame, mainFrame, expectedUrl) {
  return !!frame && frame === mainFrame && frame.url === expectedUrl;
}

function hhmm(iso) {
  const d = new Date(iso);
  if (typeof iso !== "string" || Number.isNaN(d.getTime())) return null;
  return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
}

// While the core failed, every line is old data and says since when.
function serverLines(snapshot, error) {
  const t = error ? hhmm(snapshot && snapshot.generated) : null;
  return ((snapshot && snapshot.servers) || []).map((s) => ({
    text: serverLine(s) + (error && t ? ` \u2013 Stand von ${t}` : ""),
    stale: !!error || !!s.stale,
  }));
}

function nextDelayMs(snapshot) {
  const s = snapshot && snapshot.interval_seconds;
  return (Number.isFinite(s) && s > 0 ? s : 120) * 1000;
}

function desktopEntry(exec) {
  const q = String(exec).replace(/\\/g, "\\\\").replace(/"/g, '\\"');
  return `[Desktop Entry]\nType=Application\nName=${APP}\nExec="${q}"\nX-GNOME-Autostart-enabled=true\n`;
}

// True when showing the window opens it (it was hidden or minimized), so the window starts on "Bei dir".
// A window already in front keeps its tab.
function opensWindow(state) {
  return !state.visible || state.minimized;
}

module.exports = { opensWindow, nextDelayMs, desktopEntry, trayCount, trayTooltip, notification, serverLine,
  coreTimeoutMs, actTimeoutMs, GROUPS, findItem, checkImageRequest, checkLink, titleByKey, checkActRequest, confirmText, serverLines, busyReason, isTrustedFrame };
