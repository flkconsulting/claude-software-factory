"use strict";
// Pure helpers for the window: tabs, kind labels, sorting, project filter.
// Loaded by index.html as window.WatcherView and by the tests via require.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.WatcherView = api;
})(typeof self !== "undefined" ? self : this, function () {
  const TABS = [
    { id: "yours", label: "Bei dir" },
    { id: "running", label: "L\u00e4uft" },
    { id: "done", label: "Fertig" },
    { id: "info", label: "Info" },
    { id: "reminders", label: "Termine" },
  ];

  const KINDS = {
    question: "Frage", train: "Zugfrage", review: "Abnahme", approval: "Freigabe",
    task: "Aufgabe", notice: "Mitteilung", ticket: "Fehler", local: "Lokaler Schritt",
    strand: "Strang", supervisor: "Supervisor", chat: "Chat", reminder: "Termin",
  };

  function kindLabel(kind) {
    return Object.prototype.hasOwnProperty.call(KINDS, kind) ? KINDS[kind] : "Hinweis";
  }

  function refLabel(item) {
    const ref = (item && item.ref) || {};
    if (ref.strand) return `Strang ${ref.strand}`;
    if (ref.short) return `Zeile ${ref.short}`;
    if ((item.kind === "question" || item.kind === "train") && ref.id) return `Frage ${ref.id}`;
    return "";
  }

  function projects(snapshot) {
    return (snapshot && Array.isArray(snapshot.projects)) ? snapshot.projects : [];
  }

  function projectNames(snapshot) {
    return projects(snapshot).map((p) => p.name).filter((n) => typeof n === "string" && n);
  }

  function effectiveProject(snapshot, project) {
    return project !== null && projectNames(snapshot).includes(project) ? project : null;
  }

  function list(v) {
    return Array.isArray(v) ? v : [];
  }

  function rank(i) {
    return i.priority === "high" ? 0 : 1;
  }

  function byUrgency(a, b) {
    const r = rank(a) - rank(b);
    if (r) return r;
    const sa = typeof a.since === "string" && a.since ? a.since : null;
    const sb = typeof b.since === "string" && b.since ? b.since : null;
    if (sa && sb) return sa < sb ? -1 : sa > sb ? 1 : 0;
    if (sa) return -1;
    if (sb) return 1;
    return 0;
  }

  function tabItems(snapshot, tab, project) {
    let out = [];
    if (tab === "reminders") {
      out = list(snapshot && snapshot.reminders).slice();
    } else {
      for (const p of projects(snapshot)) {
        for (const i of list(p[tab])) out.push(i.project ? i : { ...i, project: p.name });
        if (tab === "info") {
          list(p.board && p.board.tomorrow).forEach((t, n) => {
            out.push({ key: `tomorrow/${p.name}/${n}`, kind: "tomorrow", project: p.name, title: `Morgen: ${t}` });
          });
        }
      }
      if (tab === "info") {
        list(snapshot && snapshot.notes).forEach((t, n) => {
          out.push({ key: `note/${n}`, kind: "note", project: null, title: String(t) });
        });
      }
    }
    if (project !== null && project !== undefined) out = out.filter((i) => !i.project || i.project === project);
    if (tab === "yours") out.sort(byUrgency);
    return out;
  }

  function tabCounts(snapshot, project) {
    const c = {};
    // Like counts.yours on the server: entries already sent and waiting are not counted.
    for (const t of TABS) c[t.id] = tabItems(snapshot, t.id, project).filter((i) => !i.pending).length;
    return c;
  }

  return { TABS, kindLabel, refLabel, projectNames, effectiveProject, tabItems, tabCounts };
});
