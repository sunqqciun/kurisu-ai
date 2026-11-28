/**
 * 把界面上的异常报给后端，写进日志文件。
 *
 * 日志走**文件**，不在界面上开面板：
 * 工具参数、报错、记忆命中这些细节写进
 *   %APPDATA%\kurisu-desktop\data\kurisu.log
 * 出问题时直接看文件，或者把它发给别人排查。
 *
 * 这里只做一件事：前端捕获到的异常也送到同一个文件里，
 * 免得还要同时翻浏览器控制台。
 */

(function (global) {
  "use strict";

  function reportToServer(text, level, kind) {
    try {
      const sender = global.Kurisu && global.Kurisu.rawFetch;
      if (!sender) return;
      sender("/api/logs/client", {
        method: "POST",
        body: {
          text: String(text == null ? "" : text).slice(0, 1500),
          level: level || "warn",
          kind: kind || "ui",
        },
      }).catch(() => {});
    } catch (e) {
      /* 上报失败不能影响用户 */
    }
  }

  /**
   * 安装全局错误钩子。
   * 界面崩了要留证据，否则用户只能说「它坏了」，没法查。
   */
  function init() {
    global.addEventListener("error", (ev) => {
      const msg = ev && ev.message ? ev.message : "未知脚本错误";
      const where = ev && ev.filename
        ? ` @ ${ev.filename}:${ev.lineno || 0}`
        : "";
      reportToServer(msg + where, "error", "jserror");
    });
    global.addEventListener("unhandledrejection", (ev) => {
      const r = ev && ev.reason;
      const msg = r && r.message ? r.message : String(r || "未处理的 Promise 拒绝");
      reportToServer(msg, "error", "promise");
    });
  }

  global.Logs = { init, reportToServer };
})(window);
