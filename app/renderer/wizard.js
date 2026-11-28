/**
 * 首次启动向导
 *
 * 三步：API Key → 文件访问范围 → 屏幕观测。
 *
 * 为什么把「文件访问范围」交给用户自己选：
 *   助手能看到哪些文件，是**他自己的隐私边界**，不该由打包的人替他决定。
 *   所以这里给出三档，每档写清楚实际影响，默认选最保守的那档。
 */

(function (global) {
  "use strict";

  const $ = (sel) => document.querySelector(sel);

  let step = 0;
  let draft = {};

  const STEPS = ["welcome", "api", "files", "watch"];

  function el(id) { return document.getElementById(id); }

  function showStep(name) {
    document.querySelectorAll(".wz-step").forEach((node) => {
      node.classList.toggle("active", node.dataset.step === name);
    });
    const index = STEPS.indexOf(name);
    document.querySelectorAll(".wz-dot").forEach((dot, i) => {
      dot.classList.toggle("done", i < index);
      dot.classList.toggle("now", i === index);
    });
    el("wz-prev").style.visibility = index === 0 ? "hidden" : "visible";
    el("wz-next").textContent = index === STEPS.length - 1 ? "开始使用" : "下一步";
  }

  function currentStepName() {
    const node = document.querySelector(".wz-step.active");
    return node ? node.dataset.step : "welcome";
  }

  function readFileScope() {
    const picked = document.querySelector('input[name="readscope"]:checked');
    return picked ? picked.value : "minimal";
  }

  function applyScopePreview() {
    const scope = readFileScope();
    document.querySelectorAll(".wz-scope").forEach((node) => {
      node.classList.toggle("picked", node.dataset.scope === scope);
    });
  }

  async function testKey() {
    const box = el("wz-test");
    const key = el("wz-key").value.trim();
    box.className = "wz-test";
    box.textContent = "测试中…";
    try {
      const body = { chat_model: el("wz-model").value.trim() || "deepseek-flash" };
      if (key) body.api_key = key;
      const resp = await global.Kurisu.api("/api/settings/test", {
        method: "POST", body,
      });
      const data = await resp.json();
      if (data.ok) {
        box.className = "wz-test ok";
        box.textContent = `连接成功 · ${data.model} · ${data.latency_ms}ms\n回复：${data.reply}`;
      } else {
        box.className = "wz-test bad";
        box.textContent = "失败：" + (data.error || "未知错误");
      }
    } catch (err) {
      box.className = "wz-test bad";
      box.textContent = "请求出错：" + err.message;
    }
  }

  async function next() {
    const name = currentStepName();

    if (name === "welcome") {
      draft.read_scope = readFileScope();
      showStep("api");
      return;
    }

    if (name === "api") {
      const key = el("wz-key").value.trim();
      if (key) draft.api_key = key;
      draft.chat_model = el("wz-model").value.trim() || "deepseek-flash";
      draft.vision_model = draft.chat_model;
      // 没填 key 也允许往下走——后面可以在设置里补
      showStep("files");
      applyScopePreview();
      return;
    }

    if (name === "files") {
      draft.read_scope = readFileScope();
      showStep("watch");
      return;
    }

    // 最后一步：保存
    draft.watch_enabled = el("wz-watch").checked;
    draft.watch_private_skip = el("wz-watch-private").checked;
    draft.onboarded = true;
    draft.first_run = false;

    const btn = el("wz-next");
    btn.disabled = true;
    btn.textContent = "保存中…";
    try {
      const resp = await global.Kurisu.api("/api/settings", {
        method: "POST", body: draft,
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || ("HTTP " + resp.status));
      global.Kurisu.setSettings(data.settings);
      global.Kurisu.toast("设置已保存，开始使用", "ok");
      close();
      global.Kurisu.onOnboarded && global.Kurisu.onOnboarded(draft);
    } catch (err) {
      btn.disabled = false;
      btn.textContent = "开始使用";
      global.Kurisu.toast("保存失败：" + err.message, "bad");
    }
  }

  function prev() {
    const index = STEPS.indexOf(currentStepName());
    if (index > 0) showStep(STEPS[index - 1]);
  }

  function open(preset) {
    draft = Object.assign({}, preset || {});
    const s = global.Kurisu.getSettings() || {};

    el("wz-key").value = "";
    el("wz-key").placeholder = s.api_key_set
      ? "已设置（" + (s.api_key_hint || "") + "）—— 留空表示不修改"
      : "sk-...";
    el("wz-model").value = draft.chat_model || s.chat_model || "deepseek-flash";

    const scope = draft.read_scope || s.read_scope || "minimal";
    const radio = document.querySelector(`input[name="readscope"][value="${scope}"]`);
    if (radio) radio.checked = true;

    el("wz-watch").checked = draft.watch_enabled !== false;
    el("wz-watch-private").checked = draft.watch_private_skip !== false;

    el("wz-test").className = "wz-test";
    el("wz-test").textContent = "";
    el("wz-next").disabled = false;

    el("wizard").classList.remove("hidden");
    showStep("welcome");
    applyScopePreview();
  }

  function close() {
    el("wizard").classList.add("hidden");
  }

  function init() {
    el("wz-next").addEventListener("click", next);
    el("wz-prev").addEventListener("click", prev);
    el("wz-test-btn").addEventListener("click", testKey);
    document.querySelectorAll('input[name="readscope"]').forEach((node) => {
      node.addEventListener("change", applyScopePreview);
    });
    document.querySelectorAll(".wz-scope").forEach((node) => {
      node.addEventListener("click", () => {
        const radio = node.querySelector('input[type="radio"]');
        if (radio) { radio.checked = true; applyScopePreview(); }
      });
    });
  }

  global.Wizard = { init, open, close };
})(window);
