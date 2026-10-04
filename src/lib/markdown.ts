// Small, safe Markdown parser. Produces a tree that views render with Svelte elements:
// never HTML strings, so model output cannot inject markup. Supports what MAD's answers use:
// headings, paragraphs, lists, code blocks, quotes, rules, tables (as rows of cells),
// emphasis, inline code, links (shown, opened only through the app) and citations [S3].

export type Inline =
  | { kind: 'text'; text: string }
  | { kind: 'code'; text: string }
  | { kind: 'strong'; children: Inline[] }
  | { kind: 'em'; children: Inline[] }
  | { kind: 'link'; text: string; href: string }
  | { kind: 'cite'; ids: string[] };

export type Block =
  | { kind: 'heading'; level: number; inline: Inline[] }
  | { kind: 'paragraph'; inline: Inline[] }
  | { kind: 'list'; ordered: boolean; items: Inline[][] }
  | { kind: 'code'; lang: string; text: string }
  | { kind: 'quote'; inline: Inline[] }
  | { kind: 'table'; header: Inline[][]; rows: Inline[][][] }
  | { kind: 'rule' };

const CITE = /^\[(S\d+(?:\s*[,;]\s*S\d+)*)\]/;
const LINK = /^\[([^\]]{1,300})\]\((https?:\/\/[^\s)]{1,2000})\)/;

export function parseInline(src: string): Inline[] {
  const out: Inline[] = [];
  let text = '';
  const flush = () => {
    if (text) out.push({ kind: 'text', text });
    text = '';
  };
  let i = 0;
  while (i < src.length) {
    const rest = src.slice(i);
    const ch = src[i];
    if (ch === '`') {
      const end = src.indexOf('`', i + 1);
      if (end > i) {
        flush();
        out.push({ kind: 'code', text: src.slice(i + 1, end) });
        i = end + 1;
        continue;
      }
    }
    if (ch === '[') {
      const cite = CITE.exec(rest);
      if (cite?.[1]) {
        flush();
        out.push({ kind: 'cite', ids: cite[1].split(/\s*[,;]\s*/) });
        i += cite[0].length;
        continue;
      }
      const link = LINK.exec(rest);
      if (link?.[1] && link[2]) {
        flush();
        out.push({ kind: 'link', text: link[1], href: link[2] });
        i += link[0].length;
        continue;
      }
    }
    if ((ch === '*' || ch === '_') && src[i + 1] === ch) {
      const marker = ch + ch;
      const end = src.indexOf(marker, i + 2);
      if (end > i + 2) {
        flush();
        out.push({ kind: 'strong', children: parseInline(src.slice(i + 2, end)) });
        i = end + 2;
        continue;
      }
    }
    if ((ch === '*' || ch === '_') && src[i + 1] !== ' ' && src[i + 1] !== undefined) {
      const end = src.indexOf(ch, i + 1);
      const prev = i === 0 ? ' ' : src[i - 1];
      // `_` inside words (snake_case) is not emphasis.
      if (end > i + 1 && (ch === '*' || /[\s(]/.test(prev ?? ' '))) {
        flush();
        out.push({ kind: 'em', children: parseInline(src.slice(i + 1, end)) });
        i = end + 1;
        continue;
      }
    }
    text += ch;
    i += 1;
  }
  flush();
  return out;
}

function cells(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map((c) => c.trim());
}

export function parseMarkdown(src: string): Block[] {
  const lines = src.replace(/\r\n/g, '\n').split('\n');
  const blocks: Block[] = [];
  let para: string[] = [];
  const flushPara = () => {
    if (para.length) blocks.push({ kind: 'paragraph', inline: parseInline(para.join(' ')) });
    para = [];
  };
  let i = 0;
  while (i < lines.length) {
    const line = lines[i] ?? '';
    const trimmed = line.trim();
    const fence = /^(```|~~~)\s*([\w+-]*)/.exec(trimmed);
    if (fence) {
      flushPara();
      const marker = fence[1] ?? '```';
      const body: string[] = [];
      i += 1;
      while (i < lines.length && !(lines[i] ?? '').trim().startsWith(marker)) {
        body.push(lines[i] ?? '');
        i += 1;
      }
      blocks.push({ kind: 'code', lang: fence[2] ?? '', text: body.join('\n') });
      i += 1;
      continue;
    }
    if (!trimmed) {
      flushPara();
      i += 1;
      continue;
    }
    const heading = /^(#{1,6})\s+(.*)$/.exec(trimmed);
    if (heading) {
      flushPara();
      blocks.push({ kind: 'heading', level: heading[1]?.length ?? 1, inline: parseInline(heading[2] ?? '') });
      i += 1;
      continue;
    }
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      flushPara();
      blocks.push({ kind: 'rule' });
      i += 1;
      continue;
    }
    if (trimmed.startsWith('|') && /^\|?\s*:?-{2,}/.test((lines[i + 1] ?? '').trim())) {
      flushPara();
      const header = cells(trimmed).map(parseInline);
      const rows: Inline[][][] = [];
      i += 2;
      while (i < lines.length && (lines[i] ?? '').trim().startsWith('|')) {
        rows.push(cells(lines[i] ?? '').map(parseInline));
        i += 1;
      }
      blocks.push({ kind: 'table', header, rows });
      continue;
    }
    if (trimmed.startsWith('>')) {
      flushPara();
      const quote: string[] = [];
      while (i < lines.length && (lines[i] ?? '').trim().startsWith('>')) {
        quote.push((lines[i] ?? '').trim().replace(/^>\s?/, ''));
        i += 1;
      }
      blocks.push({ kind: 'quote', inline: parseInline(quote.join(' ')) });
      continue;
    }
    const bullet = /^([-*+]|\d{1,3}[.)])\s+/;
    if (bullet.test(trimmed)) {
      flushPara();
      const ordered = /^\d/.test(trimmed);
      const items: Inline[][] = [];
      let current: string[] = [];
      while (i < lines.length) {
        const l = lines[i] ?? '';
        const t = l.trim();
        if (bullet.test(t) && /^\d/.test(t) === ordered) {
          if (current.length) items.push(parseInline(current.join(' ')));
          current = [t.replace(bullet, '')];
        } else if (t && /^\s{2,}/.test(l) && current.length) {
          current.push(t.replace(bullet, ''));
        } else {
          break;
        }
        i += 1;
      }
      if (current.length) items.push(parseInline(current.join(' ')));
      blocks.push({ kind: 'list', ordered, items });
      continue;
    }
    para.push(trimmed);
    i += 1;
  }
  flushPara();
  return blocks;
}

/** Plain text of inline nodes (for titles, tooltips, tests). */
export function inlineText(nodes: Inline[]): string {
  return nodes
    .map((n) => {
      switch (n.kind) {
        case 'text':
        case 'code':
          return n.text;
        case 'link':
          return n.text;
        case 'cite':
          return `[${n.ids.join(', ')}]`;
        default:
          return inlineText(n.children);
      }
    })
    .join('');
}
