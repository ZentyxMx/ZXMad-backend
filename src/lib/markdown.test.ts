import { describe, expect, it } from 'vitest';
import { inlineText, parseInline, parseMarkdown } from './markdown';

describe('parseInline', () => {
  it('parses citations, code, emphasis and links', () => {
    const nodes = parseInline('Usa **Permitir** o `deny` [S1, S3] y ver [docs](https://x.dev/a).');
    expect(nodes.map((n) => n.kind)).toEqual(['text', 'strong', 'text', 'code', 'text', 'cite', 'text', 'link', 'text']);
    expect(nodes[5]).toEqual({ kind: 'cite', ids: ['S1', 'S3'] });
    expect(nodes[7]).toEqual({ kind: 'link', text: 'docs', href: 'https://x.dev/a' });
  });

  it('keeps snake_case and unsafe links as text', () => {
    expect(inlineText(parseInline('parse_hook_event'))).toBe('parse_hook_event');
    const js = parseInline('[x](javascript:alert(1))');
    expect(js.every((n) => n.kind === 'text')).toBe(true);
    expect(parseInline('<img src=x onerror=alert(1)>')).toEqual([{ kind: 'text', text: '<img src=x onerror=alert(1)>' }]);
  });
});

describe('parseMarkdown', () => {
  it('parses blocks', () => {
    const md = [
      '# Título',
      '',
      'Párrafo uno',
      'continúa.',
      '',
      '- a',
      '- b [S2]',
      '',
      '1. uno',
      '2. dos',
      '',
      '```ts',
      'const x = 1;',
      '```',
      '',
      '> cita',
      '',
      '| A | B |',
      '|---|---|',
      '| 1 | 2 |',
      '',
      '---',
    ].join('\n');
    const blocks = parseMarkdown(md);
    expect(blocks.map((b) => b.kind)).toEqual(['heading', 'paragraph', 'list', 'list', 'code', 'quote', 'table', 'rule']);
    const para = blocks[1];
    expect(para?.kind === 'paragraph' && inlineText(para.inline)).toBe('Párrafo uno continúa.');
    const list = blocks[2];
    expect(list?.kind === 'list' && list.items.length).toBe(2);
    const ordered = blocks[3];
    expect(ordered?.kind === 'list' && ordered.ordered).toBe(true);
    const code = blocks[4];
    expect(code?.kind === 'code' && code.lang).toBe('ts');
    const table = blocks[6];
    expect(table?.kind === 'table' && table.rows.length).toBe(1);
  });

  it('does not treat hashes inside code as headings', () => {
    const blocks = parseMarkdown('```\n# no\n```');
    expect(blocks).toEqual([{ kind: 'code', lang: '', text: '# no' }]);
  });
});
