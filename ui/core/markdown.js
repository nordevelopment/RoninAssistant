export function escapeHtml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function sanitizeUrl(url) {
  const trimmed = String(url || "").trim();
  if (/^https?:\/\//i.test(trimmed) || trimmed.startsWith("/")) {
    return escapeHtml(trimmed);
  }
  return "#";
}

function renderInlineMarkdown(escapedText) {
  const codeSpans = [];
  let processed = escapedText.replace(/`([^`\n]+)`/g, (_match, code) => {
    const idx = codeSpans.length;
    codeSpans.push(`<code>${code}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });

  processed = processed.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_m, label, href) => {
    const safeHref = sanitizeUrl(href.replace(/&amp;/g, "&"));
    return `<a href="${safeHref}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });

  processed = processed
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/__([^_\n]+)__/g, "<strong>$1</strong>")
    .replace(/~~([^~\n]+)~~/g, "<del>$1</del>")
    .replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");

  return processed.replace(/\u0000CODE(\d+)\u0000/g, (_m, idx) => codeSpans[Number(idx)] || "");
}

function renderMarkdownBlocks(text) {
  const lines = escapeHtml(text).split(/\r?\n/);
  const html = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i += 1;
      continue;
    }

    const heading = line.match(/^(#{1,4})\s+(.+)$/);
    if (heading) {
      const level = heading[1].length;
      html.push(`<h${level}>${renderInlineMarkdown(heading[2])}</h${level}>`);
      i += 1;
      continue;
    }

    if (/^([-*_])\1{2,}$/.test(line.trim())) {
      html.push("<hr />");
      i += 1;
      continue;
    }

    if (line.startsWith("&gt;")) {
      const quoteLines = [];
      while (i < lines.length && lines[i].startsWith("&gt;")) {
        quoteLines.push(renderInlineMarkdown(lines[i].replace(/^&gt;\s?/, "")));
        i += 1;
      }
      html.push(`<blockquote>${quoteLines.join("<br />")}</blockquote>`);
      continue;
    }

    if (/^\s*[-*]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(`<li>${renderInlineMarkdown(lines[i].replace(/^\s*[-*]\s+/, ""))}</li>`);
        i += 1;
      }
      html.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    if (/^\s*\d+\.\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(`<li>${renderInlineMarkdown(lines[i].replace(/^\s*\d+\.\s+/, ""))}</li>`);
        i += 1;
      }
      html.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    const paragraph = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^(#{1,4})\s+/.test(lines[i]) &&
      !/^([-*_])\1{2,}$/.test(lines[i].trim()) &&
      !lines[i].startsWith("&gt;") &&
      !/^\s*[-*]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i])
    ) {
      paragraph.push(renderInlineMarkdown(lines[i]));
      i += 1;
    }
    html.push(`<p>${paragraph.join("<br />")}</p>`);
  }

  return html.join("");
}

export function renderMarkdown(rawText) {
  if (!rawText) {
    return "";
  }
  const fenceRegex = /```([a-zA-Z0-9_+-]*)\r?\n([\s\S]*?)```/g;
  const parts = [];
  let lastIndex = 0;
  let match;

  while ((match = fenceRegex.exec(rawText)) !== null) {
    if (match.index > lastIndex) {
      parts.push(renderMarkdownBlocks(rawText.slice(lastIndex, match.index)));
    }
    const lang = escapeHtml(match[1] || "code");
    const code = escapeHtml(match[2].replace(/\r?\n$/, ""));
    parts.push(
      `<div class="code-block">` +
        `<div class="code-header"><span>${lang}</span>` +
        `<button class="copy-code-btn" type="button">Copy</button></div>` +
        `<pre><code>${code}</code></pre>` +
      `</div>`
    );
    lastIndex = fenceRegex.lastIndex;
  }

  if (lastIndex < rawText.length) {
    const tail = rawText.slice(lastIndex);
    const openFence = tail.match(/^([\s\S]*?)```([a-zA-Z0-9_+-]*)\r?\n([\s\S]*)$/);
    if (openFence) {
      if (openFence[1]) {
        parts.push(renderMarkdownBlocks(openFence[1]));
      }
      const lang = escapeHtml(openFence[2] || "code");
      const code = escapeHtml(openFence[3]);
      parts.push(
        `<div class="code-block">` +
          `<div class="code-header"><span>${lang}</span></div>` +
          `<pre><code>${code}</code></pre>` +
        `</div>`
      );
    } else {
      parts.push(renderMarkdownBlocks(tail));
    }
  }

  return parts.join("");
}

