const { app, BrowserWindow, Menu, shell } = require("electron");
const { spawn } = require("child_process");
const fs = require("fs");
const http = require("http");
const path = require("path");

const PORT = process.env.CUTROOM_PORT || "8780";
const URL = `http://127.0.0.1:${PORT}`;
const ROOT = path.resolve(__dirname, "..");

let backendProc = null;
let mainWindow = null;

function findPython() {
  const candidates =
    process.platform === "win32"
      ? [path.join(ROOT, ".venv", "Scripts", "python.exe"), "python"]
      : [path.join(ROOT, ".venv", "bin", "python"), "python3", "python"];
  for (const c of candidates) {
    if (c.includes(path.sep) && fs.existsSync(c)) return c;
    if (!c.includes(path.sep)) return c;
  }
  return "python3";
}

function startBackend() {
  const py = findPython();
  backendProc = spawn(py, [path.join(ROOT, "server.py"), "--host", "127.0.0.1", "--port", PORT], {
    cwd: ROOT,
    env: { ...process.env, PYTHONUNBUFFERED: "1" },
    stdio: "inherit",
  });
  backendProc.on("exit", (code) => {
    if (code && code !== 0) console.error(`Cutroom backend exited with code ${code}`);
  });
}

function waitForHealth(retries = 60) {
  return new Promise((resolve, reject) => {
    const attempt = (n) => {
      const req = http.get(`${URL}/api/health`, (res) => {
        res.resume();
        if (res.statusCode === 200) return resolve();
        if (n <= 0) return reject(new Error("Backend did not respond"));
        setTimeout(() => attempt(n - 1), 250);
      });
      req.on("error", () => {
        if (n <= 0) return reject(new Error("Backend failed to start"));
        setTimeout(() => attempt(n - 1), 250);
      });
    };
    attempt(retries);
  });
}

function createWindow() {
  const isMac = process.platform === "darwin";
  mainWindow = new BrowserWindow({
    width: 1460,
    height: 920,
    minWidth: 1020,
    minHeight: 680,
    backgroundColor: "#0f1012",
    title: "Cutroom",
    titleBarStyle: isMac ? "hiddenInset" : "default",
    trafficLightPosition: isMac ? { x: 14, y: 15 } : undefined,
    vibrancy: isMac ? "under-window" : undefined,
    visualEffectState: isMac ? "active" : undefined,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  mainWindow.loadURL(URL);
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: "deny" };
  });

  if (isMac) {
    Menu.setApplicationMenu(
      Menu.buildFromTemplate([
        { role: "appMenu" },
        { role: "fileMenu" },
        { role: "editMenu" },
        { role: "viewMenu" },
        { role: "windowMenu" },
      ])
    );
  }
}

app.whenReady().then(async () => {
  startBackend();
  try {
    await waitForHealth();
  } catch (err) {
    console.error(err);
  }
  createWindow();
  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on("before-quit", () => {
  if (backendProc && !backendProc.killed) {
    backendProc.kill("SIGTERM");
  }
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") app.quit();
});
