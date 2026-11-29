const test = require("node:test");
const assert = require("node:assert");
const logic = require("../src/logic");

const item = (key, title) => ({ key, title, project: "proj-a" });
const snap = (extra = {}) => ({
  projects: [{ name: "P", running: [], yours: [item("a", "Alpha"), item("b", "Beta"), item("c", "Gamma")], done: [item("d", "Delta")] }],
  reminders: [{ key: "r", title: "Termin" }],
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
  assert.deepStrictEqual(logic.notification(snap({ new: ["a"] })), { title: "Software-Factory-Watcher", body: "proj-a: Alpha" });
});

test("notification single reminder lookup", () => {
  assert.deepStrictEqual(logic.notification(snap({ new: ["r"] })), { title: "Software-Factory-Watcher", body: "Termin" });
});

test("notification many: first three titles", () => {
  assert.deepStrictEqual(logic.notification(snap({ new: ["a", "b", "c", "r"] })), {
    title: "4 neue Eintr\u00e4ge bei dir",
    body: "proj-a: Alpha \u00b7 proj-a: Beta \u00b7 proj-a: Gamma",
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

test("notification body has project", () => {
  assert.strictEqual(logic.notification(snap({ new: ["b"] })).body, "proj-a: Beta");
  assert.strictEqual(logic.notification(snap({ new: ["r"] })).body, "Termin");
});

test("coreTimeoutMs default and from snapshot", () => {
  assert.strictEqual(logic.coreTimeoutMs({}), 210000);
  assert.strictEqual(logic.coreTimeoutMs(null), 210000);
  assert.strictEqual(logic.coreTimeoutMs({ ssh_timeout_seconds: 20 }), 70000);
  assert.strictEqual(logic.coreTimeoutMs({ ssh_timeout_seconds: 0 }), 210000);
  assert.strictEqual(logic.coreTimeoutMs({ ssh_timeout_seconds: 1.5 }), 210000);
  assert.strictEqual(logic.coreTimeoutMs({ ssh_timeout_seconds: "20" }), 210000);
});

const actSnap = () => ({
  projects: [{
    name: "proj-a",
    running: [],
    yours: [
      { key: "q1", title: "Frage", project: "proj-a", actions: ["answer"], pending: false },
      { key: "t1", title: "Zug", project: "proj-a", actions: ["approve", "suspend"], candidates: ["0.2.0", "0.3.0"] },
      { key: "k1", title: "Aufgabe", project: "proj-a", actions: ["done"] },
      { key: "p1", title: "Wartet", project: "proj-a", actions: ["answer"], pending: true },
    ],
    done: [{ key: "n1", title: "Hinweis", project: "proj-a", actions: ["dismiss"] }],
  }],
  reminders: [],
});

test("findItem finds in all groups, else null", () => {
  assert.strictEqual(logic.findItem(actSnap(), "n1").title, "Hinweis");
  assert.strictEqual(logic.findItem(actSnap(), "nope"), null);
  assert.strictEqual(logic.findItem(null, "q1"), null);
});

test("checkActRequest accepts valid requests", () => {
  const s = actSnap();
  assert.strictEqual(logic.checkActRequest(s, { key: "q1", action: "answer", value: " ja " }).ok, true);
  assert.strictEqual(logic.checkActRequest(s, { key: "q1", action: "answer", value: "x".repeat(2000) }).ok, true);
  assert.strictEqual(logic.checkActRequest(s, { key: "t1", action: "approve", value: "0.3.0" }).item.key, "t1");
  assert.strictEqual(logic.checkActRequest(s, { key: "t1", action: "suspend" }).ok, true);
  assert.strictEqual(logic.checkActRequest(s, { key: "k1", action: "done" }).ok, true);
  assert.strictEqual(logic.checkActRequest(s, { key: "n1", action: "dismiss" }).ok, true);
});

test("checkActRequest refuses bad requests", () => {
  const s = actSnap();
  const bad = (req) => {
    const r = logic.checkActRequest(s, req);
    assert.strictEqual(r.ok, false, JSON.stringify(req));
    assert.ok(typeof r.error === "string" && r.error.length > 0);
  };
  bad({ key: "unknown", action: "done" });
  bad({ key: "", action: "done" });
  bad({ key: "k".repeat(501), action: "done" });
  bad({ key: 5, action: "done" });
  bad({ key: "k1", action: "dismiss" });
  bad({ key: "p1", action: "answer", value: "ja" });
  bad({ key: "q1", action: "answer", value: "   " });
  bad({ key: "q1", action: "answer" });
  bad({ key: "q1", action: "answer", value: "x".repeat(3001) });
  bad({ key: "t1", action: "approve", value: "9.9.9" });
  bad({ key: "t1", action: "approve" });
  bad({ key: "k1", action: "done", value: "x" });
  bad({ key: "t1", action: "suspend", value: "x" });
  bad(null);
});

test("confirmText per action", () => {
  const s = actSnap();
  const c = (key, action, value) => logic.confirmText(logic.findItem(s, key), { key, action, value });
  assert.deepStrictEqual(c("q1", "answer", "ja"), { message: "Antwort an proj-a: \u201eFrage\u201c senden?", detail: "ja" });
  assert.strictEqual(c("q1", "answer", "  ja \n").detail, "ja");
  assert.deepStrictEqual(c("t1", "approve", "0.3.0"), { message: "Zug proj-a: Version 0.3.0 freigeben?", detail: "" });
  assert.deepStrictEqual(c("t1", "suspend"), { message: "Zug proj-a aussetzen?", detail: "" });
  assert.deepStrictEqual(c("k1", "done"), { message: "Aufgabe \u201eAufgabe\u201c als erledigt markieren?", detail: "" });
  assert.deepStrictEqual(c("n1", "dismiss"), { message: "Hinweis \u201eHinweis\u201c wegklicken?", detail: "" });
});

test("serverLines stale while error", () => {
  const snapshot = { generated: "2026-11-28T09:05:00+00:00", servers: [{ name: "s", ok: true, age_seconds: 60 }, { name: "t", ok: true, age_seconds: 60, stale: true }] };
  const fresh = logic.serverLines(snapshot, null);
  assert.deepStrictEqual(fresh, [{ text: "s: Stand vor 1 min", stale: false }, { text: "t: Stand vor 1 min veraltet", stale: true }]);
  const d = new Date(snapshot.generated);
  const hhmm = String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  const stale = logic.serverLines(snapshot, "boom");
  assert.deepStrictEqual(stale.map((l) => l.stale), [true, true]);
  assert.strictEqual(stale[0].text, `s: Stand vor 1 min \u2013 Stand von ${hhmm}`);
  assert.deepStrictEqual(logic.serverLines(null, null), []);
  assert.deepStrictEqual(logic.serverLines(null, "boom"), []);
  const noGen = logic.serverLines({ servers: [{ name: "s", ok: true }] }, "boom");
  assert.deepStrictEqual(noGen, [{ text: "s: Stand unbekannt", stale: true }]);
});

test("busyReason refuses a second act", () => {
  const set = new Set();
  assert.strictEqual(logic.busyReason(set, "k1"), null);
  set.add("k1");
  assert.match(logic.busyReason(set, "k1"), /l\u00e4uft bereits/);
  assert.match(logic.busyReason(set, "k2"), /andere Aktion/);
  set.delete("k1");
  assert.strictEqual(logic.busyReason(set, "k2"), null);
});

test("isTrustedFrame accepts only the main frame with the expected url", () => {
  const main = { url: "file:///app/window/index.html" };
  assert.strictEqual(logic.isTrustedFrame(main, main, "file:///app/window/index.html"), true);
  assert.strictEqual(logic.isTrustedFrame({ url: main.url }, main, main.url), false);
  assert.strictEqual(logic.isTrustedFrame(main, main, "file:///other.html"), false);
  assert.strictEqual(logic.isTrustedFrame(null, main, main.url), false);
});

const stage3 = () => ({
  projects: [{
    name: "proj-a",
    running: [{ key: "sv", title: "Supervisor", project: "proj-a", actions: ["note"] }],
    yours: [
      { key: "rv", kind: "review", title: "Abnahme s1: Titel", project: "proj-a", actions: ["accept", "remarks"], images: [{ name: "01.png", caption: "Start" }, { name: "02.png", caption: "Ende" }] },
      { key: "ap", title: "Freigabe w1-a", project: "proj-a", actions: ["grant", "reject"], ref: { short: "w1-a" } },
      { key: "tk", title: "Aufgabe", project: "proj-a", actions: ["done"], link: "https://example.org/t/1" },
    ],
    done: [],
    info: [{ key: "in", title: "Hinweis", project: "proj-a", actions: [] }],
  }],
  reminders: [],
});

test("findItem sees info group", () => {
  assert.strictEqual(logic.findItem(stage3(), "in").title, "Hinweis");
  assert.deepStrictEqual(logic.GROUPS, ["running", "yours", "done", "info"]);
  assert.strictEqual(logic.titleByKey(stage3()).get("in"), "proj-a: Hinweis");
});

test("checkActRequest remarks needs known image and text", () => {
  const s = stage3();
  const r = (o) => logic.checkActRequest(s, { key: "rv", action: "remarks", value: JSON.stringify(o) });
  assert.strictEqual(r({ general: "ok", images: {} }).ok, true);
  assert.strictEqual(r({ general: "", images: { "02.png": "zu dunkel" } }).ok, true);
  assert.strictEqual(r({ general: "", images: { "09.png": "x" } }).ok, false);
  assert.strictEqual(r({ general: " ", images: { "01.png": "" } }).ok, false);
  assert.strictEqual(r({ general: "x".repeat(1001), images: {} }).ok, false);
  assert.strictEqual(r({ general: "x".repeat(1000), images: {} }).ok, true);
  assert.strictEqual(r({ general: "a", other: 1 }).ok, false);
  assert.strictEqual(logic.checkActRequest(s, { key: "rv", action: "remarks", value: "{" }).ok, false);
  assert.strictEqual(logic.checkActRequest(s, { key: "rv", action: "remarks" }).ok, false);
});

test("checkActRequest accept, grant, reject, note", () => {
  const s = stage3();
  assert.strictEqual(logic.checkActRequest(s, { key: "rv", action: "accept" }).ok, true);
  assert.strictEqual(logic.checkActRequest(s, { key: "rv", action: "accept", value: "x" }).ok, false);
  assert.strictEqual(logic.checkActRequest(s, { key: "ap", action: "grant" }).ok, true);
  assert.strictEqual(logic.checkActRequest(s, { key: "ap", action: "grant", value: "x" }).ok, false);
  assert.strictEqual(logic.checkActRequest(s, { key: "ap", action: "reject", value: "nein" }).ok, true);
  assert.strictEqual(logic.checkActRequest(s, { key: "ap", action: "reject", value: "  " }).ok, false);
  assert.strictEqual(logic.checkActRequest(s, { key: "ap", action: "reject", value: "x".repeat(3001) }).ok, false);
  assert.strictEqual(logic.checkActRequest(s, { key: "sv", action: "note", value: "x".repeat(2000) }).ok, true);
  assert.strictEqual(logic.checkActRequest(s, { key: "sv", action: "note", value: "" }).ok, false);
});

test("confirmText grant names the row and the local commit", () => {
  const s = stage3();
  const c = (key, action, value) => logic.confirmText(logic.findItem(s, key), { key, action, value });
  assert.deepStrictEqual(c("ap", "grant"), {
    message: "proj-a: Zeile w1-a freigeben?",
    detail: "Der Server tr\u00e4gt die Freigabe in den Wellenplan ein und committet ihn lokal.",
  });
  assert.deepStrictEqual(c("ap", "reject", " nein "), { message: "proj-a: Zeile w1-a ablehnen?", detail: "nein" });
  assert.deepStrictEqual(c("sv", "note", "hi"), { message: "Nachricht an den Supervisor von proj-a senden?", detail: "hi" });
  assert.deepStrictEqual(c("rv", "accept"), { message: "Abnahme proj-a: \u201eAbnahme s1: Titel\u201c abnehmen?", detail: "" });
  const rem = c("rv", "remarks", JSON.stringify({ general: "gen", images: { "01.png": "a" } }));
  assert.strictEqual(rem.message, "Anmerkungen zu \u201eAbnahme s1: Titel\u201c an den Strang senden?");
  assert.strictEqual(rem.detail, "gen\n01.png: a");
});

test("checkImageRequest needs a review item and a listed name", () => {
  const s = stage3();
  assert.strictEqual(logic.checkImageRequest(s, { key: "rv", name: "02.png" }).ok, true);
  assert.strictEqual(logic.checkImageRequest(s, { key: "rv", name: "../x.png" }).ok, false);
  assert.strictEqual(logic.checkImageRequest(s, { key: "ap", name: "01.png" }).ok, false);
  assert.strictEqual(logic.checkImageRequest(s, { key: "nope", name: "01.png" }).ok, false);
});

test("checkLink accepts only the item's https link", () => {
  const s = stage3();
  assert.deepStrictEqual(logic.checkLink(s, { key: "tk", url: "https://example.org/t/1" }), { ok: true, url: "https://example.org/t/1" });
  assert.strictEqual(logic.checkLink(s, { key: "tk", url: "https://example.org/other" }).ok, false);
  assert.strictEqual(logic.checkLink(s, { key: "rv", url: "https://example.org/t/1" }).ok, false);
  const bad = stage3();
  bad.projects[0].yours[2].link = "http://example.org/t/1";
  assert.strictEqual(logic.checkLink(bad, { key: "tk", url: "http://example.org/t/1" }).ok, false);
});

test("answer, reject and note are limited in UTF-8 bytes", () => {
  const s = stage3();
  const ue = "\u00fc";
  assert.strictEqual(logic.checkActRequest(s, { key: "ap", action: "reject", value: ue.repeat(1500) }).ok, true);
  assert.strictEqual(logic.checkActRequest(s, { key: "ap", action: "reject", value: ue.repeat(1501) }).ok, false);
  assert.strictEqual(logic.checkActRequest(s, { key: "sv", action: "note", value: ue.repeat(1501) }).ok, false);
  const a = actSnap();
  assert.strictEqual(logic.checkActRequest(a, { key: "q1", action: "answer", value: ue.repeat(1501) }).ok, false);
});

test("window shows the task priority the server sends", () => {
  const src = require("node:fs").readFileSync(require("node:path").join(__dirname, "../src/window/window.js"), "utf8");
  assert.ok(src.includes('i.priority === "high"'));
  assert.ok(!src.includes('i.priority === "hoch"'));
});

test("opensWindow is true only when the window was hidden or minimized", () => {
  assert.strictEqual(logic.opensWindow({ visible: false, minimized: false }), true);
  assert.strictEqual(logic.opensWindow({ visible: true, minimized: true }), true);
  assert.strictEqual(logic.opensWindow({ visible: true, minimized: false }), false);
});
