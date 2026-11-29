const test = require("node:test");
const assert = require("node:assert");
const path = require("node:path");
const { EventEmitter } = require("node:events");
const { PassThrough } = require("node:stream");
const core = require("../src/core");

function fakeSpawn(script) {
  const calls = [];
  const spawn = (cmd, args, opts) => {
    const p = new EventEmitter();
    p.stdout = new PassThrough();
    p.stderr = new PassThrough();
    p.killed = false;
    p.kill = () => { p.killed = true; p.emit("close", null); };
    calls.push({ cmd, args, opts, p });
    setImmediate(() => script(p));
    return p;
  };
  spawn.calls = calls;
  return spawn;
}

test("ok JSON", async () => {
  const spawn = fakeSpawn((p) => { p.stdout.write('{"counts":{"yours":1,"reminders":0}}'); p.stdout.end(); p.emit("close", 0); });
  const r = await core.runSnapshot({ python: "py", root: "/r", spawn });
  assert.deepStrictEqual(r, { ok: true, snapshot: { counts: { yours: 1, reminders: 0 } } });
  assert.strictEqual(spawn.calls[0].cmd, "py");
  assert.deepStrictEqual(spawn.calls[0].args, ["-m", "sf_status", "watch", "snapshot"]);
  assert.strictEqual(spawn.calls[0].opts.cwd, "/r");
});

test("PYTHONPATH set to root/scripts, env preserved", async () => {
  const spawn = fakeSpawn((p) => { p.stdout.write("{}"); p.emit("close", 0); });
  await core.runSnapshot({ python: "py", root: "/r", spawn });
  assert.strictEqual(spawn.calls[0].opts.env.PYTHONPATH, path.join("/r", "scripts"));
  const env = spawn.calls[0].opts.env;
  // Windows keeps the key as "Path"; process.env looks it up case-insensitively, a plain copy does not.
  const pathKey = Object.keys(env).find((k) => k.toUpperCase() === "PATH");
  assert.ok(env[pathKey].endsWith(process.env.PATH));
  assert.strictEqual(spawn.calls[0].opts.env.PYTHONUTF8, "1");
});

test("non-zero exit gives last stderr line", async () => {
  const spawn = fakeSpawn((p) => { p.stderr.write("first\nlast line\n"); p.emit("close", 2); });
  const r = await core.runSnapshot({ python: "py", root: "/r", spawn });
  assert.deepStrictEqual(r, { ok: false, error: "last line" });
});

test("non-zero exit without stderr still errors", async () => {
  const spawn = fakeSpawn((p) => { p.emit("close", 3); });
  const r = await core.runSnapshot({ python: "py", root: "/r", spawn });
  assert.strictEqual(r.ok, false);
  assert.ok(r.error.length > 0);
});

test("ENOENT spawn error", async () => {
  const spawn = fakeSpawn((p) => { const e = new Error("spawn nope ENOENT"); e.code = "ENOENT"; p.emit("error", e); });
  const r = await core.runSnapshot({ python: "nope", root: "/r", spawn });
  assert.deepStrictEqual(r, { ok: false, error: "python nicht gefunden: nope" });
});

test("synchronous throw from spawn", async () => {
  const spawn = () => { throw new Error("x"); };
  const r = await core.runSnapshot({ python: "nope", root: "/r", spawn });
  assert.deepStrictEqual(r, { ok: false, error: "python nicht gefunden: nope" });
});

test("timeout kills", async () => {
  const spawn = fakeSpawn(() => {});
  const r = await core.runSnapshot({ python: "py", root: "/r", timeoutMs: 20, spawn });
  assert.strictEqual(spawn.calls[0].p.killed, true);
  assert.strictEqual(r.ok, false);
  assert.match(r.error, /Zeit\u00fcberschreitung/);
});

test("bad JSON", async () => {
  const spawn = fakeSpawn((p) => { p.stdout.write("not json"); p.emit("close", 0); });
  const r = await core.runSnapshot({ python: "py", root: "/r", spawn });
  assert.deepStrictEqual(r, { ok: false, error: "Kern lieferte kein JSON" });
});

test("coreRoot", () => {
  assert.strictEqual(core.coreRoot({ packaged: true, resourcesPath: "/res", appDir: "/a/watcher" }), path.join("/res", "core"));
  assert.strictEqual(core.coreRoot({ packaged: false, resourcesPath: "/res", appDir: "/a/watcher" }), path.resolve("/a/watcher", ".."));
});

test("pythonPath", () => {
  assert.strictEqual(core.pythonPath({}), "python3");
  assert.strictEqual(core.pythonPath({ SF_WATCHER_PYTHON: "/x/py" }), "/x/py");
});

test("childEnv prefixes Homebrew paths on darwin and linux only", () => {
  const d = core.childEnv({ PATH: "/usr/bin:/bin" }, "/r", "darwin");
  assert.strictEqual(d.PATH, ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin:/bin"].join(path.delimiter));
  assert.strictEqual(core.childEnv({ PATH: "/usr/bin" }, "/r", "linux").PATH.split(path.delimiter)[0], "/opt/homebrew/bin");
  assert.strictEqual(core.childEnv({ PATH: "C:\\x" }, "/r", "win32").PATH, "C:\\x");
  assert.strictEqual(core.childEnv({}, "/r", "darwin").PATH, ["/opt/homebrew/bin", "/usr/local/bin"].join(path.delimiter));
  assert.strictEqual(core.childEnv({}, "/r", "win32").PYTHONUTF8, "1");
});

test("multibyte umlaut split across chunks survives", async () => {
  const buf = Buffer.from('{"t":"\u00e4"}'.replace("\\u00e4", "\u00e4"), "utf8");
  const i = buf.indexOf(0xc3) + 1;
  const spawn = fakeSpawn((p) => { p.stdout.write(buf.subarray(0, i)); p.stdout.write(buf.subarray(i)); p.emit("close", 0); });
  const r = await core.runSnapshot({ python: "py", root: "/r", spawn });
  assert.strictEqual(r.snapshot.t, "\u00e4");
});

test("runAct passes value on stdin, not argv", async () => {
  let stdin = "";
  const spawn = fakeSpawn((p) => { p.stdout.write('{"ok":true,"message":"gesendet"}'); p.stdout.end(); p.emit("close", 0); });
  const wrapped = (cmd, args, opts) => {
    const p = spawn(cmd, args, opts);
    p.stdin = new PassThrough();
    p.stdin.on("data", (d) => { stdin += d; });
    return p;
  };
  const r = await core.runAct({ python: "py", root: "/r", key: "k1", action: "answer", value: "ja $(rm -rf ~) \u00e4", spawn: wrapped });
  assert.deepStrictEqual(r, { ok: true, message: "gesendet" });
  const { args, opts } = spawn.calls[0];
  assert.deepStrictEqual(args, ["-m", "sf_status", "watch", "act", "--key", "k1", "--action", "answer", "--value-stdin"]);
  assert.ok(!args.join(" ").includes("rm -rf"));
  assert.strictEqual(stdin, "ja $(rm -rf ~) \u00e4");
  assert.strictEqual(opts.cwd, "/r");
  assert.notStrictEqual(opts.shell, true);
  assert.strictEqual(opts.env.PYTHONPATH, path.join("/r", "scripts"));
});

test("runAct without value has no --value-stdin and closes stdin", async () => {
  let ended = false;
  const spawn = fakeSpawn((p) => { p.stdout.write('{"ok":false,"message":"nein"}'); p.emit("close", 0); });
  const wrapped = (cmd, args, opts) => {
    const p = spawn(cmd, args, opts);
    p.stdin = new PassThrough();
    p.stdin.on("end", () => { ended = true; });
    p.stdin.resume();
    return p;
  };
  const r = await core.runAct({ python: "py", root: "/r", key: "k1", action: "done", spawn: wrapped });
  assert.deepStrictEqual(r, { ok: false, message: "nein" });
  assert.ok(!spawn.calls[0].args.includes("--value-stdin"));
  assert.strictEqual(ended, true);
});

test("runAct returns parsed result; bad output and exit are errors", async () => {
  const ok = fakeSpawn((p) => { p.stdout.write('{"ok":true,"message":"m"}'); p.emit("close", 0); });
  assert.deepStrictEqual(await core.runAct({ python: "py", root: "/r", key: "k", action: "done", spawn: ok }), { ok: true, message: "m" });
  const junk = fakeSpawn((p) => { p.stdout.write("nope"); p.emit("close", 0); });
  const r1 = await core.runAct({ python: "py", root: "/r", key: "k", action: "done", spawn: junk });
  assert.strictEqual(r1.ok, false);
  assert.ok(r1.message.length > 0);
  const bad = fakeSpawn((p) => { p.stderr.write("kaputt\n"); p.emit("close", 1); });
  assert.deepStrictEqual(await core.runAct({ python: "py", root: "/r", key: "k", action: "done", spawn: bad }), { ok: false, message: "kaputt" });
});

test("runAct timeout", async () => {
  const spawn = fakeSpawn(() => { /* never answers */ });
  const r = await core.runAct({ python: "py", root: "/r", key: "k", action: "done", timeoutMs: 20, spawn });
  assert.strictEqual(r.ok, false);
  assert.match(r.message, /Zeit\u00fcberschreitung/);
  assert.strictEqual(spawn.calls[0].p.killed, true);
});

test("runAct ENOENT and EACCES", async () => {
  const mk = (code) => fakeSpawn((p) => { const e = new Error("x"); e.code = code; p.emit("error", e); });
  assert.deepStrictEqual(await core.runAct({ python: "nope", root: "/r", key: "k", action: "done", spawn: mk("ENOENT") }), { ok: false, message: "python nicht gefunden: nope" });
  assert.deepStrictEqual(await core.runAct({ python: "py", root: "/r", key: "k", action: "done", spawn: mk("EACCES") }), { ok: false, message: "Kern nicht startbar: EACCES" });
});

test("EACCES spawn error says Kern nicht startbar", async () => {
  const spawn = fakeSpawn((p) => { const e = new Error("x"); e.code = "EACCES"; p.emit("error", e); });
  const r = await core.runSnapshot({ python: "py", root: "/r", spawn });
  assert.deepStrictEqual(r, { ok: false, error: "Kern nicht startbar: EACCES" });
});

test("runImage parses {ok, path}", async () => {
  const spawn = fakeSpawn((p) => { p.stdout.write('{"ok": true, "path": "/c/01.png"}'); p.stdout.end(); p.emit("close", 0); });
  const r = await core.runImage({ python: "py", root: "/r", key: "k", name: "01.png", spawn });
  assert.deepStrictEqual(r, { ok: true, path: "/c/01.png" });
  assert.deepStrictEqual(spawn.calls[0].args, ["-m", "sf_status", "watch", "image", "--key", "k", "--name", "01.png"]);
  const bad = fakeSpawn((p) => { p.stdout.write('{"ok": false, "message": "weg"}'); p.emit("close", 0); });
  assert.deepStrictEqual(await core.runImage({ python: "py", root: "/r", key: "k", name: "01.png", spawn: bad }), { ok: false, message: "weg" });
  const junk = fakeSpawn((p) => { p.stdout.write("x"); p.emit("close", 0); });
  assert.strictEqual((await core.runImage({ python: "py", root: "/r", key: "k", name: "01.png", spawn: junk })).ok, false);
  const nopath = fakeSpawn((p) => { p.stdout.write('{"ok": true}'); p.emit("close", 0); });
  assert.strictEqual((await core.runImage({ python: "py", root: "/r", key: "k", name: "01.png", spawn: nopath })).ok, false);
});
