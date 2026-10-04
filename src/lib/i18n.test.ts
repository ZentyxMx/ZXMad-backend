import { describe, expect, it } from 'vitest';
import { DICTIONARIES, format, keysOf, translate } from './i18n.svelte';

describe('i18n', () => {
  it('es and en have the same keys', () => {
    const es = keysOf(DICTIONARIES.es).sort();
    const en = keysOf(DICTIONARIES.en).sort();
    expect(en).toEqual(es);
  });

  it('formats params and falls back to the key', () => {
    expect(format('Hola {name}', { name: 'MAD' })).toBe('Hola MAD');
    expect(format('{a} {b}', { a: 1 })).toBe('1 {b}');
    expect(translate('es', 'no.such.key')).toBe('no.such.key');
    expect(translate('en', 'tabs.chat')).toBe('Chat');
  });
});
