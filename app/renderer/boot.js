/**
 * 开机动画
 *
 * 设计意图：
 *   * 纯 CSS 背景 + 纯 CSS 绘制的 Amadeus 标记（不用图片，
 *     一是无版权顾虑，二是任意分辨率都锐利，三是能直接改色）
 *   * 顺便遮住 Live2D 模型的加载时间——动画跑完时模型通常也好了
 *   * 任何时刻点一下或按任意键都能跳过
 *   * 尊重 prefers-reduced-motion（关了动画就直接进）
 *
 * 时长：约 4.2 秒（可被 SKIP 提前结束）
 */

(function (global) {
  "use strict";

  const TOTAL = 4200;

  const BOOT_LINES = [
    ["AMADEUS SYSTEM", "HEAD"],
    ["> initializing kernel .............. OK", ""],
    ["> mounting memory subsystem ........ OK", ""],
    ["> loading persona: MAKISE KURISU ... OK", ""],
    ["> neural link calibration .......... OK", ""],
    ["> worldline reference ......... 1.048596", ""],
    ["> establishing uplink ............. OK", ""],
  ];

  let overlay = null;
  let finished = false;
  let timers = [];
  const listeners = [];

  function later(fn, ms) {
    const id = setTimeout(fn, ms);
    timers.push(id);
    return id;
  }

  function onDone(cb) {
    if (finished) { cb(); return; }
    listeners.push(cb);
  }

  function emitDone() {
    if (finished) return;
    finished = true;
    listeners.forEach((cb) => {
      try { cb(); } catch (e) { console.warn("boot 完成回调出错", e); }
    });
  }

  /** 立刻结束动画并揭幕 */
  function finish(immediate) {
    if (finished || !overlay) return;
    timers.forEach(clearTimeout);
    timers = [];

    if (immediate) {
      overlay.remove();
      overlay = null;
      emitDone();
      return;
    }

    overlay.classList.add("boot-leaving");
    later(() => {
      if (overlay) overlay.remove();
      overlay = null;
      emitDone();
    }, 620);
  }

  function buildLines(container) {
    BOOT_LINES.forEach((entry, index) => {
      const [text, kind] = entry;
      const line = document.createElement("div");
      line.className = "boot-line" + (kind ? " boot-" + kind.toLowerCase() : "");
      line.textContent = text;
      container.appendChild(line);
      later(() => line.classList.add("show"), 420 + index * 260);
    });
  }

  function runProgress(fill, percent) {
    const started = performance.now();
    const duration = TOTAL - 1500;

    function step(now) {
      if (finished) return;
      const t = Math.min(1, (now - started) / duration);
      // 前段快、后段慢，像真的在等某个系统就绪
      const eased = 1 - Math.pow(1 - t, 2.2);
      fill.style.width = (eased * 100).toFixed(1) + "%";
      percent.textContent = String(Math.floor(eased * 100)).padStart(3, "0") + "%";
      if (t < 1) requestAnimationFrame(step);
    }
    requestAnimationFrame(step);
  }

  function boot(options) {
    const opts = options || {};
    const reduce = global.matchMedia
      && global.matchMedia("(prefers-reduced-motion: reduce)").matches;

    if (opts.disabled || reduce) {
      emitDone();
      return;
    }

    overlay = document.createElement("div");
    overlay.id = "boot";
    overlay.innerHTML = `
      <div class="boot-bg"><div class="boot-grid"></div></div>
      <div class="boot-bar boot-bar-top"></div>
      <div class="boot-bar boot-bar-bottom"></div>

      <div class="boot-stage">
        <div class="boot-terminal" id="boot-terminal"></div>

        <div class="boot-mark" id="boot-mark">
          <div class="boot-tri"></div>
          <div class="boot-word">
            <span>A</span><span>M</span><span>A</span><span>D</span><span>E</span><span>U</span><span>S</span>
          </div>
          <div class="boot-sub">SYSTEM ONLINE</div>
        </div>
      </div>

      <div class="boot-footer">
        <div class="boot-track"><div class="boot-fill" id="boot-fill"></div></div>
        <div class="boot-meta">
          <span>AMADEUS v0.1</span>
          <span id="boot-percent">000%</span>
        </div>
      </div>

      <button class="boot-skip" id="boot-skip">跳过 ›</button>
    `;
    document.body.appendChild(overlay);

    // 终端行
    buildLines(document.getElementById("boot-terminal"));

    // 进度条
    later(() => {
      runProgress(document.getElementById("boot-fill"),
                  document.getElementById("boot-percent"));
    }, 900);

    // 标记逐渐浮现（这是动画的主角）
    later(() => {
      const mark = document.getElementById("boot-mark");
      if (mark) mark.classList.add("show");
    }, 2100);

    // 收尾：进度走完 -> 标记归位 -> 揭幕
    later(() => {
      if (overlay) overlay.classList.add("boot-climax");
    }, TOTAL - 700);
    later(() => finish(false), TOTAL);

    // 交互跳过
    const skip = () => finish(false);
    overlay.addEventListener("click", skip);
    document.addEventListener("keydown", skip, { once: true });
  }

  global.Boot = { boot, finish, onDone, TOTAL };
})(window);
