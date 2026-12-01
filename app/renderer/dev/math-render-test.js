/**
 * 对话内公式渲染测试（Node 运行，不依赖浏览器）
 *
 * 为什么用 Node 而不是 headless Chrome：
 *   markdown.js 依赖的浏览器 API 很少（window、document.createElement 拿属性、
 *   katex.renderToString），在 Node 里造个最小桩就能真跑。
 *   实测 headless Chrome 的 --dump-dom 在渲染大量 KaTeX 节点时会挂住，
 *   用 Node 反而更稳、更快、可 CI。
 *
 * 运行：node math-render-test.js
 */

const fs = require("fs");
const path = require("path");
const vm = require("vm");

// dev/ 在 renderer 下一层，所以要往上走一级
const DEV_DIR = __dirname;
const RENDERER = path.resolve(__dirname, "..");
const VENDOR = path.join(RENDERER, "vendor");

// ---------- 最小浏览器桩 ----------
const sandbox = { console, Math, JSON, Date, RegExp, String, Number, Array, Object };
sandbox.window = sandbox;
sandbox.document = {
  createElement() {
    return {
      textContent: "",
      innerHTML: "",
      style: {},
      appendChild() {},
      classList: { add() {}, remove() {} },
    };
  },
};
sandbox.performance = { now: () => 0 };

const context = vm.createContext(sandbox);

// ---------- 加载真实依赖 ----------
function load(file) {
  const code = fs.readFileSync(file, "utf8");
  vm.runInContext(code, context, { filename: file });
}

load(path.join(VENDOR, "katex.min.js"));
load(path.join(RENDERER, "markdown.js"));

const MD = sandbox.MD;
const katex = sandbox.katex;

// ---------- 断言 ----------
let PASS = 0;
const FAIL = [];
function check(name, cond, detail) {
  if (cond) {
    PASS++;
    console.log(`  PASS  ${name}`);
  } else {
    FAIL.push(name);
    console.log(`  FAIL  ${name}${detail ? "  -> " + detail : ""}`);
  }
}

function strip(html) {
  return html.replace(/<[^>]+>/g, "");
}

console.log("\n=== 1) 依赖可用性 ===");
check("katex 已加载", typeof katex !== "undefined" && !!katex.renderToString);
check("MD.render 存在", MD && typeof MD.render === "function");
check("MD.plain 存在", MD && typeof MD.plain === "function");

// 用户截图里的原话
const ASIDE = "先拿 $f^k$ 开刀，再把它拉回 $f$ 身上。";

console.log("\n=== 2) 短评里的行内公式（用户实际遇到的那句）===");
const html = MD.render(ASIDE);
check("不再残留裸 $ 符号", html.indexOf("$f^k$") < 0 && html.indexOf("$f$") < 0,
      "仍含原始 LaTeX");
check("生成了 katex 节点", html.indexOf('class="katex"') >= 0);
const katexCount = (html.match(/class="katex"/g) || []).length;
check("行内公式数量正确（2 个）", katexCount === 2, "找到 " + katexCount + " 个");
check("原文汉字保留", html.indexOf("开刀") >= 0);
check("上标 k 被渲染（katex 内部结构）",
      html.indexOf("vlist") >= 0 || html.indexOf("msupsub") >= 0,
      "没看到上标结构");

console.log("\n=== 3) 各种数学写法 ===");
const cases = [
  ["行内 $x^2$", "$x^2$", "katex"],
  ["独立公式 $$...$$", "$$\\int_0^1 x\\,dx = \\frac{1}{2}$$", "katex-display"],
  ["分数 $\\frac{1}{3}$", "$\\frac{1}{3}$", "katex"],
  ["根号 $\\sqrt{2}$", "$\\sqrt{2}$", "katex"],
  ["求和 $\\sum_{i=1}^{n} i$", "$\\sum_{i=1}^{n} i$", "katex"],
  ["括号 \\(a+b\\)", "结果是 \\(a+b\\)", "katex"],
  ["希腊字母 $\\Delta$", "$\\Delta = b^2 - 4ac$", "katex"],
  ["下标 $x_1, x_2$", "$x_1 = 2,\\; x_2 = 3$", "katex"],
  ["矩阵/多行公式", "$$BC^2 = AB^2 + AC^2 = 3^2+4^2 = 25$$", "katex-display"],
];
cases.forEach(([label, src, marker]) => {
  const out = MD.render(src);
  check(label, out.indexOf(marker) >= 0 && out.indexOf("$") < 0, out.slice(0, 90));
});

console.log("\n=== 4) 不该被当成公式的内容 ===");
const money = MD.render("这个要 100$ 到 200$ 之间");
check("价格里的 $ 不被误判", money.indexOf("katex") < 0, money.slice(0, 80));
const plain = MD.render("普通的一句话，没有公式。");
check("纯文本不含 katex", plain.indexOf("katex") < 0);
check("纯文本保留内容", plain.indexOf("普通的一句话") >= 0);
check("行内 $ 后紧跟空格不当公式", MD.render("花了我 $ 100").indexOf("katex") < 0);

console.log("\n=== 5) 安全性：模型输出可能含 HTML ===");
const evil = MD.render("<script>alert(1)</script> 和 <img src=x onerror=alert(1)>");
check("script 标签被转义", evil.indexOf("<script>") < 0, evil.slice(0, 100));
check("img 标签被转义", evil.indexOf("<img") < 0, evil.slice(0, 100));
check("确实转义成了实体", evil.indexOf("&lt;") >= 0);
const evilMath = MD.render("$<img src=x onerror=alert(1)>$");
check("公式里的 HTML 也安全", evilMath.indexOf("<img") < 0, evilMath.slice(0, 100));
const evilLink = MD.render("[点我](javascript:alert(1))");
check("javascript: 链接不生成 <a>",
      !(evilLink.indexOf("<a ") >= 0 && evilLink.indexOf("javascript:") >= 0),
      evilLink.slice(0, 120));
const okLink = MD.render("[文档](https://docs.python.org)");
check("正常 https 链接可用", okLink.indexOf("<a ") >= 0);
check("外链带 rel=noopener", okLink.indexOf("noopener") >= 0);

console.log("\n=== 6) 其它 Markdown ===");
check("加粗", MD.render("**重点**").indexOf("<strong>") >= 0);
check("行内代码", MD.render("用 `code` 这样").indexOf("<code>") >= 0);
check("无序列表", MD.render("- 一\n- 二").indexOf("<li>") >= 0);
check("有序列表", MD.render("1. 一\n2. 二").indexOf("<ol>") >= 0);
check("标题", MD.render("## 标题").indexOf("<h3>") >= 0);
check("引用", MD.render("> 引用").indexOf("<blockquote>") >= 0);
check("分隔线", MD.render("---").indexOf("<hr>") >= 0);
check("代码块", MD.render("```\ncode\n```").indexOf("<pre>") >= 0);
const codeBlock = MD.render("```\n<script>x</script>\n```");
check("代码块里的 HTML 也转义", codeBlock.indexOf("<script>") < 0);

console.log("\n=== 6.5) 模型爱用的 HTML 换行/强调（<br> / <b> / <i>）===");
const htmlBreak = MD.render("取正交余标架<br>\n\n<br>则<br>\n\n**结论**：*斜体*");
check("不再出现字面 &lt;br&gt;", htmlBreak.indexOf("&lt;br") < 0,
      htmlBreak.slice(0, 120));
check("模型 <br> 被当成换行",
      MD.render("甲<br>乙").indexOf("甲<br>乙") >= 0,
      MD.render("甲<br>乙"));
check("段落文字没被吞掉", htmlBreak.indexOf("取正交余标架") >= 0);
check("模型 <b> 变成粗体",
      MD.render("<b>重点</b>").indexOf("<strong>重点</strong>") >= 0);
check("模型 <i> 变成斜体",
      MD.render("<i>强调</i>").indexOf("<em>强调</em>") >= 0);
check("纯换行也渲染成 <br>",
      MD.render("第一行\n第二行").indexOf("第一行<br>第二行") >= 0);
check("跨行加粗仍然生效",
      MD.render("**跨行\n加粗**").indexOf("<strong>跨行<br>加粗</strong>") >= 0);

console.log("\n=== 7) plain() 摘要（嘴边的话用，不该带 LaTeX）===");
const p = MD.plain(ASIDE, 46);
check("摘要去掉了 $ 符号", p.indexOf("$") < 0, p);
check("摘要保留汉字", p.indexOf("开刀") >= 0, p);
check("摘要长度受限", p.length <= 46, String(p.length));
check("摘要去掉独立公式",
      MD.plain("$$x^2=4$$\n答案是 2").indexOf("x^2") < 0,
      MD.plain("$$x^2=4$$\n答案是 2"));

console.log("\n=== 8) 边界情况不崩 ===");
["", "$", "$$", "$$未闭合", "$未闭合", "\\(", "\\[\\]", "$\\frac{$", "$$$"]
  .forEach((src, i) => {
    let ok = true, err = "";
    try { MD.render(src); } catch (e) { ok = false; err = e.message; }
    check(`边界输入 #${i + 1} ${JSON.stringify(src).slice(0, 20)} 不抛异常`, ok, err);
  });
check("空输入不报错", (() => {
  try { MD.render(""); return true; } catch (e) { return false; }
})());

console.log("\n" + "=".repeat(52));
console.log(`通过 ${PASS} 项，失败 ${FAIL.length} 项`);
if (FAIL.length) {
  FAIL.forEach((n) => console.log("  - " + n));
  process.exit(1);
}
console.log("对话内公式渲染正常。");
