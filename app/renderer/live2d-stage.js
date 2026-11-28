/**
 * Live2D 形象舞台
 *
 * 依赖本地引擎（pixi.min.js + live2d.min.js + live2dcubismcore.min.js + index.min.js），
 * 全部从 /vendor/ 加载，不依赖任何 CDN。
 *
 * 对外接口：
 *   init(canvas)           初始化
 *   setScale(v)            设置大小倍率
 *   setVisible(bool)       显示/隐藏
 *   setExpression(name)    切表情
 *   playMotion(group)      播动作
 *   reactTo(sentiment)     按情绪自动切表情/动作
 *   resize()               窗口变化后重排
 */

(function (global) {
  "use strict";

  const MODEL_URL = "/model/" + encodeURIComponent("红莉栖.model3.json");

  let app = null;
  let model = null;
  let canvasEl = null;
  let userScale = 1.0;
  let ready = false;
  let missing = [];
  let resizeObserver = null;   // 监听容器尺寸变化（比 window.resize 可靠）

  /** 情绪 -> 表情/动作 映射。名字来自模型清单。 */
  const EMOTION_MAP = {
    neutral:  { expression: "neutral",  motion: "neutral"  },
    happy:    { expression: "smile1",   motion: "smile1"   },
    joy:      { expression: "joy",      motion: "joy"      },
    shy:      { expression: "shy",      motion: "shy"      },
    shy2:     { expression: "shy2",     motion: "shy2"     },
    surprise: { expression: "surprise", motion: "surprise" },
    sad:      { expression: "sadness",  motion: "sadness"  },
    unhappy:  { expression: "unhappy",  motion: "unhappy"  },
    angry:    { expression: "anger",    motion: "anger"    },
  };

  let currentEmotion = "neutral";

  // 模型的「基准尺寸」——初始化时量一次就固定下来。
  //
  // 以前是每次 layout 现算 `model.width / model.scale.x` 反推，
  // 但这依赖 PIXI 的当前状态：窗口最大化时 PIXI 的 resize 还没跑完，
  // 反推出来的基准就是脏的，于是位置和大小都不对（表现为「最大化不变大，
  // 最小化时才延迟适应」）。量一次、存起来，就不再受时序影响。
  let baseWidth = 0;
  let baseHeight = 0;

  function checkEngines() {
    const missingList = [];
    if (typeof global.PIXI === "undefined") missingList.push("pixi.min.js");
    if (typeof global.Live2DCubismCore === "undefined") missingList.push("live2dcubismcore.min.js");
    if (typeof global.PIXI !== "undefined" && !global.PIXI.live2d) missingList.push("index.min.js");
    return missingList;
  }

  function stageSize() {
    // 以**容器的实际布局尺寸**为准，而不是 PIXI renderer 的内部尺寸——
    // 后者在 resize 中途是旧值，用它就会算错。
    const host = canvasEl && (canvasEl.parentElement || canvasEl);
    if (host && host.clientWidth && host.clientHeight) {
      return { w: host.clientWidth, h: host.clientHeight };
    }
    if (app) {
      return {
        w: app.renderer.width / app.renderer.resolution,
        h: app.renderer.height / app.renderer.resolution,
      };
    }
    return { w: 0, h: 0 };
  }

  function layout() {
    if (!model || !app) return;
    if (!baseWidth || !baseHeight) return;

    const { w, h } = stageSize();
    if (!w || !h) return;

    // 角色占高度约 82%，不超出宽度
    const fitH = (h * 0.82) / baseHeight;
    const fitW = (w * 0.94) / baseWidth;
    const s = Math.min(fitH, fitW) * userScale;

    model.scale.set(s);
    model.x = w / 2 - (baseWidth * s) / 2;
    model.y = h - baseHeight * s + h * 0.03;

    // 让 PIXI 的绘制缓冲跟上容器尺寸，否则放大会糊
    const host = canvasEl && (canvasEl.parentElement || canvasEl);
    if (host && app.renderer && typeof app.renderer.resize === "function") {
      if (app.renderer.width !== Math.round(w * (app.renderer.resolution || 1))
          || app.renderer.height !== Math.round(h * (app.renderer.resolution || 1))) {
        app.renderer.resize(w, h);
      }
    }
  }

  /** 容器尺寸一变就重排。比监听 window.resize 靠谱：
   *  最大化/还原/分屏/DOM 布局变化都能捕捉到。 */
  function watchResize() {
    const host = canvasEl && (canvasEl.parentElement || canvasEl);
    if (!host) return;

    if (resizeObserver) {
      try { resizeObserver.disconnect(); } catch (e) { /* 忽略 */ }
    }

    if (typeof global.ResizeObserver === "function") {
      resizeObserver = new global.ResizeObserver(() => layout());
      resizeObserver.observe(host);
    }
    // 兜底：某些环境下 ResizeObserver 不触发（例如窗口从最小化恢复）
    global.addEventListener("resize", () => layout());
    global.addEventListener("orientationchange", () => layout());
  }

  function init(canvas) {
    canvasEl = canvas;
    missing = checkEngines();
    if (missing.length) {
      return Promise.reject(new Error("缺少引擎： " + missing.join("、")));
    }

    app = new global.PIXI.Application({
      view: canvas,
      backgroundAlpha: 0,
      antialias: true,
      autoStart: true,
      // 刻意**不用 resizeTo**：它把尺寸管理交给 PIXI 自己的调度，
      // 窗口最大化时不一定及时触发。我们改用 ResizeObserver 自己管。
      resolution: Math.min(global.devicePixelRatio || 1, 2),
    });

    return global.PIXI.live2d.Live2DModel.from(MODEL_URL, {
      autoInteract: true,
      idleMotionGroup: "neutral",
    }).then((m) => {
      model = m;
      app.stage.addChild(model);
      ready = true;
      // 量一次基准尺寸，之后一直用它
      baseWidth = model.width;
      baseHeight = model.height;
      layout();
      watchResize();
      // 开场待机
      try { model.motion("neutral"); } catch (e) { /* 无该动作也不影响 */ }
      return m;
    });
  }

  function setScale(value) {
    userScale = Math.max(0.3, Math.min(2.5, Number(value) || 1));
    layout();
  }

  function setVisible(visible) {
    if (canvasEl) canvasEl.style.visibility = visible ? "visible" : "hidden";
  }

  /**
   * 驱动嘴的张开程度（0..1）。语音播放时用它做口型同步。
   *
   * 模型里的参数名是 ParamMouthOpenY（嘴张开闭合）。
   * 说明：这是随音量开合，不是按音素算的精确口型——
   * 观感够用，但别当成语音识别级的同步。
   */
  function setMouth(value) {
    if (!model) return;
    const amount = Math.max(0, Math.min(1, Number(value) || 0));
    // 不同版本的 pixi-live2d-display 挂内部模型的位置不一样，都试一遍
    const core = model.internalModel && model.internalModel.coreModel;
    if (!core || typeof core.setParameterValueById !== "function") return;
    try {
      core.setParameterValueById("ParamMouthOpenY", amount);
      // 嘴形稍微跟着变一点，纯开合会显得僵硬
      core.setParameterValueById("ParamMouthForm", 0.6 * amount);
    } catch (e) {
      /* 参数不存在时忽略，不影响其它功能 */
    }
  }

  function setExpression(name) {
    if (!ready || !model || !name) return false;
    try {
      model.expression(name);
      return true;
    } catch (e) {
      console.warn("切表情失败", name, e);
      return false;
    }
  }

  function playMotion(group) {
    if (!ready || !model || !group) return false;
    try {
      model.motion(group);
      return true;
    } catch (e) {
      console.warn("播动作失败", group, e);
      return false;
    }
  }

  /** 按情绪自动切（找不到对应资源就静默退回 neutral） */
  function reactTo(emotion) {
    const entry = EMOTION_MAP[emotion];
    if (!entry) return;
    currentEmotion = emotion;
    if (!setExpression(entry.expression)) setExpression("neutral");
    playMotion(entry.motion);
  }

  /**
   * 从一段文本里粗判情绪 —— 零成本本地规则。
   *
   * 设计要点：
   *   1. **顺序即优先级**。否定/不悦类必须排在开心类前面，
   *      否则「是我算错了」里的「算错」会被开心的模式抢先命中。
   *   2. **强模式 vs 弱模式**。「太好了」「厉害」这种单独出现就足够；
   *      「不错」在「今天天气不错」里根本不是情绪表达，
   *      所以它算弱模式，必须有感叹/语气词助攻才算数。
   */
  const STRONG = [
    // 不悦要排在最前面
    [/笨蛋|烦死|吵|闭嘴|别闹|过分|无聊|讨厌|烦人|少啰嗦/, "angry"],
    // 抱歉 / 出错：这一类必须优先于「开心」，否则「算错了」会误判
    [/抱歉|对不起|遗憾|难过|可惜|失败|算错|看错|弄错|失误|…唉|唉/, "sad"],
    [/别误会|才不是|才没有|谁要|哼|脸红了|害羞|不许说|别乱说/, "shy"],
    [/真的吗|居然|竟然|没想到|吃惊|咦|怎么会/, "surprise"],
    [/太好了|太棒|厉害|漂亮|干得好|做得好|不错嘛|真行|很好/, "happy"],
    [/哈哈|有趣|好玩|笑死|开心|高兴|妙/, "joy"],
    [/不行|不太对|问题|警告|注意|小心|糟糕|麻烦/, "unhappy"],
  ];

  // 弱模式：需要感叹号/波浪号/叠字助攻，避免「今天天气不错」这类陈述被当成情绪
  const WEAK = [
    [/不错|挺好|还行|可以啊/, "happy"],
  ];

  const REINFORCE = /[！!～~]{1,}|呢[。！!]?$|啊[。！!]?$|嘛[。！!]?$/;

  function detectEmotion(text) {
    const t = String(text || "");
    if (!t.trim()) return "neutral";

    const tail = t.slice(-8);
    const reinforced = REINFORCE.test(tail);

    for (const [pattern, emotion] of STRONG) {
      if (pattern.test(t)) return emotion;
    }
    for (const [pattern, emotion] of WEAK) {
      if (pattern.test(t) && reinforced) return emotion;
    }
    return "neutral";
  }

  function isReady() { return ready; }
  function getMissing() { return missing.slice(); }

  /**
   * 调试用：把当前布局状态读出来。
   *
   * 存在的意义是**可验证性**——没有它就只能在浏览器里肉眼看，
   * 而「形象有没有跟着窗口缩放」这种问题肉眼很容易看错。
   * 自动化测试（diag_resize.py）靠它断言 scale 是否真的跟着视口变。
   */
  function debugState() {
    return {
      ready,
      scale: model ? model.scale.x : null,
      x: model ? model.x : null,
      y: model ? model.y : null,
      baseWidth,
      baseHeight,
      userScale,
      rendererW: app ? app.renderer.width : null,
      rendererH: app ? app.renderer.height : null,
    };
  }

  global.Live2DStage = {
    init, setScale, setVisible, setExpression, playMotion,
    reactTo, detectEmotion, resize: layout,
    setMouth, debugState,
    isReady, getMissing, MODEL_URL,
  };
})(window);
