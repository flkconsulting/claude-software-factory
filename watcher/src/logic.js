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
      for (const i of p[g] || []) if (!map.has(i.key)) map.set(i.key, i.title);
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

function nextDelayMs(snapshot) {
  const s = snapshot && snapshot.interval_seconds;
  return (Number.isFinite(s) && s > 0 ? s : 120) * 1000;
}

function desktopEntry(exec) {
  const q = String(exec).replace(/\\/g, "\\\\").replace(/"/g, '\\"');
  return `[Desktop Entry]\nType=Application\nName=${APP}\nExec="${q}"\nX-GNOME-Autostart-enabled=true\n`;
}

module.exports = { nextDelayMs, desktopEntry, trayCount, trayTooltip, notification, serverLine };
