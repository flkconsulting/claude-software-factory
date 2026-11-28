const test = require("node:test");
const assert = require("node:assert");
const logic = require("../src/logic");

const item = (key, title) => ({ key, title });
const snap = (extra = {}) => ({
  projects: [{ name: "P", running: [], yours: [item("a", "Alpha"), item("b", "Beta"), item("c", "Gamma")], done: [item("d", "Delta")] }],
  reminders: [item("r", "Termin")],
  servers: [],
  counts: { yours: 3, reminders: 1 },
  new: [],
  ...extra,
});

test("trayCount sums yours and reminders", () => {
  assert.strictEqual(logic.trayCount(snap()), 4);
  assert.strictEqual(logic.trayCount(null), 0);
  assert.strictEqual(logic.trayCount(undefined), 0);
});

test("trayTooltip", () => {
  assert.strictEqual(logic.trayTooltip({ counts: { yours: 3, reminders: 0 } }), "Software-Factory-Watcher: 3 bei dir");
  assert.strictEqual(logic.trayTooltip(null, "boom"), "Software-Factory-Watcher: Fehler \u2013 boom");
});

test("notification null for no new", () => {
  assert.strictEqual(logic.notification(snap()), null);
  assert.strictEqual(logic.notification(null), null);
});

test("notification single", () => {
  assert.deepStrictEqual(logic.notification(snap({ new: ["a"] })), { title: "Software-Factory-Watcher", body: "Alpha" });
});

test("notification single reminder lookup", () => {
  assert.deepStrictEqual(logic.notification(snap({ new: ["r"] })), { title: "Software-Factory-Watcher", body: "Termin" });
});

test("notification many: first three titles", () => {
  assert.deepStrictEqual(logic.notification(snap({ new: ["a", "b", "c", "r"] })), {
    title: "4 neue Eintr\u00e4ge bei dir",
    body: "Alpha \u00b7 Beta \u00b7 Gamma",
  });
});

test("serverLine ok / stale / unreachable", () => {
  assert.strictEqual(logic.serverLine({ name: "s", ok: true, age_seconds: 125 }), "s: Stand vor 2 min");
  assert.strictEqual(logic.serverLine({ name: "s", ok: true, age_seconds: 600, stale: true }), "s: Stand vor 10 min veraltet");
  assert.strictEqual(logic.serverLine({ name: "s", ok: true }), "s: Stand unbekannt");
  assert.strictEqual(logic.serverLine({ name: "s", ok: true, age_seconds: -5 }), "s: Stand vor 0 min");
  assert.strictEqual(logic.serverLine({ name: "s", ok: false }), "s: nicht erreichbar");
  assert.strictEqual(logic.serverLine({ name: "s", ok: false, error: "timeout" }), "s: nicht erreichbar: timeout");
});

test("serverLine failed with cache", () => {
  assert.strictEqual(
    logic.serverLine({ name: "s", ok: false, error: "x", age_seconds: 300 }),
    "s: nicht erreichbar: x \u2013 Stand vor 5 min veraltet"
  );
  assert.strictEqual(
    logic.serverLine({ name: "s", ok: false, age_seconds: 61 }),
    "s: nicht erreichbar \u2013 Stand vor 1 min veraltet"
  );
});

test("serverLine attention suffix", () => {
  const suffix = " \u2013 ohne laufende Str\u00e4nge (sf-status zu alt)";
  assert.strictEqual(logic.serverLine({ name: "s", ok: true, age_seconds: 60, format: "attention" }), "s: Stand vor 1 min" + suffix);
  assert.strictEqual(logic.serverLine({ name: "s", ok: false, format: "attention" }), "s: nicht erreichbar" + suffix);
});

test("nextDelayMs uses interval_seconds, default 120 s", () => {
  assert.strictEqual(logic.nextDelayMs({ interval_seconds: 30 }), 30000);
  assert.strictEqual(logic.nextDelayMs(null), 120000);
  assert.strictEqual(logic.nextDelayMs({}), 120000);
  assert.strictEqual(logic.nextDelayMs({ interval_seconds: 0 }), 120000);
  assert.strictEqual(logic.nextDelayMs({ interval_seconds: "x" }), 120000);
});

test("desktopEntry quotes the executable path", () => {
  const t = logic.desktopEntry("/opt/My App/watcher");
  assert.match(t, /^\[Desktop Entry\]\n/);
  assert.match(t, /\nType=Application\n/);
  assert.match(t, /\nName=Software-Factory-Watcher\n/);
  assert.match(t, /\nExec="\/opt\/My App\/watcher"\n/);
  assert.ok(t.endsWith("\n"));
});
