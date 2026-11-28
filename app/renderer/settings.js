/**
 * 设置面板：API Key、形象、声音、屏幕观测
 *
 * 关键设计：API Key **不回显明文**。
 * 后端只回 "是否已设置" 和尾部提示；用户不动那个输入框就等于不改。
 */

(function () {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const modal = $("#modal");
  const hint = $("#save-hint");
  const testBox = $("#test-result");

  const FIELDS = [
    ["set-base-url", "base_url", "text"],
    ["set-chat-model", "chat_model", "text"],
    ["set-vision-model", "vision_model", "text"],
    ["set-voice-provider", "voice_provider", "select"],
    ["set-voice-language", "voice_language", "select"],
    ["set-voice-id", "voice_id", "text"],
    ["set-voice", "voice_enabled", "check"],
    ["set-show-live2d", "show_live2d", "check"],
    ["set-bubble", "bubble_enabled", "check"],
    ["set-blackboard", "blackboard_enabled", "check"],
    ["set-watch", "watch_enabled", "check"],
    ["set-watch-private", "watch_private_skip", "check"],
    ["set-watch-interval", "watch_interval_seconds", "select"],
    ["set-watch-speak", "watch_speak", "check"],
    ["set-study", "study_enabled", "check"],
    ["set-full-file-access", "full_file_access", "check"],
    ["set-powershell-free", "powershell_free", "check"],
    ["set-scale", "live2d_scale", "range"],
  ];

  function close() {
    modal.classList.add("hidden");
  }

  /**
   * 打开设置面板。
   *
   * 返回 Promise：音色列表是异步从后端拉的，等它加载完再 resolve，
   * 这样调用方（含自动化测试）await 之后就能看到填好的列表，
   * 不会出现「刚打开时下拉框是空的」这种闪一下的情况。
   */
  async function open() {
    const s = window.Kurisu.getSettings() || {};
    fill(s);
    hint.textContent = "";
    testBox.className = "test-result hidden";
    testBox.textContent = "";
    modal.classList.remove("hidden");
    await loadVoiceOptions();
  }

  function fill(s) {
    FIELDS.forEach(([id, key, kind]) => {
      const node = document.getElementById(id);
      if (!node) return;
      if (kind === "check") {
        node.checked = s[key] !== false;
      } else if (kind === "range") {
        node.value = s[key] == null ? 1 : s[key];
        $("#scale-val").textContent = Number(node.value).toFixed(2);
      } else if (s[key] != null) {
        node.value = s[key];
      }
    });

    // 密钥框永远留空，只显示"已设置"提示
    const keyInput = $("#set-key");
    keyInput.value = "";
    keyInput.placeholder = s.api_key_set
      ? "已设置（" + (s.api_key_hint || "") + "）—— 留空表示不修改"
      : "sk-...";

    const voiceInput = $("#set-voice-key");
    voiceInput.value = "";
    voiceInput.placeholder = s.voice_api_key_set
      ? "已设置（" + (s.voice_api_key_hint || "") + "）—— 留空表示不修改"
      : "硅基流动 API Key";

    loadVoiceOptions();
  }

  /** 从后端拉音色列表，填进 datalist。失败也不影响其它设置项。 */
  async function loadVoiceOptions(patch) {
    const list = $("#voice-list");
    if (!list) return;
    try {
      const resp = await window.Kurisu.api("/api/voice/status");
      if (!resp.ok) return;
      const data = await resp.json();
      list.innerHTML = "";
      (data.voices || []).forEach((v) => {
        const option = document.createElement("option");
        option.value = v.id;
        option.label = v.label;
        list.appendChild(option);
      });
      // 勾选状态以后端为准
      if (data.voices && data.voices.length && !$("#set-voice-id").value) {
        $("#set-voice-id").placeholder =
          "留空使用默认音色（" + data.voices[0].short + "）";
      }
    } catch (e) {
      // 拿不到列表就保持手填
      console.warn("音色列表获取失败", e);
    }
  }

  async function testVoice() {
    const hint = $("#voice-test-hint");
    const provider = $("#set-voice-provider").value;
    const key = $("#set-voice-key").value.trim();
    const voiceId = $("#set-voice-id").value.trim();
    const language = $("#set-voice-language").value;

    hint.className = "hint";

    // 硅基流动要先把配置存下去，后端才用得上
    if (provider === "siliconflow") {
      if (!key) {
        hint.className = "hint bad";
        hint.textContent = "选了硅基流动，但上面的 Key 是空的 —— 先填 Key 再试听。";
        return;
      }
      try {
        const resp = await window.Kurisu.api("/api/settings", {
          method: "POST",
          body: {
            voice_api_key: key,
            voice_provider: provider,
            voice_language: language,
            // 留空时不覆盖后端已有的克隆音色
            ...(voiceId ? { voice_id: voiceId } : {}),
          },
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || ("HTTP " + resp.status));
        window.Kurisu.setSettings(data.settings);
        hint.textContent = "配置已保存，正在合成日语…";
      } catch (e) {
        hint.className = "hint bad";
        hint.textContent = "保存配置失败：" + e.message;
        return;
      }
    } else {
      hint.textContent = "正在用系统语音播放…";
    }

    try {
      await window.Voice.preview(provider);
      hint.className = "hint ok";
      hint.textContent = provider === "browser"
        ? "播放完了。系统语音不需要 Key，但音质一般。"
        : "播放完了。这就是克隆音色的效果。";
    } catch (err) {
      hint.className = "hint bad";
      hint.textContent = "试听失败：" + err.message;
    }
  }

  function collect() {
    const patch = {};
    FIELDS.forEach(([id, key, kind]) => {
      const node = document.getElementById(id);
      if (!node) return;
      if (kind === "check") patch[key] = node.checked;
      else if (kind === "range") patch[key] = parseFloat(node.value);
      else patch[key] = node.value.trim();
    });
    // 密钥：只有用户真填了才提交（空串后端会忽略，双保险）
    const key = $("#set-key").value.trim();
    if (key) patch.api_key = key;
    const voiceKey = $("#set-voice-key").value.trim();
    if (voiceKey) patch.voice_api_key = voiceKey;
    return patch;
  }

  async function save() {
    hint.textContent = "保存中…";
    try {
      const resp = await window.Kurisu.api("/api/settings", {
        method: "POST",
        body: collect(),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || ("HTTP " + resp.status));
      window.Kurisu.setSettings(data.settings);
      fill(data.settings);
      hint.textContent = "已保存";
      window.Kurisu.toast("设置已保存", "ok");
      setTimeout(() => (hint.textContent = ""), 2200);
    } catch (err) {
      hint.textContent = "";
      window.Kurisu.toast("保存失败：" + err.message, "bad");
    }
  }

  async function testKey() {
    testBox.className = "test-result";
    testBox.textContent = "测试中…";
    try {
      const patch = collect();
      const body = { chat_model: patch.chat_model };
      const key = $("#set-key").value.trim();
      if (key) body.api_key = key;
      const resp = await window.Kurisu.api("/api/settings/test", {
        method: "POST",
        body,
      });
      const data = await resp.json();
      if (data.ok) {
        testBox.className = "test-result ok";
        testBox.textContent =
          `连接成功\n模型：${data.model}\n回复：${data.reply}\n延迟：${data.latency_ms} ms`;
        window.Kurisu.toast("API 连接正常", "ok");
      } else {
        testBox.className = "test-result bad";
        testBox.textContent = "失败：" + (data.error || "未知错误");
        window.Kurisu.toast("API 连接失败", "bad");
      }
    } catch (err) {
      testBox.className = "test-result bad";
      testBox.textContent = "请求出错：" + err.message;
    }
  }

  /**
   * 在文件管理器里打开日志文件。
   *
   * 日志不在界面上显示（用户要求走文件），但得让人找得到它。
   */
  async function openLogFolder() {
    try {
      const resp = await global.Kurisu.api("/api/logs/open", { method: "POST" });
      const data = await resp.json();
      if (!data.ok) throw new Error(data.error || "打开失败");
      global.Kurisu.toast("已在文件管理器里打开", "ok");
    } catch (err) {
      global.Kurisu.toast("打开日志失败：" + err.message, "bad");
    }
  }

  // 事件绑定
  $("#btn-settings").addEventListener("click", open);
  $("#modal-close").addEventListener("click", close);
  $("#btn-save").addEventListener("click", save);
  const openLogBtn = $("#btn-open-log");
  if (openLogBtn) openLogBtn.addEventListener("click", openLogFolder);
  $("#btn-test-key").addEventListener("click", testKey);
  $("#btn-voice-test").addEventListener("click", testVoice);
  $("#btn-voice-stop").addEventListener("click", () => {
    window.Voice.stop();
    const hint = $("#voice-test-hint");
    hint.className = "hint";
    hint.textContent = "已停止。";
  });
  $("#set-scale").addEventListener("input", (e) => {
    $("#scale-val").textContent = Number(e.target.value).toFixed(2);
  });

  modal.addEventListener("click", (e) => {
    if (e.target === modal) close();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !modal.classList.contains("hidden")) close();
  });

  // 供 app.js 在缺 Key 时自动弹出
  window.Kurisu.openSettings = open;
})();
