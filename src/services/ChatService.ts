import type { ProviderId, Usage } from './types';

export interface ChatTurnIn {
  role: 'user' | 'assistant';
  text: string;
}

export interface ChatInput {
  id: string;
  messages: ChatTurnIn[];
  useProject: boolean;
  web: boolean;
}

export type ChatEvent =
  | { type: 'attempt'; provider: ProviderId; model: string }
  | { type: 'delta'; text: string }
  | { type: 'toolStart'; id: string; name: string; detail: string }
  | { type: 'toolEnd'; id: string; ok: boolean }
  | { type: 'done'; provider: ProviderId | null; model: string; usage: Usage; costUsd: number }
  | { type: 'error'; message: string; noProviders: boolean }
  | { type: 'cancelled' };

export interface ChatService {
  /** Resolves when the turn ends; events arrive through `onEvent` (unvalidated). */
  send(input: ChatInput, onEvent: (event: unknown) => void): Promise<void>;
  cancel(id: string): Promise<void>;
}
