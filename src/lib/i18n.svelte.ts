// Minimal i18n with a reactive locale. Keys are dotted paths into the JSON dictionaries;
// `{name}` placeholders are replaced from `params`. Missing keys render as the key itself.

import es from '../i18n/es.json';
import en from '../i18n/en.json';
import type { Locale } from '../services/types';

type Dict = { [key: string]: string | Dict };
const DICTS: Record<Locale, Dict> = { es: es as Dict, en: en as Dict };

export type Params = Record<string, string | number>;
export type Translate = (key: string, params?: Params) => string;

function lookup(dict: Dict, key: string): string | null {
  let node: string | Dict | undefined = dict;
  for (const part of key.split('.')) {
    if (typeof node !== 'object' || node === null) return null;
    node = node[part];
  }
  return typeof node === 'string' ? node : null;
}

export function format(template: string, params?: Params): string {
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (whole, name: string) =>
    name in params ? String(params[name]) : whole,
  );
}

export function translate(locale: Locale, key: string, params?: Params): string {
  const text = lookup(DICTS[locale], key) ?? lookup(DICTS.es, key) ?? key;
  return format(text, params);
}

class I18n {
  locale = $state<Locale>('es');
  t: Translate = (key, params) => translate(this.locale, key, params);
}

export const i18n = new I18n();
export const t: Translate = (key, params) => i18n.t(key, params);

/** All leaf keys of a dictionary, for the consistency test. */
export function keysOf(dict: Dict, prefix = ''): string[] {
  return Object.entries(dict).flatMap(([k, v]) =>
    typeof v === 'string' ? [prefix + k] : keysOf(v, `${prefix}${k}.`),
  );
}

export const DICTIONARIES = DICTS;
