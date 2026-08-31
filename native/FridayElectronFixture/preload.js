const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("fixture", {
  persist: (state) => ipcRenderer.invoke("fixture:persist", state),
});
