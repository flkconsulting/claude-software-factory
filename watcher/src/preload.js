"use strict";
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("watcher", {
  onState(cb) {
    ipcRenderer.on("snapshot", (_event, state) => cb(state));
  },
  onShown(cb) {
    ipcRenderer.on("shown", () => cb());
  },
  refresh() {
    ipcRenderer.send("refresh");
  },
  act(key, action, value) {
    return ipcRenderer.invoke("act", { key, action, value });
  },
  image(key, name) {
    return ipcRenderer.invoke("image", { key, name });
  },
  openLink(key, url) {
    ipcRenderer.send("open-link", { key, url });
  },
  copy(key, index) {
    ipcRenderer.send("copy", { key, index });
  },
});
