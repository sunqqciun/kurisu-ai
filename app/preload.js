/**
 * preload：渲染进程与主进程之间唯一的桥。
 *
 * contextIsolation 开着，渲染进程拿不到 require / process，
 * 只能访问这里明确暴露的几个方法。
 *
 * 同时把访问口令从 URL 里取出来存好，供页面的 fetch 使用——
 * 这样口令不会出现在页面的 JS 变量里到处乱传。
 */

const { contextBridge, ipcRenderer } = require("electron");

// 从当前 URL 取一次性口令，然后把地址栏清理干净（只留 path）
let token = "";
try {
  const url = new URL(window.location.href);
  token = url.searchParams.get("token") || "";
  if (token) {
    url.searchParams.delete("token");
    window.history.replaceState({}, "", url.pathname + url.search + url.hash);
  }
} catch (e) {
  console.warn("读取口令失败", e);
}

contextBridge.exposeInMainWorld("kurisuDesktop", {
  isDesktop: true,
  getToken: () => token,

  appInfo: () => ipcRenderer.invoke("app:info"),
  openExternal: (url) => ipcRenderer.invoke("app:openExternal", url),
  restartBackend: () => ipcRenderer.invoke("app:restartBackend"),

  // 任务栏图标闪烁：屏幕洞察有建议要提醒用户时用。
  // 传 true 开始闪烁，false 停止（用户打开窗口后由渲染进程清掉）。
  flashFrame: (flag) => ipcRenderer.send("app:flashFrame", !!flag),

  onBackendExited: (cb) => {
    ipcRenderer.on("backend-exited", (_e, payload) => cb(payload));
  },
});
