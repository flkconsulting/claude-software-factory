"use strict";
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("watcher", {
  onState(cb) {
    ipcRenderer.on("snapshot", (_event, state) => cb(state));
  },
  refresh() {
    ipcRenderer.send("refresh");
  },
  act(key, action, value) {
    return ipcRenderer.invoke("act", { key, action, value });
  },
  copy(key, index) {
    ipcRenderer.send("copy", { key, index });
  },
});
