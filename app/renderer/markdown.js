/**
 * 轻量 Markdown + KaTeX 渲染（小黑板用）
 *
 * 为什么自己写而不是引 marked：
 *   需求很窄（标题、列表、粗体、代码、公式），自己写几十行就够，
 *   少一个依赖，也少一个需要本地化的库。
 *
 * 安全：**所有文本先转义**，再套用我们生成的标签。
 * 绝不把模型输出直接当 HTML 插进去——
 * 那段文本可能来自屏幕观测或网页，属于不可信内容。
 */

(function (global) {
  "use strict";

  function escapeHtml(text) {
    return String(text == null ? "" : text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  /**
   * 模型经常直接吐 HTML 换行/强调（尤其数学推导里一串 `<br>`）。
   * 这些内容必须先转成 Markdown 的换行/强调，否则会被 escapeHtml
   * 变成字面 `&lt;br&gt;` 显示出来（用户看到的满屏 `<br>` 就是这个）。
   *
   * 只转换这几种无属性标签，其它 HTML 仍然按纯文本转义，不引入注入风险。
   */
  function normalizeHtmlMarkup(text) {
    return String(text == null ? "" : text)
      .replace(/<\s*br\s*\/?\s*>/gi, "\n")
      .replace(/<\s*\/?\s*p\s*>/gi, "\n\n")
      .replace(/<\s*(?:b|strong)\s*>/gi, "**")
      .replace(/<\s*\/\s*(?:b|strong)\s*>/gi, "**")
      .replace(/<\s*(?:i|em)\s*>/gi, "*")
      .replace(/<\s*\/\s*(?:i|em)\s*>/gi, "*");
  }

  function hasKatex() {
    return typeof global.katex !== "undefined" && global.katex && global.katex.renderToString;
  }

  function renderMath(tex, displayMode) {
    if (!hasKatex()) {
      // 没装 KaTeX 就退化成等宽文本，至少可读、不丢公式
      return '<code class="math-raw">' + escapeHtml(tex) + "</code>";
    }
    try {
      return global.katex.renderToString(tex, {
        displayMode: !!displayMode,
        throwOnError: false,
        strict: false,
        trust: false,
        macros: { "\\R": "\\mathbb{R}", "\\N": "\\mathbb{N}", "\\Z": "\\mathbb{Z}" },
      });
    } catch (e) {
      return '<code class="math-raw">' + escapeHtml(tex) + "</code>";
    }
  }

  /**
   * 把文本切成 [普通段, 公式段, ...]，避免公式里的 < > & 被转义、
   * 也避免普通文本里的 HTML 被当成标记。
   */
  function splitMath(text) {
    const parts = [];
    let i = 0;
    const src = String(text || "");

    while (i < src.length) {
      // $$...$$ 独立公式
      if (src.startsWith("$$", i)) {
        const end = src.indexOf("$$", i + 2);
        if (end !== -1) {
          parts.push({ math: true, display: true, text: src.slice(i + 2, end) });
          i = end + 2;
          continue;
        }
      }
      // \[...\] 独立公式
      if (src.startsWith("\\[", i)) {
        const end = src.indexOf("\\]", i + 2);
        if (end !== -1) {
          parts.push({ math: true, display: true, text: src.slice(i + 2, end) });
          i = end + 2;
          continue;
        }
      }
      // $...$ 行内公式（要求 $ 后面不是空格，避免误判货币）
      if (src[i] === "$" && src[i + 1] !== "$" && src[i + 1] !== " " && src[i + 1] !== "\n") {
        const end = src.indexOf("$", i + 1);
        if (end !== -1 && src[end - 1] !== "\\" && end - i < 800) {
          parts.push({ math: true, display: false, text: src.slice(i + 1, end) });
          i = end + 1;
          continue;
        }
      }
      // \(...\) 行内公式
      if (src.startsWith("\\(", i)) {
        const end = src.indexOf("\\)", i + 2);
        if (end !== -1) {
          parts.push({ math: true, display: false, text: src.slice(i + 2, end) });
          i = end + 2;
          continue;
        }
      }

      // 普通文本：吃到下一个公式起始符
      let next = src.length;
      for (const marker of ["$$", "\\[", "$", "\\("]) {
        const at = src.indexOf(marker, i + (marker === "$" ? 1 : 0));
        if (at !== -1 && at < next) next = at;
      }
      if (next <= i) next = i + 1;
      parts.push({ math: false, text: src.slice(i, next) });
      i = next;
    }
    return parts;
  }

  /** 行内规则：先转义，再套标签（换行最后统一转 <br>） */
  function inline(text) {
    let out = escapeHtml(text);
    out = out.replace(/`([^`\n]+)`/g, "<code>$1</code>");
    // 允许强调跨行：段落内已经按行合并，所以 [^*] 不会吞到下一段
    out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    out = out.replace(/(^|[^*])\*([^*]+)\*/g, "$1<em>$2</em>");
    out = out.replace(/~~([^~]+)~~/g, "<del>$1</del>");
    // 链接：只允许 http(s)，用 target=_blank
    out = out.replace(
      /\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g,
      '<a href="$2" target="_blank" rel="noreferrer noopener">$1</a>'
    );
    // 真正的换行放在最后转，避免被上面几步当成普通字符
    out = out.replace(/\n/g, "<br>");
    return out;
  }

  /** 把一段文本渲染成 HTML（含公式） */
  function renderInlineWithMath(text) {
    return splitMath(text)
      .map((part) => (part.math ? renderMath(part.text, part.display) : inline(part.text)))
      .join("");
  }

  function renderMarkdown(src) {
    // 先归一化模型爱用的 HTML 换行/强调标签，再按行做 Markdown 解析
    const lines = normalizeHtmlMarkup(src).replace(/\r\n/g, "\n").split("\n");
    const html = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      // 代码块
      const fence = line.match(/^```(\w*)\s*$/);
      if (fence) {
        const body = [];
        i++;
        while (i < lines.length && !/^```\s*$/.test(lines[i])) {
          body.push(lines[i]);
          i++;
        }
        i++; // 跳过结束围栏
        html.push("<pre><code>" + escapeHtml(body.join("\n")) + "</code></pre>");
        continue;
      }

      // 独立公式块（整行 $$...$$）
      if (/^\s*\$\$/.test(line) && /\$\$\s*$/.test(line) && line.trim().length > 4) {
        const tex = line.trim().replace(/^\$\$/, "").replace(/\$\$$/, "");
        html.push(renderMath(tex, true));
        i++;
        continue;
      }

      // 标题
      const heading = line.match(/^(#{1,6})\s+(.*)$/);
      if (heading) {
        const level = Math.min(heading[1].length + 1, 6);
        html.push(`<h${level}>${renderInlineWithMath(heading[2])}</h${level}>`);
        i++;
        continue;
      }

      // 分隔线
      if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
        html.push("<hr>");
        i++;
        continue;
      }

      // 引用
      if (/^\s*>\s?/.test(line)) {
        const body = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          body.push(lines[i].replace(/^\s*>\s?/, ""));
          i++;
        }
        html.push("<blockquote>" + renderInlineWithMath(body.join(" ")) + "</blockquote>");
        continue;
      }

      // 列表
      const bullet = line.match(/^\s*[-*+]\s+(.*)$/);
      const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
      if (bullet || numbered) {
        const ordered = !!numbered;
        const items = [];
        while (i < lines.length) {
          const m = lines[i].match(ordered ? /^\s*\d+[.)]\s+(.*)$/ : /^\s*[-*+]\s+(.*)$/);
          if (!m) break;
          items.push("<li>" + renderInlineWithMath(m[1]) + "</li>");
          i++;
        }
        html.push(`<${ordered ? "ol" : "ul"}>${items.join("")}</${ordered ? "ol" : "ul"}>`);
        continue;
      }

      // 空行
      if (!line.trim()) {
        i++;
        continue;
      }

      // 普通段落：合并连续行
      const para = [line];
      i++;
      while (
        i < lines.length &&
        lines[i].trim() &&
        !/^(#{1,6}\s|```|\s*[-*+]\s|\s*\d+[.)]\s|\s*>|\s*\$\$)/.test(lines[i])
      ) {
        para.push(lines[i]);
        i++;
      }
      html.push("<p>" + renderInlineWithMath(para.join("\n")) + "</p>");
    }

    return html.join("\n");
  }

  /** 纯文本摘要（形象嘴边用，不渲染 Markdown） */
  function plain(src, limit) {
    let text = String(src || "")
      .replace(/```[\s\S]*?```/g, " ")
      .replace(/\$\$[\s\S]*?\$\$/g, " ")
      .replace(/\$[^$\n]*\$/g, " ")
      .replace(/[#*_>`~\[\]()]/g, "")
      .replace(/\s+/g, " ")
      .trim();
    if (limit && text.length > limit) text = text.slice(0, limit - 1).trim() + "…";
    return text;
  }

  global.MD = { render: renderMarkdown, escapeHtml, plain, hasKatex };
})(window);
