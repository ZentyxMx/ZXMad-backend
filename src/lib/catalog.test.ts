import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { TEXT_MODEL_IDS } from './catalog';
import type { ProviderId } from '../services/types';

const VARIANTS: Record<string, ProviderId> = {
  Anthropic: 'anthropic',
  Nvidia: 'nvidia',
  Openai: 'openai',
  Gemini: 'gemini',
};

describe('model catalog', () => {
  it('matches the Rust closed list exactly', () => {
    const rust = readFileSync(resolve(process.cwd(), 'src-tauri/src/catalog.rs'), 'utf8');
    const fromRust: Record<ProviderId, string[]> = { anthropic: [], nvidia: [], openai: [], gemini: [] };
    for (const match of rust.matchAll(/\bm\("([^"]+)",\s*(\w+),/g)) {
      const provider = VARIANTS[match[2] ?? ''];
      expect(provider, `unknown provider ${match[2]}`).toBeDefined();
      if (provider && match[1]) fromRust[provider].push(match[1]);
    }
    for (const provider of Object.keys(fromRust) as ProviderId[]) {
      expect([...TEXT_MODEL_IDS[provider]].sort()).toEqual([...fromRust[provider]].sort());
    }
  });
});
