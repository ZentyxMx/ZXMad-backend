// Shapes of MAD's data as sent by Rust (serde camelCase). Always validated by `parse.ts`.

import type { Autonomy, Locale, ProviderId, Usage } from '../../../services/types';

export type GoalState =
  | 'planning'
  | 'proposed'
  | 'running'
  | 'paused'
  | 'synthesizing'
  | 'verifying'
  | 'done'
  | 'failed'
  | 'cancelled';
export const GOAL_STATES: readonly GoalState[] = [
  'planning', 'proposed', 'running', 'paused', 'synthesizing', 'verifying', 'done', 'failed', 'cancelled',
];
export const ACTIVE_GOAL_STATES: readonly GoalState[] = ['planning', 'running', 'paused', 'synthesizing', 'verifying'];

export type TaskState = 'queued' | 'running' | 'waitingApproval' | 'waitingUser' | 'done' | 'failed' | 'cancelled';
export const TASK_STATES: readonly TaskState[] = [
  'queued', 'running', 'waitingApproval', 'waitingUser', 'done', 'failed', 'cancelled',
];

export type TaskKind = 'planned' | 'synthesis' | 'verification';
export const TASK_KINDS: readonly TaskKind[] = ['planned', 'synthesis', 'verification'];

export type LogKind = 'info' | 'tool' | 'warn' | 'error';
export const LOG_KINDS: readonly LogKind[] = ['info', 'tool', 'warn', 'error'];

export interface LogLine {
  at: number;
  kind: LogKind;
  text: string;
}

export interface Task {
  id: string;
  agent: string;
  title: string;
  instructions: string;
  dependsOn: string[];
  kind: TaskKind;
  state: TaskState;
  attempts: number;
  /** `local`: the organization's vLLM pool behind the MAD server. */
  provider: ProviderId | 'local' | null;
  model: string | null;
  startedAt: number | null;
  endedAt: number | null;
  costUsd: number;
  usage: Usage;
  result: string | null;
  error: string | null;
  artifacts: string[];
  evidence: string[];
  log: LogLine[];
}

export interface Evidence {
  id: string;
  collection: string;
  collectionName: string;
  source: string;
  startLine: number;
  endLine: number;
  heading: string | null;
  excerpt: string;
  taskId: string;
  root: string;
}

export type ClaimStatus = 'supported' | 'unsupported' | 'contradicted';
export const CLAIM_STATUSES: readonly ClaimStatus[] = ['supported', 'unsupported', 'contradicted'];

export interface ClaimCheck {
  claim: string;
  status: ClaimStatus;
  sources: string[];
  note: string;
}

export interface Verification {
  supported: number;
  unsupported: number;
  contradicted: number;
  claims: ClaimCheck[];
  summary: string;
}

export type ArtifactKind = 'markdown' | 'text' | 'json';
export const ARTIFACT_KINDS: readonly ArtifactKind[] = ['markdown', 'text', 'json'];

export interface Artifact {
  id: string;
  taskId: string;
  name: string;
  kind: ArtifactKind;
  size: number;
  path: string;
  createdAt: number;
}

export interface GoalAttachment {
  name: string;
  text: string;
}

export interface Goal {
  id: string;
  title: string;
  text: string;
  attachments: GoalAttachment[];
  projectRoot: string | null;
  autonomy: Autonomy;
  budgetUsd: number;
  allowOverDaily: boolean;
  locale: Locale;
  state: GoalState;
  createdAt: number;
  updatedAt: number;
  planSummary: string;
  tasks: Task[];
  answer: string | null;
  verification: Verification | null;
  evidence: Evidence[];
  artifacts: Artifact[];
  spentUsd: number;
  usage: Usage;
  error: string | null;
}

export interface GoalSummary {
  id: string;
  title: string;
  state: GoalState;
  autonomy: Autonomy;
  createdAt: number;
  updatedAt: number;
  spentUsd: number;
  budgetUsd: number;
  tasks: number;
  done: number;
  failed: number;
  error: string | null;
}

interface ApprovalBase {
  id: string;
  goalId: string;
  taskId: string | null;
  daily: boolean;
  createdAt: number;
}

/** `budget`: estimated USD (MAD on this machine). `tokens`: the MAD server's token budget. */
export type ApprovalView =
  | (ApprovalBase & { kind: 'budget'; spentUsd: number; budgetUsd: number; proposedUsd: number })
  | (ApprovalBase & { kind: 'tokens'; spentTokens: number; budgetTokens: number; proposedTokens: number });

export interface QuestionView {
  id: string;
  goalId: string;
  taskId: string;
  text: string;
  createdAt: number;
}

export interface AgentInfo {
  id: string;
  description: string;
  color: string;
  purpose: string;
  tools: string[];
  plannable: boolean;
  available: boolean;
}

export type KbPhase = 'idle' | 'scanning' | 'chunking' | 'embedding' | 'saving' | 'ready' | 'error';
export const KB_PHASES: readonly KbPhase[] = ['idle', 'scanning', 'chunking', 'embedding', 'saving', 'ready', 'error'];

export interface KbProgress {
  id: string;
  phase: KbPhase;
  done: number;
  total: number;
  message: string | null;
}

export interface CollectionInfo {
  id: string;
  name: string;
  kind: 'project' | 'artifacts';
  root: string;
  files: number;
  chunks: number;
  semantic: boolean;
  embedModel: string | null;
  updatedAt: number;
  skipped: number;
  truncated: boolean;
  progress: KbProgress | null;
}

export interface Hit {
  collection: string;
  collectionName: string;
  source: string;
  startLine: number;
  endLine: number;
  heading: string | null;
  text: string;
  score: number;
  lexical: boolean;
  semantic: boolean;
}

export type AuditKind = 'goal' | 'plan' | 'task' | 'tool' | 'model' | 'approval' | 'artifact' | 'knowledge' | 'guard';
export const AUDIT_KINDS: readonly AuditKind[] = [
  'goal', 'plan', 'task', 'tool', 'model', 'approval', 'artifact', 'knowledge', 'guard',
];

export interface AuditEntry {
  at: number;
  kind: AuditKind;
  taskId: string | null;
  detail: string;
}

export interface CostSnapshot {
  spentUsd: number;
  budgetUsd: number;
  daySpentUsd: number;
  dayBudgetUsd: number;
}

export type RemoteState = 'off' | 'connecting' | 'connected' | 'offline' | 'unauthorized' | 'noToken' | 'badUrl';
export const REMOTE_STATES: readonly RemoteState[] = ['off', 'connecting', 'connected', 'offline', 'unauthorized', 'noToken', 'badUrl'];

export interface RemoteStatus {
  state: RemoteState;
  url: string | null;
  /** "Name · Department" of the employee, once connected. */
  who: string | null;
}

export type MadEvent =
  | { type: 'goal'; goal: GoalSummary }
  | { type: 'plan'; goalId: string; summary: string; tasks: Task[] }
  | { type: 'task'; goalId: string; task: Task }
  | { type: 'log'; goalId: string; taskId: string; line: LogLine }
  | ({ type: 'cost'; goalId: string; usage: Usage } & CostSnapshot)
  | { type: 'evidence'; goalId: string; items: Evidence[] }
  | { type: 'artifact'; goalId: string; artifact: Artifact }
  | { type: 'answerDelta'; goalId: string; text: string }
  | {
      type: 'done';
      goalId: string;
      state: GoalState;
      answer: string | null;
      verification: Verification | null;
      error: string | null;
    }
  | { type: 'approval'; approval: ApprovalView }
  | { type: 'approvalClosed'; id: string }
  | { type: 'question'; question: QuestionView }
  | { type: 'questionClosed'; id: string }
  | { type: 'kb'; collections: CollectionInfo[] }
  | { type: 'kbProgress'; progress: KbProgress }
  | { type: 'goalDeleted'; goalId: string }
  | ({ type: 'remote' } & RemoteStatus);
