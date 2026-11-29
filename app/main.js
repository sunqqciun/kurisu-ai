/**
 * Electron 主进程
 *
 * 职责很简单：把 Python 后端拉起来，等它就绪，然后开一个窗口指向它。
 *
 * 为什么后端跑 HTTP 而不是直接 IPC：
 *   Live2D 模型（.moc3 / 贴图）必须走 HTTP 才能被浏览器加载（file:// 会被 CORS 拦），
 *   所以后端顺便当静态服务器，一个进程解决。
 *
 * 安全设计：
 *   * 后端只监听 127.0.0.1，不对外网开放
 *   * 每次启动生成一次性访问口令，通过环境变量传给后端，
 *     Electron 把口令注入到页面（只有本窗口知道）
 *   * preload 用 contextIsolation，渲染进程拿不到 Node 能力
 */

const { app, BrowserWindow, dialog, ipcMain, shell } = require("electron");
const { spawn } = require("child_process");
const crypto = require("crypto");
const http = require("http");
const net = require("net");
const path = require("path");
const fs = require("fs");

const IS_DEV = !app.isPackaged;
let backendProcess = null;
let mainWindow = null;

/** 找一个空闲端口 */
function findFreePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.unref();
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

/** 轮询后端健康检查，直到就绪或超时 */
function waitForBackend(port, token, timeoutMs = 45000) {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    const attempt = () => {
      if (Date.now() > deadline) {
        reject(new Error("后端启动超时"));
        return;
      }
      const req = http.get(
        {
          host: "127.0.0.1",
          port,
          path: "/api/health",
          timeout: 2500,
          headers: { "X-Kurisu-Token": token },
        },
        (res) => {
          res.resume();
          if (res.statusCode === 200) {
            resolve();
          } else {
            setTimeout(attempt, 400);
          }
        }
      );
      req.on("error", () => setTimeout(attempt, 400));
      req.on("timeout", () => {
        req.destroy();
        setTimeout(attempt, 400);
      });
    };
    attempt();
  });
}

/**
 * 解析后端启动命令：打包态用 PyInstaller 产物，开发态用 Python 解释器。
 *
 * **开发态的解释器从哪来**（这里踩过坑）：
 *   项目原来用 `.venv\Scripts\python.exe`（基于 anaconda base 3.13），
 *   后来统一到 conda env **py310**（Python 3.10.20），只留一个解释器。
 *
 *   但硬编码绝对路径不好维护（换机器就废）。所以按优先级找：
 *     1. 环境变量 KURISU_PYTHON（最高优先，方便临时切换）
 *     2. 项目根 .env 里的 KURISU_DATA_PYTHON
 *     3. 项目内 .venv\Scripts\python.exe（install.py 建的虚拟环境）
 *     4. 项目内 .python\python.exe（install.bat 装的便携 Python）
 *     5. 本机开发约定位置 D:\anaconda3\envs\py310\python.exe（最后兜底）
 */
function readEnvValue(key) {
  const root = path.resolve(__dirname, "..");
  try {
    const text = fs.readFileSync(path.join(root, ".env"), "utf8");
    for (const line of text.split(/\r?\n/)) {
      const s = line.trim();
      if (!s || s.startsWith("#")) continue;
      const eq = s.indexOf("=");
      if (eq < 0) continue;
      if (s.slice(0, eq).trim() === key) {
        return s.slice(eq + 1).trim().replace(/^["']|["']$/g, "");
      }
    }
  } catch {
    /* 没有 .env 就算了 */
  }
  return "";
}

function findDevPython(root) {
  const candidates = [];
  if (process.env.KURISU_PYTHON) candidates.push(process.env.KURISU_PYTHON);
  const fromEnv = readEnvValue("KURISU_DATA_PYTHON");
  if (fromEnv) candidates.push(fromEnv);
  candidates.push(path.join(root, ".venv", "Scripts", "python.exe"));
  candidates.push(path.join(root, ".python", "python.exe"));
  candidates.push("D:\\anaconda3\\envs\\py310\\python.exe"); // 仅本机开发兜底

  for (const c of candidates) {
    if (c && fs.existsSync(c)) return c;
  }
  throw new Error(
    "开发模式找不到 Python 解释器。找过这些位置：\n" +
      candidates.map((c) => `  ${c}`).join("\n") +
      "\n\n在 .env 里设置 KURISU_DATA_PYTHON 指向你的 python.exe"
  );
}

function resolveBackend() {
  const root = path.resolve(__dirname, "..");
  const serverScript = path.join(root, "desktop_server.py");

  if (IS_DEV) {
    const python = findDevPython(root);
    if (!fs.existsSync(serverScript)) {
      throw new Error(`找不到后端脚本：${serverScript}`);
    }
    return { command: python, args: [serverScript], cwd: root };
  }

  // 打包态：resources/backend/kurisu-server.exe
  const exeName = process.platform === "win32" ? "kurisu-server.exe" : "kurisu-server";
  const bundled = path.join(process.resourcesPath, "backend", exeName);
  if (fs.existsSync(bundled)) {
    return { command: bundled, args: [], cwd: path.dirname(bundled) };
  }

  // 兜底：打包时没带后端，直接报清楚
  throw new Error(
    `打包版找不到后端可执行文件：\n${bundled}\n` +
      `请先运行打包脚本生成 resources/backend/。`
  );
}

function startBackend(port, token) {
  const { command, args, cwd } = resolveBackend();

  // 数据目录：
  //   源码模式 → 项目内 data/（删项目就全删干净，不留 %APPDATA% 垃圾）
  //   打包模式 → 用户目录（解包目录是临时的、只读，写不进去）
  const dataDir = IS_DEV
    ? path.join(__dirname, "..", "data")
    : path.join(app.getPath("userData"), "data");
  try {
    fs.mkdirSync(dataDir, { recursive: true });
  } catch (err) {
    console.error(`[backend] 建数据目录失败：${err.message}`);
  }

  const env = {
    ...process.env,
    KURISU_DESKTOP: "1",
    KURISU_PORT: String(port),
    KURISU_TOKEN: token,
    KURISU_DATA_DIR: dataDir,
    PYTHONIOENCODING: "utf-8",
    PYTHONUNBUFFERED: "1",
  };

  // 抹掉可能从外部继承来的密钥环境变量。
  //
  // 为什么必须做：这里 base 是 {...process.env}。如果启动这个应用的人
  // 机器上设过 DEEPSEEK_API_KEY（开发者很常见），后端会把它当成"已有 key"，
  // 于是别人拿到的包**悄悄用了那个人的 key** —— 钱算他的，而且没人察觉。
  // 应用自己的 key 只应该来自设置页，写进用户数据目录的 settings.json。
  for (const name of ["DEEPSEEK_API_KEY", "SILICONFLOW_API_KEY",
                      "OPENAI_API_KEY", "KURISU_API_KEY",
                      "KURISU_AUDIT_PATH"]) {
    delete env[name];
  }

  console.log(`[backend] 启动: ${command} ${args.join(" ")} (cwd=${cwd})`);
  console.log(`[backend] 数据目录: ${dataDir}`);

  const child = spawn(command, args, {
    cwd,
    env,
    stdio: ["ignore", "pipe", "pipe"],
    windowsHide: true,
  });

  child.stdout.on("data", (buf) => forward(buf, false));
  child.stderr.on("data", (buf) => forward(buf, true));
  child.on("exit", (code, signal) => {
    console.log(`[backend] 退出 code=${code} signal=${signal}`);
    backendProcess = null;
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send("backend-exited", { code, signal });
    }
  });

  return child;
}

/**
 * 把后端日志转发到自己的输出流。
 *
 * 为什么不直接 process.stdout.write：**管道会断**。
 * 关掉窗口、关掉控制台、或者父进程退出时，stdout/stderr 就成了坏管道，
 * 往里写会抛 EPIPE —— 而它在异步回调里，没人接，直接把**主进程**打崩，
 * 弹一个「A JavaScript error occurred in the main process」红框。
 * 用户看到的就是这个框（真踩到了）。
 *
 * 所以：写之前看流还活着没，写的时候也兜住异常。日志丢了无所谓，
 * 应用崩了才是大事。
 */
function forward(buf, isErr) {
  const stream = isErr ? process.stderr : process.stdout;
  try {
    if (!stream || stream.destroyed || stream.writableEnded) return;
    stream.write(isErr ? `[py!] ${buf}` : `[py] ${buf}`);
  } catch {
    // 管道断了就静默丢掉 —— 不能因为日志把程序搞崩
  }
}

// stdout/stderr 自己出错时也不要抛（比如控制台被关掉）
for (const stream of [process.stdout, process.stderr]) {
  if (stream && typeof stream.on === "function") {
    stream.on("error", (err) => {
      if (err && err.code !== "EPIPE") {
        // 非 EPIPE 值得知道，但同样不能抛
        try { console.error("[stream]", err.message); } catch { /* 忽略 */ }
      }
    });
  }
}

// 兜底：主进程的未捕获异常不要直接弹红框崩掉，
// 记下来并尽量让应用继续跑（后端正忙着，用户不该因此掉线）。
process.on("uncaughtException", (err) => {
  try {
    console.error("[main] 未捕获异常：", err && err.stack ? err.stack : err);
  } catch { /* 忽略 */ }
});
process.on("unhandledRejection", (reason) => {
  try {
    console.error("[main] 未处理的 Promise 拒绝：", reason);
  } catch { /* 忽略 */ }
});

function createWindow(port, token) {
  const win = new BrowserWindow({
    width: 1280,
    height: 820,
    minWidth: 900,
    minHeight: 620,
    backgroundColor: "#05070d",
    show: false,
    autoHideMenuBar: true,
    title: "牧濑红莉栖",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
      // 允许加载模型资源（同源 HTTP，不需要放开 webSecurity）
      webSecurity: true,
    },
  });

  // 口令通过查询串交给页面，preload 会把它存起来供 fetch 使用
  const url = `http://127.0.0.1:${port}/?token=${encodeURIComponent(token)}`;

  win.once("ready-to-show", () => win.show());

  // 外链用系统浏览器打开，不在应用里导航走
  win.webContents.setWindowOpenHandler(({ url: target }) => {
    if (/^https?:\/\//i.test(target)) shell.openExternal(target);
    return { action: "deny" };
  });

  win.loadURL(url).catch((err) => {
    dialog.showErrorBox("页面加载失败", String(err));
  });

  return win;
}

async function boot() {
  try {
    const port = await findFreePort();
    const token = crypto.randomBytes(24).toString("base64url");

    backendProcess = startBackend(port, token);
    await waitForBackend(port, token);

    mainWindow = createWindow(port, token);
  } catch (err) {
    dialog.showErrorBox(
      "启动失败",
      `${err && err.message ? err.message : err}\n\n` +
        "可以试试在终端里手动运行后端，看具体报错：\n" +
        "  D:\\anaconda3\\envs\\py310\\python.exe desktop_server.py"
    );
    app.quit();
  }
}

// ---------- IPC ----------
ipcMain.handle("app:info", () => ({
  version: app.getVersion(),
  dev: IS_DEV,
  platform: process.platform,
  electron: process.versions.electron,
}));

ipcMain.handle("app:openExternal", (_e, url) => {
  if (/^https?:\/\//i.test(url)) shell.openExternal(url);
});

ipcMain.handle("app:restartBackend", async () => {
  if (backendProcess) {
    backendProcess.kill();
    backendProcess = null;
  }
  app.relaunch();
  app.exit(0);
});

// 任务栏图标闪烁（屏幕洞察有建议时提醒）。
// 渲染进程通过 kurisuDesktop.flashFrame 触发。
ipcMain.on("app:flashFrame", (_e, flag) => {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.flashFrame(!!flag);
  }
});

// ---------- 生命周期 ----------
app.whenReady().then(boot);

app.on("window-all-closed", () => {
  if (backendProcess) {
    backendProcess.kill();
    backendProcess = null;
  }
  app.quit();
});

app.on("before-quit", () => {
  if (backendProcess) {
    backendProcess.kill();
    backendProcess = null;
  }
});

process.on("exit", () => {
  if (backendProcess) backendProcess.kill();
});
