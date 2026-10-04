// What MADI is doing, as short items for the activity bar. Approvals and questions always
// come first, like a Claude Code permission.

import type { Params } from '../../lib/i18n.svelte';

export type Tone = 'info' | 'warn' | 'ok' | 'error';

export interface ActivityItem {
  id: string;
  tone: Tone;
  key: string;
  params?: Params;
  priority: number;
}

export interface ActivityInput {
  approvals: number;
  questions: number;
  planning: number;
  synthesizing: number;
  running: { agent: string; title: string }[];
  chatStreaming: boolean;
  chatProvider: string | null;
  indexing: number;
  lastDone: { title: string; ok: boolean } | null;
}

export function collectActivity(i: ActivityInput): ActivityItem[] {
  const items: ActivityItem[] = [];
  if (i.approvals > 0) items.push({ id: 'approvals', tone: 'warn', key: 'activity.approvals', params: { n: i.approvals }, priority: 100 });
  if (i.questions > 0) items.push({ id: 'questions', tone: 'warn', key: 'activity.questions', params: { n: i.questions }, priority: 90 });
  if (i.planning > 0) items.push({ id: 'planning', tone: 'info', key: 'activity.planning', priority: 60 });
  const [only] = i.running;
  if (i.running.length === 1 && only) {
    items.push({ id: 'running', tone: 'info', key: 'activity.agent', params: { agent: only.agent, title: only.title }, priority: 50 });
  } else if (i.running.length > 1) {
    items.push({ id: 'running', tone: 'info', key: 'activity.agents', params: { n: i.running.length }, priority: 50 });
  }
  if (i.synthesizing > 0) items.push({ id: 'synth', tone: 'info', key: 'activity.synthesizing', priority: 45 });
  if (i.chatStreaming) items.push({ id: 'chat', tone: 'info', key: 'activity.chat', params: { provider: i.chatProvider ?? '…' }, priority: 40 });
  if (i.indexing > 0) items.push({ id: 'kb', tone: 'info', key: 'activity.indexing', params: { n: i.indexing }, priority: 30 });
  if (i.lastDone) {
    items.push({
      id: 'done',
      tone: i.lastDone.ok ? 'ok' : 'error',
      key: i.lastDone.ok ? 'activity.done' : 'activity.failed',
      params: { title: i.lastDone.title },
      priority: 10,
    });
  }
  return items.sort((a, b) => b.priority - a.priority);
}
