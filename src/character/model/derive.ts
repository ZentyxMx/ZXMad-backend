// MADI's face for MAD: from what MAD and the chat are doing to the sphere's input.

import type { CharacterInput, Mood } from './frame';

export interface CharacterSignals {
  waitingUser: boolean;
  planning: boolean;
  working: boolean;
  chatStreaming: boolean;
  recent: 'ok' | 'error' | null;
  /** Colors of the agents running now. */
  agents: string[];
  inflow: number;
}

export function deriveMood(s: CharacterSignals): Mood {
  if (s.waitingUser) return 'permission';
  if (s.planning) return 'thinking';
  if (s.working || s.chatStreaming) return 'working';
  if (s.recent === 'ok') return 'happy';
  if (s.recent === 'error') return 'sad';
  return 'idle';
}

export function deriveCharacter(s: CharacterSignals): CharacterInput {
  return {
    mood: deriveMood(s),
    orbiters: s.agents.map((color) => ({ color })),
    mcpRing: false,
    inflow: s.inflow,
  };
}
