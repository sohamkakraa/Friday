const { app, BrowserWindow, ipcMain } = require("electron");
const fs = require("node:fs");

app.commandLine.appendSwitch("force-renderer-accessibility");

function persist(state) {
  const path = process.env.FRIDAY_FIXTURE_STATE_PATH;
  if (!path) return;
  fs.writeFileSync(path, JSON.stringify(state), { encoding: "utf8", mode: 0o600 });
}

function createWindow() {
  const window = new BrowserWindow({
    width: 780,
    height: 620,
    title: "Friday Electron Fixture",
    webPreferences: {
      contextIsolation: true,
      preload: require("node:path").join(__dirname, "preload.js"),
    },
  });
  window.loadFile("index.html");
}

ipcMain.handle("fixture:persist", (_event, state) => {
  persist(state);
  return true;
});

app.whenReady().then(() => {
  app.setAccessibilitySupportEnabled(true);
  createWindow();
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on("window-all-closed", () => app.quit());
