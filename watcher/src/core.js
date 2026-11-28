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

function runSnapshot({ python, root, timeoutMs = 150000, spawn = childProcess.spawn }) {
  return new Promise((resolve) => {
    let done = false;
    let timer = null;
    const finish = (r) => {
      if (done) return;
      done = true;
      if (timer) clearTimeout(timer);
      resolve(r);
    };
    const notFound = () => finish({ ok: false, error: `python nicht gefunden: ${python}` });

    let child;
    try {
      child = spawn(python, ["-m", "sf_status", "watch", "snapshot"], {
        cwd: root,
        env: childEnv(process.env, root),
      });
    } catch (_e) {
      notFound();
      return;
    }

    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    let out = "";
    let err = "";
    child.stdout.on("data", (d) => { out += d; });
    child.stderr.on("data", (d) => { err += d; });
    child.on("error", () => notFound());
    child.on("close", (code) => {
      if (done) return;
      if (code !== 0) {
        const lines = err.split("\n").map((l) => l.trim()).filter(Boolean);
        finish({ ok: false, error: lines.length ? lines[lines.length - 1] : `Kern beendet mit Code ${code}` });
        return;
      }
      try {
        finish({ ok: true, snapshot: JSON.parse(out) });
      } catch (_e) {
        finish({ ok: false, error: "Kern lieferte kein JSON" });
      }
    });
    timer = setTimeout(() => {
      finish({ ok: false, error: "Zeit\u00fcberschreitung beim Lesen des Kerns" });
      try { child.kill(); } catch (_e) { /* already gone */ }
    }, timeoutMs);
  });
}

module.exports = { coreRoot, pythonPath, childEnv, runSnapshot };
