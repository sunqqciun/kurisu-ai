/**
 * 主逻辑：对话、小黑板、SSE 流、形象联动
 *
 * 口令来自 preload（桌面版）或 URL（浏览器调试用），
 * 所有请求都带上它。
 */

(function () {
  "use strict";

  // ---------------------------------------------------------------- 工具

  const $ = (sel) => document.querySelector(sel);
  const el = {
    messages: $("#messages"),
    input: $("#input"),
    send: $("#send"),
    statusText: $("#status-text"),
    board: $("#board"),
    boardEmpty: $("#board-empty"),
    boardStatus: $("#board-status"),
    boardBadge: $("#board-badge"),
    bubble: $("#bubble"),
    bubbleText: $("#bubble-text"),
    tabBoard: $("#tab-board"),
    views: {
      chat: $("#view-chat"),
      board: $("#view-board"),
    },
    stageFallback: $("#stage-fallback"),
    fbMsg: $("#fb-msg"),
    toastWrap: $("#toast-wrap"),
  };

  const desktopToken = (window.kurisuDesktop && window.kurisuDesktop.getToken())
    || new URL(location.href).searchParams.get("token")
    || "";

  let busy = false;
  let boardSections = 0;
  let settingsCache = {};

  function api(path, options) {
    const opts = Object.assign({}, options || {});
    opts.headers = Object.assign({}, opts.headers || {}, {
      "X-Kurisu-Token": desktopToken,
    });
    if (opts.body && typeof opts.body !== "string") {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    return fetch(path, opts);
  }

  function toast(message, kind) {
    const node = document.createElement("div");
    node.className = "toast" + (kind ? " " + kind : "");
    node.textContent = message;
    el.toastWrap.appendChild(node);
    setTimeout(() => {
      node.style.transition = "opacity .3s";
      node.style.opacity = "0";
      setTimeout(() => node.remove(), 320);
    }, kind === "bad" ? 5200 : 2800);
  }

  function setStatus(text) {
    el.statusText.textContent = text;
  }

  // ---------------------------------------------------------------- 视图切换

  const viewScroll = { chat: 0, board: 0 };
  let currentView = "chat";

  function switchView(name) {
    // 只读「当前可见视图」的滚动位置。隐藏视图的 scrollTop 是 0，读它没用。
    if (currentView === "chat") {
      viewScroll.chat = el.messages.scrollTop;
    } else {
      viewScroll.board = el.board.scrollTop;
    }

    document.querySelectorAll(".tab").forEach((tab) => {
      tab.classList.toggle("active", tab.dataset.view === name);
    });
    Object.entries(el.views).forEach(([key, node]) => {
      node.classList.toggle("active", key === name);
    });
    if (name === "board") {
      el.boardBadge.classList.add("hidden");
    }
    currentView = name;

    // 等 DOM 重新布局后再恢复目标视图的滚动位置
    requestAnimationFrame(() => {
      if (name === "chat") {
        el.messages.scrollTop = viewScroll.chat;
      } else {
        el.board.scrollTop = viewScroll.board;
      }
    });
  }

  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => switchView(tab.dataset.view));
  });

  // ---------------------------------------------------------------- 透明对话框

  let bubbleTimer = null;

  function showBubble(text, autoHideMs) {
    if (!settingsCache.bubble_enabled) return;
    // 短评里常有 $f^k$ 这类公式，要渲染而不是显示原始美元符号
    setRichText(el.bubbleText, text);
    el.bubble.classList.remove("hidden");
    if (bubbleTimer) clearTimeout(bubbleTimer);
    if (autoHideMs) {
      bubbleTimer = setTimeout(() => el.bubble.classList.add("hidden"), autoHideMs);
    }
  }

  function hideBubble() {
    el.bubble.classList.add("hidden");
    if (bubbleTimer) clearTimeout(bubbleTimer);
  }

  // ---------------------------------------------------------------- 渲染工具

  /**
   * 把一段文字渲染成带公式的 HTML。
   *
   * 为什么要从 textContent 换成这个：模型经常在短评里带 LaTeX
   * （「先拿 $f^k$ 开刀」），纯文本显示就是一堆美元符号。
   * MD.render 会先把文本转义再套自己的标签，所以不引入 HTML 注入风险。
   */
  /** 清理模型偶发的「调试垃圾」：内嵌 base64 图片、裸 HTML 标签。
   *  实测模型读不了 PDF 时会输出一大段 <img src="data:...base64,...">，
   *  既没用又把对话撑爆。渲染前统一清掉。 */
  function sanitizeReply(text) {
    let s = String(text || "");
    s = s.replace(
      /data:[a-z0-9.+-]+\/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]{200,}/gi,
      "[内嵌图片数据已省略]"
    );
    // 段落标签保留为换行；<br>/<b>/<i> 交给 MD.render 统一转成换行/强调。
    // 只去掉真正会捣乱的块级/媒体标签。
    s = s.replace(/<\/?p\b[^>]*>/gi, "\n");
    s = s.replace(/<\/?(?:img|table|thead|tbody|tr|td|th|div|span|font)\b[^>]*>/gi, "");
    return s;
  }

  function setRichText(node, text) {
    const clean = sanitizeReply(text);
    try {
      if (window.MD && window.MD.render) {
        node.innerHTML = window.MD.render(clean);
        return;
      }
    } catch (e) {
      console.warn("公式渲染失败，退回纯文本", e);
    }
    node.textContent = clean;
  }

  // ---------------------------------------------------------------- 消息渲染

  function addMessage(role, text, images) {
    const wrap = document.createElement("div");
    wrap.className = "msg " + (role === "user" ? "u" : "k");
    const who = document.createElement("div");
    who.className = "who";
    who.textContent = role === "user" ? "你" : "K";
    const body = document.createElement("div");
    body.className = "body";

    if (images && images.length) {
      const shots = document.createElement("div");
      shots.className = "shots";
      images.forEach((src) => {
        const img = document.createElement("img");
        img.src = src;
        img.alt = "附图";
        img.addEventListener("click", () => window.open(src, "_blank"));
        shots.appendChild(img);
      });
      body.appendChild(shots);
    }

    const bubble = document.createElement("div");
    bubble.className = "text";
    bubble.textContent = text || "";
    body.appendChild(bubble);

    // 助手消息挂一个朗读按钮
    if (role !== "user") {
      const speakBtn = document.createElement("button");
      speakBtn.className = "msg-speak";
      speakBtn.type = "button";
      speakBtn.textContent = "🔊 朗读";
      speakBtn.title = "朗读这条回复";
      speakBtn.addEventListener("click", async () => {
        if (window.Voice && Voice.isSpeaking()) {
          Voice.stop();
          speakBtn.textContent = "🔊 朗读";
          return;
        }
        speakBtn.textContent = "⏹ 停止";
        try {
          await Voice.speak(bubble.textContent || "");
        } catch (err) {
          toast("朗读失败：" + err.message, "bad");
        } finally {
          speakBtn.textContent = "🔊 朗读";
        }
      });
      body.appendChild(speakBtn);
    }

    wrap.appendChild(who);
    wrap.appendChild(body);
    el.messages.appendChild(wrap);
    el.messages.scrollTop = el.messages.scrollHeight;
    return bubble;
  }

  function addNote(text) {
    const node = document.createElement("div");
    node.className = "sys-note";
    // 支持多行（命令帮助里用得上）
    node.style.whiteSpace = "pre-wrap";
    node.style.textAlign = "left";
    node.style.maxWidth = "min(680px,94%)";
    node.textContent = text;
    el.messages.appendChild(node);
    el.messages.scrollTop = el.messages.scrollHeight;
    return node;
  }

  function addToolLine(text) {
    const node = document.createElement("div");
    node.className = "tool-line";
    node.textContent = text;
    el.messages.appendChild(node);
    el.messages.scrollTop = el.messages.scrollHeight;
    return node;
  }

  /** 本轮工具轨迹：默认一行，点开看每步明细。 */
  function addToolTrace(events) {
    if (!events || !events.length) return;
    const details = document.createElement("details");
    details.className = "tool-trace";
    const summary = document.createElement("summary");
    const names = events.map((e) => {
      const d = e.detail ? "(" + e.detail + ")" : "";
      return e.name + d + (e.denied ? " 被拒" : "");
    });
    summary.textContent = "🔧 本轮工具：" + names.join(" · ");
    details.appendChild(summary);
    const body = document.createElement("div");
    body.className = "tool-detail";
    body.textContent = events.map((e) => {
      const d = e.detail ? " " + e.detail : "";
      const state = e.denied ? "（被拒绝）" : (e.ok === false ? "（失败）" : "");
      return e.name + d + state;
    }).join("\n");
    details.appendChild(body);
    el.messages.appendChild(details);
    el.messages.scrollTop = el.messages.scrollHeight;
  }

  // ---------------------------------------------------------------- 小黑板

  function boardQuestion(userText, detailRaw) {
    // 优先取模型自己写的题目（detail 第一行，如「**解** x²-5x+6=0」），
    // 而不是用户原话（用户可能说「第三题你也做一下？」这种指代）。
    const firstLine = (detailRaw || "").trim().split("\n")[0] || "";
    const m = firstLine.match(/^\*\*(解|求|证|证明|化简|计算)\*\*\s*([\s\S]*)$/);
    if (m && m[2] && m[2].trim()) {
      return m[2].trim();
    }
    return userText;
  }

  function addBoardSection(userText, detailRaw, asideText) {
    if (boardSections === 0) el.boardEmpty.remove();

    const section = document.createElement("div");
    section.className = "board-section";

    const q = document.createElement("div");
    q.className = "board-q";
    q.innerHTML = "题目：" + MD.render(boardQuestion(userText, detailRaw));
    section.appendChild(q);

    const body = document.createElement("div");
    body.innerHTML = MD.render(detailRaw);
    section.appendChild(body);

    if (asideText) {
      const note = document.createElement("blockquote");
      note.textContent = asideText;
      section.appendChild(note);
    }

    el.board.appendChild(section);
    el.board.scrollTop = el.board.scrollHeight;
    boardSections++;
    el.boardStatus.textContent = `共 ${boardSections} 道题`;
  }

  function clearBoard() {
    el.board.innerHTML = "";
    el.board.appendChild(el.boardEmpty);
    boardSections = 0;
    el.boardStatus.textContent = "—";
  }

  // ---------------------------------------------------------------- 图片附件

  /** 待发送的图片：{dataUrl, name, note} */
  let pendingImages = [];
  const MAX_IMAGES = 4;

  function renderAttachments() {
    const strip = $("#attach-strip");
    const thumbs = $("#attach-thumbs");
    if (!pendingImages.length) {
      strip.classList.add("hidden");
      thumbs.innerHTML = "";
      return;
    }
    strip.classList.remove("hidden");
    thumbs.innerHTML = "";
    pendingImages.forEach((item, index) => {
      const box = document.createElement("div");
      box.className = "attach-thumb";
      const img = document.createElement("img");
      img.src = item.dataUrl;
      img.alt = item.name || ("图片 " + (index + 1));
      const del = document.createElement("button");
      del.textContent = "×";
      del.title = "移除";
      del.addEventListener("click", () => {
        pendingImages.splice(index, 1);
        renderAttachments();
      });
      box.appendChild(img);
      box.appendChild(del);
      thumbs.appendChild(box);
    });
    const total = pendingImages.reduce((sum, i) => sum + (i.bytes || 0), 0);
    $("#attach-note").textContent =
      pendingImages.length + " 张，共 " + Math.round(total / 1024) + " KB（已转 JPEG）";
  }

  /** 把任意来源的图交给后端压缩转码，成功后放进待发列表 */
  async function addImages(items) {
    const room = MAX_IMAGES - pendingImages.length;
    if (room <= 0) {
      toast("最多 " + MAX_IMAGES + " 张", "bad");
      return;
    }
    const batch = items.slice(0, room);
    setStatus("正在处理图片…");

    for (const item of batch) {
      try {
        let body;
        let headers = {};
        if (item instanceof File || item instanceof Blob) {
          const form = new FormData();
          form.append("image", item, item.name || "image.png");
          body = form;
        } else {
          headers["Content-Type"] = "application/json";
          body = JSON.stringify({ data: item });
        }
        const resp = await fetch("/api/prepare-image", {
          method: "POST",
          headers: Object.assign({ "X-Kurisu-Token": desktopToken }, headers),
          body,
        });
        const data = await resp.json();
        if (!resp.ok || !data.ok) {
          toast("图片处理失败：" + (data.error || ("HTTP " + resp.status)), "bad");
          continue;
        }
        pendingImages.push({
          dataUrl: data.data_url,
          name: (item && item.name) || "图片",
          bytes: data.bytes,
        });
      } catch (err) {
        toast("图片处理出错：" + err.message, "bad");
      }
    }
    renderAttachments();
    setStatus("就绪");
  }

  $("#btn-attach").addEventListener("click", () => {
    const picker = document.createElement("input");
    picker.type = "file";
    picker.accept = "image/*";
    picker.multiple = true;
    picker.addEventListener("change", () => addImages(Array.from(picker.files || [])));
    picker.click();
  });

  $("#attach-clear").addEventListener("click", () => {
    pendingImages = [];
    renderAttachments();
  });

  // 拖拽
  const chatView = $("#view-chat");
  ["dragenter", "dragover"].forEach((type) => {
    chatView.addEventListener(type, (e) => {
      e.preventDefault();
      chatView.classList.add("dragging");
    });
  });
  ["dragleave", "drop"].forEach((type) => {
    chatView.addEventListener(type, (e) => {
      e.preventDefault();
      if (type === "dragleave" && chatView.contains(e.relatedTarget)) return;
      chatView.classList.remove("dragging");
    });
  });
  chatView.addEventListener("drop", (e) => {
    const files = Array.from((e.dataTransfer && e.dataTransfer.files) || [])
      .filter((f) => f.type.startsWith("image/"));
    if (files.length) addImages(files);
  });

  // 粘贴（截图工具复制后直接 Ctrl+V 很常用）
  el.input.addEventListener("paste", (e) => {
    const items = Array.from((e.clipboardData && e.clipboardData.items) || []);
    const files = items.filter((i) => i.type.startsWith("image/"))
      .map((i) => i.getAsFile())
      .filter(Boolean);
    if (files.length) {
      e.preventDefault();
      addImages(files);
    }
  });

  // ---------------------------------------------------------------- 本地命令

  /** 模型自带的资源清单 */
  const EXPRESSIONS = ["neutral", "smile1", "smile2", "joy", "shy", "shy2",
                       "surprise", "sadness", "unhappy", "anger"];
  const MOTIONS = ["neutral", "anger", "joy", "sadness", "shy", "shy2",
                   "smile1", "smile2", "surprise", "unhappy",
                   "random1", "random2", "random3", "random4", "random5"];
  const EMOTIONS = Object.keys({
    neutral: 1, happy: 1, joy: 1, shy: 1, shy2: 1,
    surprise: 1, sad: 1, unhappy: 1, angry: 1,
  });

  const HELP_TEXT = [
    "本地命令（不调用 API，不花 token）：",
    "  /expr <名字>      切表情，如 /expr anger",
    "  /expr            随机切一个表情",
    "  /exprs           列出所有表情",
    "  /motion <名字>    播动作，如 /motion random3",
    "  /motions         列出所有动作",
    "  /emotion <名字>   测试情绪联动（表情+动作一起）",
    "  /emotions        列出所有情绪",
    "  /emote <文字>     用真实情绪检测跑一遍，看会切到什么",
    "  /hide /show      隐藏/显示形象",
    "",
    "记忆管理（不调用 API）：",
    "  /memory          列出全部长期记忆",
    "  /memory stats    统计",
    "  /memory add <主题> = <内容>   手工加一条",
    "  /memory del <id>            删掉一条",
    "  /memory confirm <id>        把「可能」升级为「确认」",
    "  /recall <关键词>  看看会召回哪些记忆",
    "",
    "  /help            显示这份帮助",
  ].join("\n");

  // 这些交给后端执行（和 CLI 用同一套 MemoryManager.handle_command）
  const MEMORY_PREFIXES = ["/memory", "/recall"];

  function isMemoryCommand(text) {
    const lowered = text.trim().toLowerCase();
    return MEMORY_PREFIXES.some((p) => lowered === p || lowered.startsWith(p + " "));
  }

  async function runMemoryCommand(text) {
    setStatus("读取记忆…");
    try {
      const resp = await api("/api/memory/command", {
        method: "POST",
        body: { command: text },
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) {
        addNote("记忆命令失败：" + (data.error || ("HTTP " + resp.status)));
      } else {
        addNote(data.text);
      }
    } catch (err) {
      addNote("记忆命令出错：" + err.message);
    }
    setStatus("就绪");
  }

  function runLocalCommand(raw) {
    const text = raw.trim();
    if (!text.startsWith("/")) return false;

    const [head, ...rest] = text.slice(1).split(/\s+/);
    const cmd = head.toLowerCase();
    const arg = rest.join(" ").trim();

    const isOneOf = (name, list) => list.some((x) => x.toLowerCase() === name.toLowerCase());

    switch (cmd) {
      case "help":
        addNote(HELP_TEXT);
        return true;

      case "exprs":
        addNote("可用表情（共 " + EXPRESSIONS.length + " 个）：\n" + EXPRESSIONS.join("、"));
        return true;

      case "motions":
        addNote("可用动作（共 " + MOTIONS.length + " 个）：\n" + MOTIONS.join("、"));
        return true;

      case "emotions":
        addNote("可测情绪（共 " + EMOTIONS.length + " 个）：\n" + EMOTIONS.join("、") +
                "\n（每个情绪会映射到对应的表情+动作，映射表在 live2d-stage.js）");
        return true;

      case "expr":
      case "expression": {
        if (!arg) {
          const pick = EXPRESSIONS[Math.floor(Math.random() * EXPRESSIONS.length)];
          const ok = Live2DStage.setExpression(pick);
          addNote((ok ? "随机切到表情：" : "切表情失败：") + pick);
          return true;
        }
        if (!isOneOf(arg, EXPRESSIONS)) {
          addNote("没有这个表情：" + arg + "\n可用的：" + EXPRESSIONS.join("、"));
          return true;
        }
        const ok = Live2DStage.setExpression(arg);
        addNote(ok ? "已切到表情：" + arg : "切表情失败：" + arg);
        return true;
      }

      case "motion": {
        if (!arg) {
          const pick = MOTIONS[Math.floor(Math.random() * MOTIONS.length)];
          const ok = Live2DStage.playMotion(pick);
          addNote((ok ? "随机播放动作：" : "播动作失败：") + pick);
          return true;
        }
        if (!isOneOf(arg, MOTIONS)) {
          addNote("没有这个动作：" + arg + "\n可用的：" + MOTIONS.join("、"));
          return true;
        }
        const ok = Live2DStage.playMotion(arg);
        addNote(ok ? "已播放动作：" + arg : "播动作失败：" + arg);
        return true;
      }

      case "emotion": {
        if (!arg || !isOneOf(arg, EMOTIONS)) {
          addNote("用法：/emotion <名字>\n可用的：" + EMOTIONS.join("、"));
          return true;
        }
        const hit = EMOTIONS.find((x) => x.toLowerCase() === arg.toLowerCase());
        Live2DStage.reactTo(hit);
        addNote("已应用情绪：" + hit);
        return true;
      }

      case "emote":
      case "detect": {
        if (!arg) {
          addNote("用法：/emote 一句话\n例：/emote 哼，才不是为了你");
          return true;
        }
        const emo = Live2DStage.detectEmotion(arg);
        Live2DStage.reactTo(emo);
        addNote(
          "输入：" + arg + "\n" +
          "检测到的情绪：" + emo + "\n" +
          "（已应用对应表情与动作）"
        );
        return true;
      }

      case "hide":
        Live2DStage.setVisible(false);
        hideBubble();
        addNote("形象已隐藏。用 /show 恢复。");
        return true;

      case "show":
        Live2DStage.setVisible(true);
        addNote("形象已显示。");
        return true;

      default:
        // 交给后端处理的命令（/memory 系列）别在这里报「未知命令」
        if (MEMORY_PREFIXES.some((p) => ("/" + cmd) === p)) return false;
        addNote("未知命令 /" + cmd + "。输入 /help 看可用命令。");
        return true;
    }
  }

  // ---------------------------------------------------------------- 发送

  async function send() {
    const text = el.input.value.trim();
    if ((!text && !pendingImages.length) || busy) return;

    // 本地命令：不进对话、不调 API（带图时命令无意义，也走命令）
    if (text.startsWith("/") && !pendingImages.length) {
      el.input.value = "";
      el.input.style.height = "auto";
      addMessage("user", text);
      // 记忆命令要问后端（和 CLI 共用同一套实现），其余纯本地
      if (isMemoryCommand(text)) {
        await runMemoryCommand(text);
      } else {
        runLocalCommand(text);
      }
      return;
    }

    // 取出这一轮的图，并清空待发列表
    const shotUrls = pendingImages.map((i) => i.dataUrl);
    const outgoingImages = pendingImages.slice();
    pendingImages = [];
    renderAttachments();

    busy = true;
    el.send.disabled = true;
    $("#btn-attach").disabled = true;
    el.input.value = "";
    el.input.style.height = "auto";

    addMessage("user", text, shotUrls);
    const target = addMessage("assistant", "");
    const caret = document.createElement("span");
    caret.className = "caret";
    target.appendChild(caret);

    let acc = "";
    let aside = "";
    let detail = "";
    const toolEvents = [];
    let isMath = false;
    let isProof = false;
    // 要不要把这一轮产出放到小黑板。**和 isMath 不是一回事**：
    // isMath 决定后端走数学流；isBoard 只管显示。
    // 「读桌面作业文件夹然后解题」这类请求走的是通用 agent 流（有读文件能力），
    // 但答案依然该上黑板 —— 所以后端单独给了 board 信号。
    let isBoard = false;
    let lastEmotion = "neutral";

    try {
      const resp = await api("/api/chat", {
        method: "POST",
        body: {
          message: text,
          images: outgoingImages.map((i) => i.dataUrl),
        },
      });

      if (!resp.ok) {
        let payload = {};
        try { payload = await resp.json(); } catch (e) { /* 忽略 */ }
        const message = payload.message || payload.error || ("HTTP " + resp.status);
        caret.remove();
        target.textContent = "";
        // 错误细节进日志，对话里只说人话
        if (window.Logs) window.Logs.reportToServer("发送失败：" + message, "error");
        addNote(payload.error === "no_api_key"
          ? "还没配置 API Key。点右上角「设置」填一个你自己的 Key。"
          : "出了点问题，详细错误记在日志文件里了。");
        if (payload.error === "no_api_key") {
          // openSettings 定义在 settings.js 的作用域里，这里**不能裸调用**——
          // 那会抛 ReferenceError，把后面的自动朗读整段跳过（真的踩到了，
          // 而且 boot() 里同一个坑已经修过一次）。
          try {
            if (typeof window.Kurisu.openSettings === "function") {
              window.Kurisu.openSettings();
            }
          } catch (e) {
            console.warn("自动打开设置失败", e);
          }
        }
        busy = false;
        el.send.disabled = false;
        $("#btn-attach").disabled = false;
        // 出错也用语音说一声，而不是静悄悄的
        autoSpeak(false, "", message);
        return;
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        let idx;
        while ((idx = buffer.indexOf("\n\n")) >= 0) {
          const raw = buffer.slice(0, idx).trim();
          buffer = buffer.slice(idx + 2);
          if (!raw.startsWith("data:")) continue;

          let ev;
          try { ev = JSON.parse(raw.slice(5).trim()); } catch (e) { continue; }

          switch (ev.t) {
            case "meta":
              isMath = !!ev.math;
              isProof = !!ev.proof;
              // board 由后端在**生成完后**按「答案有没有数学」算好，
              // 前端不再自己判断，只照它切视图。
              isBoard = !!ev.board;
              if (isBoard && settingsCache.blackboard_enabled) {
                switchView("board");
              }
              break;

            case "chunk":
              acc += ev.text;
              // 流式过程中用纯文本（每块重渲染太慢），
              // 等这一轮结束再整体渲染公式。
              target.textContent = acc;
              target.appendChild(caret);
              el.messages.scrollTop = el.messages.scrollHeight;
              // 句子边界时顺带更新嘴边的话
              if (/[。！？.!?]\s*$/.test(ev.text)) {
                showBubble(MD.plain(acc, 46), 9000);
                const emo = Live2DStage.detectEmotion(acc);
                if (emo !== lastEmotion) {
                  lastEmotion = emo;
                  Live2DStage.reactTo(emo);
                }
              }
              break;

            case "aside":
              aside = ev.text;
              showBubble(aside, 16000);
              Live2DStage.reactTo(Live2DStage.detectEmotion(aside));
              break;

            case "detail":
              detail = ev.text;
              break;

            case "tool":
              setStatus("用到了工具：" + (ev.name || "?") +
                        (ev.detail ? "（" + ev.detail + "）" : "") +
                        (ev.denied ? "（被拒绝）" : ""));
              toolEvents.push({
                name: ev.name || "?",
                detail: ev.detail || "",
                ok: ev.ok !== false,
                denied: !!ev.denied,
              });
              if (window.Logs) {
                window.Logs.reportToServer(
                  "工具 " + (ev.name || "?") +
                  (ev.detail ? " " + ev.detail : "") + "：" +
                  (ev.denied ? "被用户拒绝" : (ev.ok ? "成功" : "失败")),
                  ev.denied ? "warn" : "info");
              }
              break;

            case "pending_tool":
              // 工具马上要执行（可能等审批）——给个状态，不写进对话
              setStatus("正在调用工具：" + (ev.name || "?") +
                        (ev.detail ? "（" + ev.detail + "）" : ""));
              break;

            case "phase":
              setStatus(ev.text);
              break;

            case "memory":
              // 记忆命中细节进日志，不占对话气泡
              if (ev.items && ev.items.length && window.Logs) {
                window.Logs.reportToServer("用到记忆：" + ev.items.join("；"), "info");
              }
              break;

            case "memory_saved":
              // 记忆写入也进日志
              if (window.Logs) window.Logs.reportToServer("长期记忆已更新：" + ev.text, "info");
              break;

            case "approval":
              // 权限闸门在等服务端用户决定。弹出来让他点。
              if (window.Approval) window.Approval.ask(ev);
              break;

            case "error":
              // 详细报错进日志；对话里只留一句用户能看懂的话。
              // 技术细节（异常类型、堆栈）对用户没意义，但对排查有用。
              if (window.Logs) window.Logs.reportToServer("错误：" + ev.text, "error");
              addNote("出了点问题，详细错误记在日志文件里了。");
              // 关键：把内容写进 acc。
              // 后端把 401 之类当成 SSE 里的 error 事件发（HTTP 仍是 200），
              // 所以 resp.ok 为 true、走不到下面的错误分支，acc 会一直是空的，
              // 结果 finally 里的自动朗读因为「没内容」被跳过——
              // 用户看到气泡空着、也听不到声音。踩过。
              if (!acc) {
                acc = String(ev.text || "出错了");
                setRichText(target, acc);
              }
              break;

            default:
              break;
          }
        }
      }
    } catch (err) {
      addNote("连接出错：" + (err && err.message ? err.message : err));
    } finally {
      caret.remove();

      if (isProof && detail) {
        // 证明：草稿进小黑板。**措辞必须是「草稿」**——没有真的验证过
        // 就不能说「已证明」，这是诚实原则。
        setRichText(target, aside || "证明草稿已写在小黑板上。");
        addBoardSection(text, detail, aside || "证明草稿（未经形式化验证）");
        el.boardBadge.classList.remove("hidden");
        setStatus("证明草稿完成");
      } else if (isBoard && detail) {
        // 数学题 / 「读作业文件然后解题」：正文区显示短评，完整过程进小黑板
        setRichText(target, aside || "完整推导已写在小黑板上。");
        addBoardSection(text, detail, aside);
        el.boardBadge.classList.remove("hidden");
        Live2DStage.reactTo("neutral");
        setStatus("推导完成");
      } else if (!acc) {
        target.textContent = "……";
      } else {
        // 这一轮结束，整段渲染公式（流式期间是纯文本，为了速度）
        setRichText(target, acc);
        showBubble(MD.plain(acc, 46), 9000);
      }

      // 本轮用过哪些工具：留在对话里，能点开看明细（证据可见）
      addToolTrace(toolEvents);

      busy = false;
      el.send.disabled = false;
      $("#btn-attach").disabled = false;
      el.input.focus();

      // 自动朗读。放在最后、并且**自带 try**——
      // 前面任何一步出错都不能把它带掉（这个坑踩过两次）。
      autoSpeak(isMath || isProof, aside, acc);
    }
  }

  /**
   * 回复完成后自动朗读。
   *
   * 独立成函数的原因：以前这段代码混在 send() 的 finally 里，
   * 前面一抛异常就整段被跳过，用户点朗读才有声音。
   */
  function autoSpeak(isMathOrProof, aside, acc) {
    try {
      if (!window.Voice || !Voice.enabled()) return;
      // 数学/证明题念短评（过程太长，念出来没意义）；普通回复念正文
      const toSay = isMathOrProof ? (aside || "") : (acc || "");
      if (!toSay.trim()) return;
      Promise.resolve(Voice.speak(toSay)).catch((err) => {
        console.warn("自动朗读失败", err);
        // interrupted 是"被下一次朗读打断"，属正常，不打扰用户
        if (err && err.message && err.message !== "interrupted") {
          toast("自动朗读失败：" + err.message, "bad");
        }
      });
    } catch (e) {
      console.warn("自动朗读异常", e);
    }
  }

  // ---------------------------------------------------------------- 输入框

  el.send.addEventListener("click", send);
  el.input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  });
  el.input.addEventListener("input", () => {
    el.input.style.height = "auto";
    el.input.style.height = Math.min(el.input.scrollHeight, 170) + "px";
  });

  // ---------------------------------------------------------------- 真帆（管理者）
  const maho = {
    messages: $("#maho-messages"),
    input: $("#maho-input"),
    send: $("#maho-send"),
    status: $("#maho-status"),
    busy: false,
  };

  function mahoOpen() {
    $("#maho-modal").classList.remove("hidden");
    setTimeout(() => maho.input.focus(), 30);
  }
  function mahoClose() {
    $("#maho-modal").classList.add("hidden");
  }

  function mahoAddMessage(role, text) {
    const wrap = document.createElement("div");
    wrap.className = "mmsg " + (role === "user" ? "u" : "m");
    if (role !== "user") {
      const av = document.createElement("img");
      av.className = "mmsg-avatar";
      av.src = "/static/maho-rounded.png";
      av.alt = "真帆";
      wrap.appendChild(av);
    }
    const body = document.createElement("div");
    body.className = "mmsg-body";
    const bubble = document.createElement("div");
    bubble.className = "mmsg-text";
    bubble.textContent = text || "";
    body.appendChild(bubble);
    wrap.appendChild(body);
    maho.messages.appendChild(wrap);
    maho.messages.scrollTop = maho.messages.scrollHeight;
    return bubble;
  }

  async function mahoSend() {
    const text = maho.input.value.trim();
    if (!text || maho.busy) return;
    maho.busy = true;
    maho.send.disabled = true;
    maho.input.value = "";
    maho.status.textContent = "…";

    mahoAddMessage("user", text);
    const target = mahoAddMessage("assistant", "");

    try {
      const resp = await api("/api/maho/chat", {
        method: "POST",
        body: { message: text },
      });
      let payload = {};
      try { payload = await resp.json(); } catch (e) { /* 忽略 */ }
      if (!resp.ok) {
        target.textContent = "";
        maho.status.textContent = payload.error || payload.message || ("HTTP " + resp.status);
      } else {
        target.textContent = payload.reply || "";
        maho.status.textContent = "—";
      }
    } catch (e) {
      target.textContent = "（连不上后端）";
      maho.status.textContent = "连不上后端：" + e.message;
    } finally {
      maho.busy = false;
      maho.send.disabled = false;
    }
  }

  $("#btn-maho").addEventListener("click", mahoOpen);
  $("#maho-close").addEventListener("click", mahoClose);
  $("#maho-modal").addEventListener("click", (ev) => {
    if (ev.target.id === "maho-modal") mahoClose();
  });
  maho.send.addEventListener("click", mahoSend);
  maho.input.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      mahoSend();
    }
  });
  maho.input.addEventListener("input", () => {
    maho.input.style.height = "auto";
    maho.input.style.height = Math.min(maho.input.scrollHeight, 140) + "px";
  });

  // ---------------------------------------------------------------- 启动

  async function loadSettings() {
    try {
      const resp = await api("/api/settings");
      if (resp.ok) {
        settingsCache = await resp.json();
        applySettingsToUI(settingsCache);
      }
    } catch (e) {
      console.warn("读取设置失败", e);
    }
  }

  function applySettingsToUI(s) {
    Live2DStage.setVisible(s.show_live2d !== false);
    Live2DStage.setScale(s.live2d_scale || 1);
    if (s.show_live2d === false) hideBubble();
  }

  async function boot() {
    // 开机动画先跑起来。它同时承担一个实际作用：
    // 遮住 Live2D 模型的加载时间，避免看到空白舞台。
    if (window.Boot) {
      try {
        window.Boot.boot();
      } catch (e) {
        console.warn("开机动画启动失败，直接进界面", e);
      }
    }

    // 语音模块先初始化，免得第一次朗读时还没配置
    if (window.Voice) {
      try {
        Voice.init(settingsCache);
      } catch (e) {
        console.warn("语音模块初始化失败", e);
      }
    }

    // 健康检查
    let health = {};
    try {
      const resp = await api("/api/health");
      health = await resp.json();
    } catch (e) {
      addNote("连不上后端。");
      if (window.Boot) window.Boot.finish(true);
      return;
    }

    await loadSettings();

    // 设置到手后再校准一次语音配置
    if (window.Voice) Voice.configure(settingsCache);
    if (window.Approval) {
      try { window.Approval.init(); } catch (e) { console.warn('审批弹窗初始化失败', e); }
    if (window.Logs) {
      try { window.Logs.init(); } catch (e) { console.warn('日志上报初始化失败', e); }
    }
    }

    // 首次启动：先走向导（让用户自己决定 API Key 和隐私边界）
    const needWizard = !settingsCache.onboarded;
    if (needWizard && window.Wizard) {
      try {
        window.Wizard.init();
        window.Wizard.open({
          chat_model: settingsCache.chat_model,
          read_scope: settingsCache.read_scope,
          watch_enabled: settingsCache.watch_enabled,
          watch_private_skip: settingsCache.watch_private_skip,
        });
      } catch (e) {
        console.warn("向导启动失败", e);
      }
    } else if (!health.has_key) {
      addNote("还没有配置 API Key。点右上角「设置」填一个你自己的 Key。");
      // 注意：openSettings 定义在 settings.js 里（独立作用域），
      // 这里必须通过 window.Kurisu 调用，而且 settings.js 可能还没执行完，
      // 所以要容错——绝不能因为这一步抛异常而中断后面的 Live2D 初始化。
      try {
        if (typeof window.Kurisu.openSettings === "function") {
          window.Kurisu.openSettings();
        } else {
          setTimeout(() => {
            if (typeof window.Kurisu.openSettings === "function") {
              window.Kurisu.openSettings();
            }
          }, 250);
        }
      } catch (e) {
        console.warn("自动打开设置失败", e);
      }
    }

    // 形象
    let stageReady = null;
    if (!health.live2d) {
      el.stageFallback.classList.remove("hidden");
      el.fbMsg.textContent = "模型目录缺失：live2d/kurisu/";
    } else {
      stageReady = Live2DStage.init($("#live2d"))
        .then(() => {
          setStatus("形象已加载");
          Live2DStage.reactTo("neutral");
        })
        .catch((err) => {
          el.stageFallback.classList.remove("hidden");
          el.fbMsg.textContent =
            "形象加载失败：\n" + (err && err.message ? err.message : err) +
            "\n\n对话仍然可以正常使用。";
          console.warn("Live2D 初始化失败", err);
        });
    }

    window.addEventListener("resize", () => Live2DStage.resize());
    addNote("牧濑红莉栖已上线。她记得你说过的事。");

    // 揭幕时机：动画跑完 **并且** 形象就绪（或加载失败），
    // 两者取较晚的那个——这样不会出现「动画完了但形象还在转圈」。
    if (window.Boot) {
      const bootDone = new Promise((resolve) => window.Boot.onDone(resolve));
      Promise.all([bootDone, stageReady || Promise.resolve()]).then(() => {
        el.input.focus();
      });
    } else {
      el.input.focus();
    }
  }

  // 屏幕洞察通知：轮询未读建议，有就让任务栏图标闪烁（可选的主动朗读）。
  // 用轮询而不是常驻 SSE —— 洞察是后台低频事件（几分钟一次），
  // 10 秒轮询一个轻量本地接口足够，也不用额外维护一条长连接。
  const spokenSuggestionIds = new Set();   // 已朗读过的建议 id，避免每 10 秒重复念

  async function pollWatchSuggestions() {
    if (!settingsCache.watch_enabled) return;
    try {
      const resp = await api("/api/watch/pending");
      if (!resp.ok) return;
      const data = await resp.json();
      const suggestions = data.suggestions || [];
      if (suggestions.length === 0) return;

      // 任务栏图标闪烁
      if (window.kurisuDesktop && window.kurisuDesktop.flashFrame) {
        window.kurisuDesktop.flashFrame(true);
      }

      // 主动朗读（开关 + 只对没见过的新建议；去重，别重复念）
      if (settingsCache.watch_speak && window.Voice) {
        for (const s of suggestions) {
          if (spokenSuggestionIds.has(s.id)) continue;
          spokenSuggestionIds.add(s.id);
          try {
            await window.Voice.speak(s.text);
          } catch (e) {
            console.warn("朗读建议失败", e);
          }
        }
      }
    } catch (e) {
      // 后端没起来/接口报错都静默，别在后台刷报错
    }
  }

  // 用户回到窗口 = 已经看到了 → 停止闪烁 + 标记已读
  window.addEventListener("focus", () => {
    if (window.kurisuDesktop && window.kurisuDesktop.flashFrame) {
      window.kurisuDesktop.flashFrame(false);
    }
    api("/api/watch/ack", { method: "POST", body: {} }).catch(() => {});
  });

  setInterval(pollWatchSuggestions, 10000);

  // 暴露给 settings.js / voice.js 用
  window.Kurisu = {
    api, toast, openSettings: () => {}, loadSettings,
    getSettings: () => settingsCache,
    setSettings: (s) => { settingsCache = s; applySettingsToUI(s); },
    hideBubble, showBubble, setStatus,
    // 取访问口令。voice.js 要自己发请求拿音频二进制，不能只靠 api()
    // 那个 JSON 包装。之前漏导出，导致 Kurisu.token is not a function。
    getToken: () => desktopToken,
    // 需要原始 Response（音频 blob 等非 JSON）时用这个
    rawFetch: (path, options) => {
      const opts = Object.assign({}, options || {});
      opts.headers = Object.assign({}, opts.headers || {}, {
        "X-Kurisu-Token": desktopToken,
      });
      if (opts.body && typeof opts.body !== "string") {
        opts.headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify(opts.body);
      }
      return fetch(path, opts);
    },
  };

  boot();
})();
