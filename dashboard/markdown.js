// Small, safe Markdown renderer. It never parses HTML: every piece of source text
// reaches the page through text nodes (Node.append / textContent), so markup in
// event summaries or chat replies shows up as literal characters.
// Supports headings, paragraphs, bold, italic, strikethrough, inline code, fenced
// code blocks, tables, ordered and unordered lists (one nesting level), quotes,
// horizontal rules and links (http, https, mailto, same-site paths only).

const SAFE_URL = /^(https?:\/\/|mailto:|\/(?!\/)|#)/i;

export function safeUrl(raw) {
  // Strip whitespace and control characters that browsers ignore inside schemes.
  const url = String(raw || '').replace(/[\u0000- \u007f-\u009f]/g, '');
  return SAFE_URL.test(url) ? url : null;
}

function el(tag, cls) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  return node;
}

// Inline tokens, earliest match wins.
const INLINE = new RegExp([
  '(`+)([^`]|[^`][\\s\\S]*?[^`])\\1(?!`)', // 1,2 code
  '\\*\\*(?=\\S)([\\s\\S]*?\\S)\\*\\*', // 3 strong
  '__(?=\\S)([\\s\\S]*?\\S)__', // 4 strong
  '~~(?=\\S)([\\s\\S]*?\\S)~~', // 5 strike
  '\\*(?=[^\\s*])([\\s\\S]*?[^\\s*])\\*', // 6 em
  '(?<![\\w])_(?=[^\\s_])([\\s\\S]*?[^\\s_])_(?![\\w])', // 7 em
  '\\[([^\\]\\n]+)\\]\\(([^)\\s]+)(?:\\s+"[^"\\n]*")?\\)', // 8,9 link
  '(https?:\\/\\/[^\\s<>()]+[^\\s<>().,;:!?\'"])', // 10 bare url
].join('|'), 'g');

export function renderInline(text, parent, depth = 0) {
  if (depth > 6) { parent.append(text); return; }
  const re = new RegExp(INLINE.source, 'g');
  let last = 0;
  let m;
  while ((m = re.exec(text))) {
    if (m.index > last) parent.append(text.slice(last, m.index));
    if (m[1]) {
      const code = el('code');
      code.textContent = m[2].replace(/^ (.*) $/, '$1');
      parent.append(code);
    } else if (m[3] != null || m[4] != null) {
      const s = el('strong');
      renderInline(m[3] ?? m[4], s, depth + 1);
      parent.append(s);
    } else if (m[5] != null) {
      const s = el('del');
      renderInline(m[5], s, depth + 1);
      parent.append(s);
    } else if (m[6] != null || m[7] != null) {
      const e = el('em');
      renderInline(m[6] ?? m[7], e, depth + 1);
      parent.append(e);
    } else if (m[8] != null) {
      const href = safeUrl(m[9]);
      if (href) {
        const a = el('a');
        a.href = href;
        if (!href.startsWith('#') && !href.startsWith('/')) {
          a.target = '_blank';
          a.rel = 'noopener noreferrer nofollow';
        }
        renderInline(m[8], a, depth + 1);
        parent.append(a);
      } else {
        // Unsafe scheme: keep the original text visible and inert.
        parent.append(m[0]);
      }
    } else if (m[10] != null) {
      const a = el('a');
      a.href = m[10];
      a.target = '_blank';
      a.rel = 'noopener noreferrer nofollow';
      a.textContent = m[10];
      parent.append(a);
    }
    last = re.lastIndex;
  }
  if (last < text.length) parent.append(text.slice(last));
}

const RE_FENCE = /^\s{0,3}(`{3,}|~{3,})\s*([\w+-]*)\s*$/;
const RE_HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const RE_HR = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
const RE_LIST = /^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$/;
const RE_QUOTE = /^\s{0,3}>\s?(.*)$/;
const RE_TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

function splitRow(line) {
  let s = line.trim();
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|') && !s.endsWith('\\|')) s = s.slice(0, -1);
  const cells = [];
  let cur = '';
  let inCode = false;
  for (let i = 0; i < s.length; i += 1) {
    const c = s[i];
    if (c === '\\' && s[i + 1] === '|') { cur += '|'; i += 1; continue; }
    if (c === '`') inCode = !inCode;
    if (c === '|' && !inCode) { cells.push(cur.trim()); cur = ''; continue; }
    cur += c;
  }
  cells.push(cur.trim());
  return cells;
}

function isBlockStart(line, next) {
  return RE_FENCE.test(line) || RE_HEADING.test(line) || RE_HR.test(line)
    || RE_LIST.test(line) || RE_QUOTE.test(line)
    || (line.includes('|') && next !== undefined && RE_TABLE_SEP.test(next) && next.includes('-'));
}

export function renderMarkdown(src, { headingBase = 3 } = {}) {
  const root = el('div', 'md');
  const lines = String(src ?? '').replace(/\r\n?/g, '\n').split('\n');
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    if (!line.trim()) { i += 1; continue; }

    // Fenced code
    const fence = line.match(RE_FENCE);
    if (fence) {
      const marker = fence[1];
      const buf = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith(marker)) { buf.push(lines[i]); i += 1; }
      i += 1;
      const pre = el('pre');
      const code = el('code');
      if (fence[2]) code.dataset.lang = fence[2];
      code.textContent = buf.join('\n');
      pre.append(code);
      root.append(pre);
      continue;
    }

    // Heading
    const h = line.match(RE_HEADING);
    if (h) {
      const level = Math.min(6, headingBase + h[1].length - 1);
      const node = el(`h${level}`, `md-h md-h${h[1].length}`);
      renderInline(h[2], node);
      root.append(node);
      i += 1;
      continue;
    }

    // Rule
    if (RE_HR.test(line)) { root.append(el('hr')); i += 1; continue; }

    // Table
    if (line.includes('|') && i + 1 < lines.length && RE_TABLE_SEP.test(lines[i + 1]) && lines[i + 1].includes('-')) {
      const head = splitRow(line);
      const aligns = splitRow(lines[i + 1]).map((c) => (c.startsWith(':') && c.endsWith(':') ? 'center' : c.endsWith(':') ? 'right' : ''));
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) { rows.push(splitRow(lines[i])); i += 1; }
      const wrap = el('div', 'md-table');
      const table = el('table');
      const thead = el('thead');
      const tr = el('tr');
      head.forEach((cell, c) => {
        const th = el('th');
        th.scope = 'col';
        if (aligns[c]) th.dataset.align = aligns[c];
        renderInline(cell, th);
        tr.append(th);
      });
      thead.append(tr);
      const tbody = el('tbody');
      rows.forEach((r) => {
        const row = el('tr');
        head.forEach((_, c) => {
          const td = el('td');
          if (aligns[c]) td.dataset.align = aligns[c];
          renderInline(r[c] ?? '', td);
          const sev = (r[c] || '').trim().toLowerCase();
          if (['critical', 'high', 'medium', 'low', 'info'].includes(sev)) td.dataset.sev = sev;
          row.append(td);
        });
        tbody.append(row);
      });
      table.append(thead, tbody);
      wrap.append(table);
      root.append(wrap);
      continue;
    }

    // Quote
    if (RE_QUOTE.test(line)) {
      const buf = [];
      while (i < lines.length && RE_QUOTE.test(lines[i])) { buf.push(lines[i].match(RE_QUOTE)[1]); i += 1; }
      const q = el('blockquote');
      q.append(...renderMarkdown(buf.join('\n'), { headingBase }).childNodes);
      root.append(q);
      continue;
    }

    // List (one nesting level)
    const lm = line.match(RE_LIST);
    if (lm) {
      const ordered = /\d/.test(lm[2]);
      const list = el(ordered ? 'ol' : 'ul');
      if (ordered) {
        const start = parseInt(lm[2], 10);
        if (start > 1) list.start = start;
      }
      const baseIndent = lm[1].length;
      let li = null;
      let sub = null;
      while (i < lines.length) {
        const cur = lines[i];
        const m = cur.match(RE_LIST);
        if (m && m[1].length <= baseIndent + 1) {
          li = el('li');
          sub = null;
          const task = m[3].match(/^\[([ xX])\]\s+(.*)$/);
          if (task) {
            li.className = 'task';
            li.dataset.done = task[1] !== ' ' ? 'yes' : 'no';
            renderInline(task[2], li);
          } else {
            renderInline(m[3], li);
          }
          list.append(li);
          i += 1;
        } else if (m && li) {
          if (!sub) { sub = el(/\d/.test(m[2]) ? 'ol' : 'ul'); li.append(sub); }
          const sli = el('li');
          renderInline(m[3], sli);
          sub.append(sli);
          i += 1;
        } else if (cur.trim() && /^\s{2,}\S/.test(cur) && li) {
          li.append(' ');
          renderInline(cur.trim(), li);
          i += 1;
        } else {
          break;
        }
      }
      root.append(list);
      continue;
    }

    // Paragraph
    const buf = [line.trim()];
    i += 1;
    while (i < lines.length && lines[i].trim() && !isBlockStart(lines[i], lines[i + 1])) {
      buf.push(lines[i].trim());
      i += 1;
    }
    const p = el('p');
    buf.forEach((part, idx) => {
      if (idx > 0) p.append(el('br'));
      renderInline(part, p);
    });
    root.append(p);
  }
  return root;
}
