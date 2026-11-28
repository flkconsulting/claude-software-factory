"use strict";
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");
const { pathToFileURL } = require("node:url");
const { app, BrowserWindow, Tray, Menu, Notification, ipcMain, nativeImage, dialog, clipboard } = require("electron");
const logic = require("./logic");
const core = require("./core");

const ASSETS = path.join(__dirname, "..", "assets");
const DESKTOP_FILE = path.join(os.homedir(), ".config", "autostart", "software-factory-watcher.desktop");

let tray = null;
let win = null;
let quitting = false;
let running = false;
let timer = null;
let lastSnapshot = null;
let lastError = null;
let refreshAgain = false;
const inFlight = new Set();
const shownNotes = new Set(); // keeps shown notifications alive until clicked or closed
const WINDOW_HTML = path.join(__dirname, "window", "index.html");

function settingsFile() {
  return path.join(app.getPath("userData"), "settings.json");
}

function readSettings() {
  try {
    return JSON.parse(fs.readFileSync(settingsFile(), "utf8"));
  } catch (e) {
    // Missing file: first start. Unreadable or unparsable file: null, autostart stays untouched.
    return e && e.code === "ENOENT" ? {} : null;
  }
}

function writeSettings(s) {
  fs.mkdirSync(path.dirname(settingsFile()), { recursive: true });
  fs.writeFileSync(settingsFile(), JSON.stringify(s));
}

function autostartEnabled() {
  if (process.platform === "linux") return fs.existsSync(DESKTOP_FILE);
  return app.getLoginItemSettings().openAtLogin;
}

function setAutostart(on) {
  if (process.platform === "linux") {
    if (on) {
      fs.mkdirSync(path.dirname(DESKTOP_FILE), { recursive: true });
      fs.writeFileSync(DESKTOP_FILE, logic.desktopEntry(process.env.APPIMAGE || process.execPath));
    } else {
      fs.rmSync(DESKTOP_FILE, { force: true });
    }
  } else {
    app.setLoginItemSettings({ openAtLogin: on });
  }
}

function showWindow() {
  if (!win) createWindow();
  win.show();
  win.focus();
}

function createWindow() {
  win = new BrowserWindow({
    width: 480,
    height: 640,
    show: false,
    title: "Software-Factory-Watcher",
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      preload: path.join(__dirname, "preload.js"),
    },
  });
  win.webContents.on("will-navigate", (e) => e.preventDefault());
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  win.on("close", (e) => {
    if (!quitting) {
      e.preventDefault();
      win.hide();
    }
  });
  win.webContents.on("did-finish-load", pushState);
  win.loadFile(WINDOW_HTML);
}

function pushState() {
  if (!win || win.isDestroyed()) return;
  win.webContents.send("snapshot", {
    snapshot: lastSnapshot,
    error: lastError,
    running,
    serverLines: logic.serverLines(lastSnapshot, lastError),
  });
}

function icon(name) {
  return nativeImage.createFromPath(path.join(ASSETS, name));
}

function updateTray() {
  const n = logic.trayCount(lastSnapshot);
  tray.setImage(icon(n === 0 && !lastError ? "trayTemplate.png" : "tray-attention.png"));
  if (process.platform === "darwin") tray.setTitle(n > 0 ? String(n) : "");
  tray.setToolTip(logic.trayTooltip(lastSnapshot, lastError));
}

function buildMenu() {
  return Menu.buildFromTemplate([
    { label: "\u00d6ffnen", click: showWindow },
    { label: "Jetzt aktualisieren", click: () => refresh() },
    {
      label: "Beim Anmelden starten",
      type: "checkbox",
      checked: autostartEnabled(),
      click: (item) => {
        try {
          setAutostart(item.checked);
        } catch (e) {
          lastError = `Autostart: ${e.message}`;
          pushState();
        }
      },
    },
    { type: "separator" },
    { label: "Beenden", click: () => { quitting = true; app.quit(); } },
  ]);
}

function notify(snapshot) {
  const n = logic.notification(snapshot);
  if (!n || !Notification.isSupported()) return;
  const note = new Notification(n);
  shownNotes.add(note);
  note.on("click", () => { shownNotes.delete(note); showWindow(); });
  note.on("close", () => shownNotes.delete(note));
  note.show();
}

function trusted(event) {
  return logic.isTrustedFrame(event.senderFrame, win && !win.isDestroyed() ? win.webContents.mainFrame : null,
    pathToFileURL(WINDOW_HTML).href);
}

async function handleAct(event, req) {
  if (!trusted(event)) return { ok: false, message: "Nicht erlaubt" };
  const key = req && req.key;
  const chk = logic.checkActRequest(lastSnapshot, req);
  if (!chk.ok) return { ok: false, message: chk.error };
  const busy = logic.busyReason(inFlight, key);
  if (busy) return { ok: false, message: busy };
  inFlight.add(key);
  try {
    const t = logic.confirmText(chk.item, req);
    const box = await dialog.showMessageBox(win, {
      type: "question",
      buttons: ["Abbrechen", "Senden"],
      defaultId: 0,
      cancelId: 0,
      message: t.message,
      detail: t.detail,
    });
    if (box.response !== 1) return { ok: false, message: "abgebrochen" };
    const r = await core.runAct({
      python: core.pythonPath(process.env),
      root: core.coreRoot({ packaged: app.isPackaged, resourcesPath: process.resourcesPath, appDir: app.getAppPath() }),
      key,
      action: req.action,
      value: req.value,
      timeoutMs: logic.actTimeoutMs(lastSnapshot),
    });
    if (r.ok) {
      if (running) refreshAgain = true;
      else refresh();
    }
    return r;
  } catch (e) {
    return { ok: false, message: String(e && e.message ? e.message : e) };
  } finally {
    inFlight.delete(key);
  }
}

function handleCopy(event, req) {
  if (!trusted(event)) return;
  if (!req || typeof req.key !== "string" || !Number.isInteger(req.index)) return;
  const item = logic.findItem(lastSnapshot, req.key);
  const cmd = item && Array.isArray(item.commands) ? item.commands[req.index] : null;
  if (typeof cmd === "string" && cmd) clipboard.writeText(cmd);
}

async function refresh() {
  if (running) return;
  running = true;
  if (timer) clearTimeout(timer);
  timer = null;
  try {
    pushState();
    let r;
    try {
      r = await core.runSnapshot({
        python: core.pythonPath(process.env),
        timeoutMs: logic.coreTimeoutMs(lastSnapshot),
        root: core.coreRoot({ packaged: app.isPackaged, resourcesPath: process.resourcesPath, appDir: app.getAppPath() }),
      });
    } catch (e) {
      r = { ok: false, error: String(e && e.message ? e.message : e) };
    }
    if (r.ok) {
      lastSnapshot = r.snapshot;
      lastError = null;
      try { notify(r.snapshot); } catch (e) { lastError = String(e && e.message ? e.message : e); }
    } else {
      lastError = r.error;
    }
    running = false;
    updateTray();
    tray.setContextMenu(buildMenu());
    pushState();
  } catch (e) {
    lastError = String(e && e.message ? e.message : e);
  } finally {
    running = false;
    if (timer) clearTimeout(timer);
    const again = refreshAgain;
    refreshAgain = false;
    timer = setTimeout(refresh, again ? 0 : logic.nextDelayMs(lastSnapshot));
  }
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => { if (app.isReady()) showWindow(); });
  app.on("before-quit", () => { quitting = true; });
  app.on("window-all-closed", () => { /* tray app keeps running */ });

  app.whenReady().then(() => {
    if (process.platform === "darwin") app.dock.hide();
    tray = new Tray(icon("trayTemplate.png"));
    tray.setToolTip(logic.trayTooltip(null, null));
    tray.setContextMenu(buildMenu());
    tray.on("click", showWindow);

    const s = readSettings();
    if (s && app.isPackaged && !s["autostart-set"]) {
      try {
        setAutostart(true);
        writeSettings({ ...s, "autostart-set": true });
      } catch (e) {
        lastError = `Autostart: ${e.message}`;
      }
      tray.setContextMenu(buildMenu());
    }

    ipcMain.on("refresh", (event) => { if (trusted(event)) refresh(); });
    ipcMain.handle("act", handleAct);
    ipcMain.on("copy", handleCopy);
    createWindow();
    refresh();
  });
}
