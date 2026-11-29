"use strict";
const path = require("node:path");
const childProcess = require("node:child_process");

function coreRoot({ packaged, resourcesPath, appDir }) {
  return packaged ? path.join(resourcesPath, "core") : path.resolve(appDir, "..");
}

function pythonPath(env) {
  return env.SF_WATCHER_PYTHON || "python3";
}

function childEnv(env, root, platform = process.platform) {
  const out = { ...env, PYTHONPATH: path.join(root, "scripts"), PYTHONUTF8: "1" };
  if (platform === "darwin" || platform === "linux") {
    // Finder/login-started apps get a bare PATH where python3 is the old system one.
    out.PATH = ["/opt/homebrew/bin", "/usr/local/bin", env.PATH].filter(Boolean).join(path.delimiter);
  }
  return out;
}

function spawnFailure(e, python) {
  const code = e && e.code;
  return !code || code === "ENOENT" ? `python nicht gefunden: ${python}` : `Kern nicht startbar: ${code}`;
}

// Shared by runSnapshot and runAct. Resolves {ok:true, out} or {ok:false, error}. Never uses a shell.
function runCore({ python, root, args, stdin, timeoutMs, timeoutText, spawn }) {
  return new Promise((resolve) => {
    let done = false;
    let timer = null;
    const finish = (r) => {
      if (done) return;
      done = true;
      if (timer) clearTimeout(timer);
      resolve(r);
    };

    let child;
    try {
      child = spawn(python, ["-m", "sf_status", ...args], {
        cwd: root,
        env: childEnv(process.env, root),
      });
    } catch (e) {
      finish({ ok: false, error: spawnFailure(e, python) });
      return;
    }

    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    let out = "";
    let err = "";
    child.stdout.on("data", (d) => { out += d; });
    child.stderr.on("data", (d) => { err += d; });
    child.on("error", (e) => finish({ ok: false, error: spawnFailure(e, python) }));
    child.on("close", (code) => {
      if (done) return;
      if (code !== 0) {
        const lines = err.split("\n").map((l) => l.trim()).filter(Boolean);
        finish({ ok: false, error: lines.length ? lines[lines.length - 1] : `Kern beendet mit Code ${code}` });
        return;
      }
      finish({ ok: true, out });
    });
    if (stdin !== undefined && child.stdin) {
      child.stdin.on("error", () => { /* the exit code reports the failure */ });
      child.stdin.end(stdin, "utf8");
    }
    timer = setTimeout(() => {
      finish({ ok: false, error: timeoutText });
      try { child.kill(); } catch (_e) { /* already gone */ }
    }, timeoutMs);
  });
}

async function runSnapshot({ python, root, timeoutMs = 150000, spawn = childProcess.spawn }) {
  const r = await runCore({
    python, root, args: ["watch", "snapshot"], timeoutMs, spawn,
    timeoutText: "Zeit\u00fcberschreitung beim Lesen des Kerns",
  });
  if (!r.ok) return r;
  try {
    return { ok: true, snapshot: JSON.parse(r.out) };
  } catch (_e) {
    return { ok: false, error: "Kern lieferte kein JSON" };
  }
}

// The value travels on stdin only, never in argv. Resolves {ok, message}.
async function runAct({ python, root, key, action, value, timeoutMs = 120000, spawn = childProcess.spawn }) {
  const args = ["watch", "act", "--key", key, "--action", action];
  if (value !== undefined && value !== null) args.push("--value-stdin");
  const r = await runCore({
    python, root, args, timeoutMs, spawn,
    stdin: value === undefined || value === null ? "" : String(value),
    timeoutText: "Zeit\u00fcberschreitung beim Warten auf den Kern",
  });
  if (!r.ok) return { ok: false, message: r.error };
  try {
    const j = JSON.parse(r.out);
    if (j && typeof j.ok === "boolean" && typeof j.message === "string") return { ok: j.ok, message: j.message };
  } catch (_e) { /* fall through */ }
  return { ok: false, message: "Kern lieferte kein JSON" };
}

// Fetches one review image into the core's cache (read only). Resolves {ok, path} or {ok:false, message}.
async function runImage({ python, root, key, name, timeoutMs = 90000, spawn = childProcess.spawn }) {
  const r = await runCore({
    python, root, args: ["watch", "image", "--key", key, "--name", name], timeoutMs, spawn,
    timeoutText: "Zeit\u00fcberschreitung beim Laden des Bildes",
  });
  if (!r.ok) return { ok: false, message: r.error };
  try {
    const j = JSON.parse(r.out);
    if (j && j.ok === true && typeof j.path === "string" && j.path) return { ok: true, path: j.path };
    if (j && j.ok === false && typeof j.message === "string") return { ok: false, message: j.message };
  } catch (_e) { /* fall through */ }
  return { ok: false, message: "Kern lieferte kein JSON" };
}

module.exports = { coreRoot, pythonPath, childEnv, runSnapshot, runAct, runImage };
