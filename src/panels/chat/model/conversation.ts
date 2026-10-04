// Chat messages and how stream events change them. Pure.

import { isObj, num, oneOf, str, bool } from '../../../lib/parse';
import type { ChatEvent, ChatTurnIn } from '../../../services/ChatService';
import { PROVIDERS, type ProviderId } from '../../../services/types';

export interface ToolActivity {
  id: string;
  name: string;
  detail: string;
  ok: boolean | null;
}

export type MessageStatus = 'streaming' | 'done' | 'error' | 'cancelled';

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  text: string;
  status: MessageStatus;
  provider: ProviderId | null;
  model: string | null;
  tools: ToolActivity[];
  costUsd: number | null;
  error: string | null;
  noProviders: boolean;
}

export function userMessage(id: string, text: string): ChatMessage {
  return { id, role: 'user', text, status: 'done', provider: null, model: null, tools: [], costUsd: null, error: null, noProviders: false };
}

export function pendingAssistant(id: string): ChatMessage {
  return { ...userMessage(id, ''), role: 'assistant', status: 'streaming' };
}

export function parseChatEvent(v: unknown): ChatEvent | null {
  if (!isObj(v)) return null;
  switch (v.type) {
    case 'attempt': {
      const provider = oneOf(v.provider, PROVIDERS);
      const model = str(v.model, 200);
      return provider && model !== null ? { type: 'attempt', provider, model } : null;
    }
    case 'delta': {
      const text = str(v.text, 100_000);
      return text === null ? null : { type: 'delta', text };
    }
    case 'toolStart': {
      const id = str(v.id, 200);
      const name = str(v.name, 100);
      const detail = str(v.detail, 1000);
      return id !== null && name !== null && detail !== null ? { type: 'toolStart', id, name, detail } : null;
    }
    case 'toolEnd': {
      const id = str(v.id, 200);
      const ok = bool(v.ok);
      return id !== null && ok !== null ? { type: 'toolEnd', id, ok } : null;
    }
    case 'done': {
      const provider = v.provider === null ? null : oneOf(v.provider, PROVIDERS);
      const usage = isObj(v.usage) ? v.usage : {};
      return {
        type: 'done',
        provider,
        model: str(v.model, 200) ?? '',
        usage: {
          inputTokens: num(usage.inputTokens) ?? 0,
          outputTokens: num(usage.outputTokens) ?? 0,
          cacheReadTokens: num(usage.cacheReadTokens) ?? 0,
          cacheWriteTokens: num(usage.cacheWriteTokens) ?? 0,
        },
        costUsd: num(v.costUsd) ?? 0,
      };
    }
    case 'error': {
      const message = str(v.message, 5000);
      return message === null ? null : { type: 'error', message, noProviders: bool(v.noProviders) ?? false };
    }
    case 'cancelled':
      return { type: 'cancelled' };
    default:
      return null;
  }
}

export function applyChatEvent(m: ChatMessage, e: ChatEvent): ChatMessage {
  switch (e.type) {
    case 'attempt':
      return { ...m, provider: e.provider, model: e.model };
    case 'delta':
      return { ...m, text: m.text + e.text };
    case 'toolStart':
      return { ...m, tools: [...m.tools, { id: e.id, name: e.name, detail: e.detail, ok: null }] };
    case 'toolEnd':
      return { ...m, tools: m.tools.map((t) => (t.id === e.id ? { ...t, ok: e.ok } : t)) };
    case 'done':
      return { ...m, status: 'done', provider: e.provider ?? m.provider, model: e.model || m.model, costUsd: e.costUsd };
    case 'error':
      return { ...m, status: 'error', error: e.message, noProviders: e.noProviders };
    case 'cancelled':
      return { ...m, status: 'cancelled' };
  }
}

/** Conversation sent to Rust: finished exchanges only. */
export function toTurns(messages: ChatMessage[]): ChatTurnIn[] {
  return messages
    .filter((m) => m.role === 'user' || (m.status === 'done' && m.text.trim()))
    .map((m) => ({ role: m.role, text: m.text }));
}
