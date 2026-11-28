/**
 * 操作审批弹窗
 *
 * 谁需要它：模型想写文件、删文件、执行命令、读敏感文件时，
 * 权限闸门会挂起等待用户决定。桌面版没有命令行，所以必须有个界面。
 *
 * 安全边界（都在服务器侧强制，前端只是通道）：
 *   * 只有挂起中的那个请求 id 能被回答，别的 id 会被忽略
 *   * 用户不回应 -> 超时 -> 视为拒绝
 *   * 模型无法自己「批准」自己：它只能发起请求
 */

(function (global) {
  "use strict";

  let current = null;      // 当前待回答的审批
  let countdownTimer = null;

  const el = (id) => document.getElementById(id);

  function hide() {
    el("approval").classList.add("hidden");
    if (countdownTimer) {
      clearInterval(countdownTimer);
      countdownTimer = null;
    }
    current = null;
  }

  function riskLabel(risk) {
    if (risk === "high") return { text: "高风险操作", cls: "high" };
    if (risk === "low") return { text: "低风险", cls: "low" };
    return { text: "需要确认", cls: "" };
  }

  const ACTION_LABEL = {
    read: "读取文件",
    list: "查看目录",
    write: "写入文件",
    append: "追加内容",
    delete: "删除文件",
    move: "移动文件",
    exec: "执行程序",
    net: "访问网络",
    fetch: "抓取网页",
    search: "搜索网络",
  };

  /**
   * 显示一次审批请求。
   * 服务器最多等 180 秒，这里同步显示倒计时，让用户知道不回应会怎样。
   */
  function ask(ev) {
    // 只处理一个；新的来了就把旧的顶掉（旧的会因超时被拒）
    current = ev;

    const risk = riskLabel(ev.risk);
    el("ap-risk").textContent = risk.text;
    el("ap-risk").className = "ap-risk " + risk.cls;

    el("ap-title").textContent =
      ev.action === "exec" ? "她想在你的电脑上执行程序"
        : ev.action === "delete" ? "她想删除文件"
        : ev.action === "write" ? "她想写入文件"
        : "她想访问你的电脑";

    el("ap-action").textContent = ACTION_LABEL[ev.action] || ev.action;
    el("ap-target").textContent = ev.target || "—";

    if (ev.reason) {
      el("ap-reason").textContent = ev.reason;
      el("ap-reason-row").style.display = "";
    } else {
      el("ap-reason-row").style.display = "none";
    }

    el("ap-note").textContent = ev.note || "";

    // 删除类不给「记住」选项 —— 每次都该单独确认
    const canRemember = ev.rememberable !== false;
    el("ap-remember-wrap").style.display = canRemember ? "" : "none";
    el("ap-remember").checked = false;

    el("ap-allow").disabled = false;
    el("ap-deny").disabled = false;

    el("approval").classList.remove("hidden");
    el("ap-deny").focus();     // 默认焦点放「拒绝」，避免误按回车批准

    // 倒计时（服务器侧超时是 180s）
    let left = 180;
    const tick = () => {
      el("ap-countdown").textContent =
        left > 0 ? `${left} 秒后自动拒绝` : "已超时";
      if (left <= 0 && countdownTimer) {
        clearInterval(countdownTimer);
        countdownTimer = null;
        hide();
      }
      left -= 1;
    };
    tick();
    countdownTimer = setInterval(tick, 1000);
  }

  async function answer(granted) {
    if (!current) return;
    const ev = current;
    const remember = el("ap-remember").checked;

    // 防重复点击
    el("ap-allow").disabled = true;
    el("ap-deny").disabled = true;
    hide();

    try {
      const resp = await global.Kurisu.api("/api/approve", {
        method: "POST",
        body: { id: ev.id, granted, remember },
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) {
        global.Kurisu.toast("审批未能送达：" + (data.message || data.error || ""), "bad");
      } else {
        global.Kurisu.toast(granted ? "已允许" : "已拒绝", granted ? "ok" : "bad");
      }
    } catch (err) {
      global.Kurisu.toast("审批请求出错：" + err.message, "bad");
    }
  }

  function init() {
    el("ap-allow").addEventListener("click", () => answer(true));
    el("ap-deny").addEventListener("click", () => answer(false));

    // 快捷键：Esc = 拒绝（安全默认）
    document.addEventListener("keydown", (e) => {
      if (el("approval").classList.contains("hidden")) return;
      if (e.key === "Escape") {
        e.preventDefault();
        answer(false);
      } else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        answer(true);
      }
    });
  }

  global.Approval = { init, ask, hide, isOpen: () => !!current };
})(window);
