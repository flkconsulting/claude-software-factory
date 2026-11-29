const test = require("node:test");
const assert = require("node:assert");
const view = require("../src/window/view");

const snap = {
  projects: [
    {
      name: "proj-a",
      yours: [
        { key: "a1", kind: "task", title: "A1", since: "2026-11-29T10:00:00Z" },
        { key: "a2", kind: "question", title: "A2", since: "2026-11-29T09:00:00Z" },
        { key: "a3", kind: "review", title: "A3", priority: "high", since: "2026-11-29T11:00:00Z" },
        { key: "a4", kind: "notice", title: "A4" },
      ],
      running: [{ key: "r1", kind: "strand", title: "R1", project: "proj-a" }],
      info: [],
      board: { tomorrow: ["Release"] },
    },
    { name: "proj-b", yours: [{ key: "b1", kind: "approval", title: "B1", project: "proj-b", ref: { short: "w2" } }], done: [] },
  ],
  reminders: [{ key: "m1", kind: "reminder", title: "Termin", project: null }],
  notes: ["Hinweis eins"],
};

test("tabs in fixed order with German labels", () => {
  assert.deepStrictEqual(view.TABS.map((t) => t.id), ["yours", "running", "done", "info", "reminders"]);
  assert.deepStrictEqual(view.TABS.map((t) => t.label), ["Bei dir", "L\u00e4uft", "Fertig", "Info", "Termine"]);
});

test("yours: high priority first, then oldest, items without time last", () => {
  assert.deepStrictEqual(view.tabItems(snap, "yours", null).map((i) => i.key), ["a3", "a2", "a1", "a4", "b1"]);
});

test("missing project is filled from the project without changing the snapshot", () => {
  assert.strictEqual(view.tabItems(snap, "yours", null).find((i) => i.key === "a1").project, "proj-a");
  assert.strictEqual(snap.projects[0].yours[0].project, undefined);
});

test("project filter keeps only that project", () => {
  assert.deepStrictEqual(view.tabItems(snap, "yours", "proj-b").map((i) => i.key), ["b1"]);
});

test("info holds tomorrow lines and notes; notes stay under a filter", () => {
  assert.deepStrictEqual(view.tabItems(snap, "info", "proj-b").map((i) => i.title), ["Hinweis eins"]);
  const all = view.tabItems(snap, "info", null).map((i) => i.title);
  assert.ok(all.includes("Morgen: Release"));
  assert.ok(all.includes("Hinweis eins"));
});

test("reminders without project stay under a filter", () => {
  assert.strictEqual(view.tabItems(snap, "reminders", "proj-a").length, 1);
});

test("tabCounts counts every tab", () => {
  assert.deepStrictEqual(view.tabCounts(snap, null), { yours: 5, running: 1, done: 0, info: 2, reminders: 1 });
});

test("effectiveProject falls back to all for unknown projects", () => {
  assert.strictEqual(view.effectiveProject(snap, "proj-a"), "proj-a");
  assert.strictEqual(view.effectiveProject(snap, "proj-x"), null);
  assert.strictEqual(view.effectiveProject(snap, null), null);
  assert.strictEqual(view.effectiveProject(null, "proj-a"), null);
});

test("kindLabel names known kinds and falls back to Hinweis", () => {
  assert.strictEqual(view.kindLabel("review"), "Abnahme");
  assert.strictEqual(view.kindLabel("train"), "Zugfrage");
  assert.strictEqual(view.kindLabel("xyz"), "Hinweis");
  assert.strictEqual(view.kindLabel(undefined), "Hinweis");
});

test("refLabel shows strand or wave-plan row", () => {
  assert.strictEqual(view.refLabel({ ref: { strand: "s1" } }), "Strang s1");
  assert.strictEqual(view.refLabel({ ref: { short: "w2" } }), "Zeile w2");
  assert.strictEqual(view.refLabel({}), "");
  assert.strictEqual(view.refLabel({ kind: "question", ref: { id: "s1-1" } }), "Frage s1-1");
  assert.strictEqual(view.refLabel({ kind: "train", ref: { id: "train-2026-11-30-3" } }), "Frage train-2026-11-30-3");
  assert.strictEqual(view.refLabel({ kind: "task", ref: { id: "t1" } }), "");
  assert.strictEqual(view.refLabel({ kind: "question", ref: { strand: "s1", id: "s1-1" } }), "Strang s1");
});

test("null snapshot gives empty lists", () => {
  assert.deepStrictEqual(view.tabItems(null, "yours", null), []);
  assert.deepStrictEqual(view.projectNames(null), []);
});

test("tabCounts leaves out pending items like the tray count", () => {
  const s = { projects: [{ name: "proj-a", yours: [{ key: "x", title: "X" }, { key: "y", title: "Y", pending: true }] }] };
  assert.strictEqual(view.tabCounts(s, null).yours, 1);
  assert.strictEqual(view.tabItems(s, "yours", null).length, 2);
});
