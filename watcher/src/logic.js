"use strict";

const APP = "Software-Factory-Watcher";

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
    for (const g of ["running", "yours", "done"]) {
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
const ANSWER_MAX = 2000; // keep equal to ANSWER_MAX in scripts/sf_status/watch/act.py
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
    for (const g of ["running", "yours", "done"]) {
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
    if (t.length > ANSWER_MAX) return no(`Antwort ist zu lang (h\u00f6chstens ${ANSWER_MAX} Zeichen)`);
  } else if (req.action === "approve") {
    if (typeof req.value !== "string" || !Array.isArray(item.candidates) || !item.candidates.includes(req.value)) {
      return no(stale);
    }
  } else if (req.value !== undefined) {
    return no("Aktion f\u00fcr diesen Eintrag nicht m\u00f6glich");
  }
  return { ok: true, item };
}

function confirmText(item, req) {
  const project = item.project;
  switch (req.action) {
    case "answer": return { message: `Antwort an ${project}: \u201e${item.title}\u201c senden?`, detail: String(req.value).trim() };
    case "approve": return { message: `Zug ${project}: Version ${req.value} freigeben?`, detail: "" };
    case "suspend": return { message: `Zug ${project} aussetzen?`, detail: "" };
    case "done": return { message: `Aufgabe \u201e${item.title}\u201c als erledigt markieren?`, detail: "" };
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

module.exports = { nextDelayMs, desktopEntry, trayCount, trayTooltip, notification, serverLine,
  coreTimeoutMs, actTimeoutMs, findItem, checkActRequest, confirmText, serverLines, busyReason, isTrustedFrame };
