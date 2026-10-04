// Mirror of the closed model list in `src-tauri/src/catalog.rs` (verified 2026-10-03).
// `catalog.test.ts` fails if both lists drift apart.

import type { ProviderId } from '../services/types';

export const TEXT_MODEL_IDS: Record<ProviderId, readonly string[]> = {
  anthropic: ['claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-4-5', 'claude-fable-5-1'],
  openai: ['gpt-6-astra', 'gpt-6.1-sol', 'gpt-6-sol', 'gpt-6-luna'],
  gemini: ['gemini-3.1-pro-preview', 'gemini-3.8-flash', 'gemini-3.5-flash-lite'],
  nvidia: [
    'nvidia/nemotron-3-ultra-550b-a55b',
    'nvidia/nemotron-3-super-120b-a12b',
    'nvidia/nemotron-3.5-lightning-30b-a3b',
    'moonshotai/kimi-k3',
    'z-ai/glm-5.3',
    'z-ai/glm-5.3-flash',
    'deepseek-ai/deepseek-v4.1-flash',
    'poolside/laguna-xs-2.1',
    'meta/muse-glimmer-30b',
    'google/gemma-4-31b-it',
    'openai/gpt-oss-20b',
  ],
};

export const PROVIDER_LABELS: Record<ProviderId, string> = {
  anthropic: 'Claude',
  nvidia: 'NVIDIA',
  openai: 'OpenAI',
  gemini: 'Gemini',
};

export function isKnownModel(provider: ProviderId, id: string): boolean {
  return TEXT_MODEL_IDS[provider].includes(id);
}
