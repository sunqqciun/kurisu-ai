/**
 * 语音播放 + 口型同步
 *
 * 两种后端：
 *   browser      —— 浏览器自带 speechSynthesis。**完全免费、零延迟、
 *                   不发任何网络请求**，所以默认用它。
 *   siliconflow  —— 调后端 /api/tts 拿 mp3，音质好但按量付费。
 *
 * 口型同步是**真的做的**：模型里有 ParamMouthOpenY（嘴张开闭合），
 * 说话时按节奏驱动这个参数。
 * 说明白一点：这不是根据音素算出来的精确口型，而是随音频包络开合，
 * 观感上够用，但别当成语音识别级的同步。
 */

(function (global) {
  "use strict";

  let settings = {};
  let audio = null;
  let lipTimer = null;
  let speaking = false;

  function el(id) { return document.getElementById(id); }

  function configure(next) {
    settings = next || {};
  }

  function enabled() {
    return !!settings.voice_enabled;
  }

  // ------------------------------------------------------------ 口型

  /** 按音量驱动嘴的张开程度。0..1 */
  function setMouth(value) {
    if (!global.Live2DStage || !Live2DStage.setMouth) return;
    Live2DStage.setMouth(Math.max(0, Math.min(1, value)));
  }

  function stopMouth() {
    if (lipTimer) {
      clearInterval(lipTimer);
      lipTimer = null;
    }
    setMouth(0);
  }

  /** 假包络：语速感来自随机抖动 + 正弦，比纯随和自然。 */
  function startMouth(amplitude) {
    stopMouth();
    let t = 0;
    const base = typeof amplitude === "number" ? amplitude : 0.55;
    lipTimer = setInterval(() => {
      t += 0.28;
      const wave = (Math.sin(t) + 1) / 2;
      const jitter = Math.random() * 0.35;
      setMouth(base * (0.45 * wave + 0.55 * jitter));
    }, 90);
  }

  // ------------------------------------------------------------ 播放

  function stop() {
    if (audio) {
      try { audio.pause(); } catch (e) { /* 忽略 */ }
      audio = null;
    }
    if (global.speechSynthesis) {
      try { global.speechSynthesis.cancel(); } catch (e) { /* 忽略 */ }
    }
    stopMouth();
    speaking = false;
  }

  function isSpeaking() {
    return speaking;
  }

  /** 浏览器自带 TTS：免费、零延迟 */
  function speakBrowser(text) {
    if (!global.speechSynthesis) {
      return Promise.reject(new Error("这个环境不支持浏览器语音"));
    }
    return new Promise((resolve, reject) => {
      const utter = new SpeechSynthesisUtterance(text);
      utter.lang = "zh-CN";
      utter.rate = 1.05;
      utter.pitch = 1.15;      // 稍微高一点，贴近年轻女性
      utter.volume = typeof settings.voice_volume === "number"
        ? settings.voice_volume : 1;

      const voices = global.speechSynthesis.getVoices() || [];
      const zh = voices.find((v) => /zh|Chinese/i.test(v.lang))
        || voices.find((v) => /zh|Chinese/i.test(v.name));
      if (zh) utter.voice = zh;

      utter.onstart = () => { speaking = true; startMouth(0.55); };
      utter.onend = () => { speaking = false; stopMouth(); resolve(); };
      utter.onerror = (e) => {
        speaking = false;
        stopMouth();
        reject(new Error("浏览器语音失败：" + (e.error || "未知")));
      };

      try {
        global.speechSynthesis.cancel();
        global.speechSynthesis.speak(utter);
      } catch (err) {
        speaking = false;
        stopMouth();
        reject(err);
      }
    });
  }

  // ------------------------------------------------------------ 分块流式播放

  let streamAbort = null;     // 当前流的中断句柄

  /**
   * 分块流式朗读：后端每合成好一块就推过来，立刻排队播。
   *
   * 为什么要这样：以前是「整段文本 → 一次合成 → 才出声」，
   * 用户看着文字已经出来了却要等 2~5 秒。分块后第一块好了就响。
   *
   * 播放用 Promise 链串起来，保证一块接一块、不重叠。
   */
  async function speakStreaming(text) {
    const sender = global.Kurisu.rawFetch || global.Kurisu.api;
    stop();

    let response;
    try {
      response = await sender("/api/tts/stream", {
        method: "POST",
        body: {
          text,
          voice: settings.voice_id || "",
          language: settings.voice_language || "display",
        },
      });
    } catch (err) {
      throw new Error("请求失败：" + err.message);
    }

    if (!response.ok) {
      let detail = "HTTP " + response.status;
      try {
        const data = await response.json();
        if (data.error) detail = data.error;
      } catch (e) { /* 忽略 */ }
      throw new Error(detail);
    }
    if (!response.body) throw new Error("这个环境不支持流式响应");

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let firstError = "";
    let played = 0;
    let firstAudioAt = 0;
    const startedAt = Date.now();
    const urls = [];

    // 播放串行链：块与块首尾相接，不重叠。
    // 后端一边合成一边推，这里一收到就排队，所以用户不必等全部合成完。
    let queue = Promise.resolve();

    const playOne = (b64) => {
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const blob = new Blob([bytes], { type: "audio/mpeg" });
      const url = URL.createObjectURL(blob);
      urls.push(url);
      return new Promise((resolve) => {
        const node = new Audio(url);
        node.volume = typeof settings.voice_volume === "number"
          ? settings.voice_volume : 1;
        audio = node;
        node.onplay = () => { speaking = true; startMouth(0.6); };
        node.onended = () => {
          stopMouth();
          URL.revokeObjectURL(url);
          resolve();
        };
        node.onerror = () => {
          // 单块失败不拖垮整条链，但**记下来**，不再静默跳过
          stopMouth();
          URL.revokeObjectURL(url);
          if (!firstError) firstError = "有一段音频播放失败";
          resolve();
        };
        node.play().catch((err) => {
          stopMouth();
          URL.revokeObjectURL(url);
          if (!firstError) firstError = "浏览器阻止了自动播放：" + err.message;
          resolve();
        });
      });
    };

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      let idx;
      while ((idx = buffer.indexOf("\n\n")) >= 0) {
        const block = buffer.slice(0, idx).trim();
        buffer = buffer.slice(idx + 2);
        if (!block.startsWith("data:")) continue;
        let event;
        try {
          event = JSON.parse(block.slice(5).trim());
        } catch (e) {
          continue;
        }

        if (event.t === "chunk" && event.audio) {
          played += 1;
          if (!firstAudioAt) {
            firstAudioAt = Date.now() - startedAt;
            console.log(`[voice] 首块音频到达 ${firstAudioAt}ms`);
          }
          setStatus(`正在朗读… ${event.index + 1}/${event.total}`);
          queue = queue.then(() => playOne(event.audio));
        } else if (event.t === "error" && !firstError) {
          firstError = event.text || "合成出错";
        }
      }
    }

    await queue;
    speaking = false;
    urls.forEach((u) => { try { URL.revokeObjectURL(u); } catch (e) { /* 忽略 */ } });
    audio = null;
    console.log(`[voice] 播放完成，${played} 块，首块 ${firstAudioAt}ms`);

    if (!played) throw new Error(firstError || "没有收到音频");
    return true;
  }

  /** SiliconFlow：走后端拿 mp3（非流式，作为分块失败的兜底） */
  async function speakRemote(text) {
    // 用 Kurisu.rawFetch —— 要的是音频二进制，不能走 api() 的 JSON 包装。
    // （曾经误写成 Kurisu.token()，那个方法根本不存在，直接报
    //   "global.Kurisu.token is not a function"。）
    const sender = global.Kurisu.rawFetch || global.Kurisu.api;
    const resp = await sender("/api/tts", {
      method: "POST",
      body: {
        text,
        voice: settings.voice_id || "",
        language: settings.voice_language || "display",
      },
    });

    if (!resp.ok) {
      let detail = "HTTP " + resp.status;
      try {
        const data = await resp.json();
        if (data.error) detail = data.error;
      } catch (e) { /* 服务端可能直接返回错误页 */ }
      throw new Error(detail);
    }

    const blob = await resp.blob();
    if (!blob.size) throw new Error("服务返回了空音频");

    const url = URL.createObjectURL(blob);
    return new Promise((resolve, reject) => {
      const node = new Audio(url);
      node.volume = typeof settings.voice_volume === "number"
        ? settings.voice_volume : 1;
      audio = node;

      node.onplay = () => { speaking = true; startMouth(0.6); };
      node.onended = () => {
        speaking = false;
        stopMouth();
        URL.revokeObjectURL(url);
        audio = null;
        resolve();
      };
      node.onerror = () => {
        speaking = false;
        stopMouth();
        URL.revokeObjectURL(url);
        audio = null;
        reject(new Error("音频播放失败"));
      };
      node.play().catch((err) => {
        speaking = false;
        stopMouth();
        URL.revokeObjectURL(url);
        audio = null;
        reject(new Error("浏览器阻止了自动播放：" + err.message));
      });
    });
  }

  /**
   * 朗读一段文字。
   * provider 缺省按设置走；browser 那条不需要 key，所以永远可用。
   */
  async function speak(text, providerOverride) {
    const body = String(text || "").trim();
    if (!body) return false;

    stop();
    const provider = providerOverride
      || settings.voice_provider || "browser";

    if (provider === "siliconflow") {
      try {
        // 优先走分块流式：第一块好了就出声，不用等整段
        await speakStreaming(body);
        return true;
      } catch (err) {
        console.warn("分块流式失败，退回整段合成：", err.message);
        try {
          await speakRemote(body);
          return true;
        } catch (err2) {
          console.warn("SiliconFlow 语音失败，改用浏览器语音：", err2.message);
          if (global.Kurisu && global.Kurisu.toast) {
            global.Kurisu.toast("语音服务出错，改用系统语音：" + err2.message, "bad");
          }
        }
      }
    }
    await speakBrowser(body);
    return true;
  }

  /**
   * 试听：验证 key 和音色配置对不对。
   *
   * 必须显式传 provider —— 之前 preview() 没传，导致即使设置里选了
   * 硅基流动，试听也永远走浏览器语音（用户听到的还是机器音）。
   */
  async function preview(provider, sample) {
    const chosen = provider || settings.voice_provider || "browser";
    return speak(sample || "こんにちは、牧瀬紅莉栖です。音声のテスト中です。",
                 chosen);
  }

  function init(cfg) {
    configure(cfg);
    // 浏览器首次拿到的语音列表可能是空的，等它加载
    if (global.speechSynthesis) {
      global.speechSynthesis.onvoiceschanged = () => { /* 触发一次加载 */ };
    }
    // 页面卸载时别留个声音在响
    global.addEventListener("beforeunload", stop);
  }

  global.Voice = {
    init, configure, enabled, speak, preview, stop, isSpeaking,
    speakStreaming,
  };
})(window);
