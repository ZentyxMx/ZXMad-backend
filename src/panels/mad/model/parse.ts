// Validation of everything MAD's backend sends. Unknown or malformed data is dropped
// (`null`), never partially applied.

import { bool, isObj, num, oneOf, str, type Obj } from '../../../lib/parse';
import { PROVIDERS, type Autonomy, type Locale, type Usage } from '../../../services/types';
import {
  ARTIFACT_KINDS,
  AUDIT_KINDS,
  CLAIM_STATUSES,
  GOAL_STATES,
  KB_PHASES,
  LOG_KINDS,
  REMOTE_STATES,
  TASK_KINDS,
  TASK_STATES,
  type AgentInfo,
  type ApprovalView,
  type Artifact,
  type AuditEntry,
  type ClaimCheck,
  type CollectionInfo,
  type Evidence,
  type Goal,
  type GoalSummary,
  type Hit,
  type KbProgress,
  type LogLine,
  type MadEvent,
  type QuestionView,
  type RemoteStatus,
  type Task,
  type Verification,
} from './types';

const AUTONOMIES: readonly Autonomy[] = ['advisor', 'assistant', 'autonomous'];
const LOCALES: readonly Locale[] = ['es', 'en'];
const TASK_PROVIDERS = [...PROVIDERS, 'local'] as const;

function nullable<T>(v: unknown, parse: (x: unknown) => T | null): T | null | undefined {
  if (v === null || v === undefined) return null;
  const p = parse(v);
  return p === null ? undefined : p;
}

function strings(v: unknown, max = 1000): string[] | null {
  if (!Array.isArray(v) || v.length > max) return null;
  const out: string[] = [];
  for (const x of v) {
    const s = str(x, 10_000);
    if (s === null) return null;
    out.push(s);
  }
  return out;
}

function list<T>(v: unknown, parse: (x: unknown) => T | null, max = 5000): T[] | null {
  if (!Array.isArray(v) || v.length > max) return null;
  const out: T[] = [];
  for (const x of v) {
    const p = parse(x);
    if (p !== null) out.push(p);
  }
  return out;
}

export function parseUsage(v: unknown): Usage | null {
  if (!isObj(v)) return null;
  return {
    inputTokens: num(v.inputTokens) ?? 0,
    outputTokens: num(v.outputTokens) ?? 0,
    cacheReadTokens: num(v.cacheReadTokens) ?? 0,
    cacheWriteTokens: num(v.cacheWriteTokens) ?? 0,
  };
}

export function parseLogLine(v: unknown): LogLine | null {
  if (!isObj(v)) return null;
  const at = num(v.at);
  const kind = oneOf(v.kind, LOG_KINDS);
  const text = str(v.text, 2000);
  return at === null || kind === null || text === null ? null : { at, kind, text };
}

export function parseTask(v: unknown): Task | null {
  if (!isObj(v)) return null;
  const id = str(v.id, 64);
  const agent = str(v.agent, 64);
  const title = str(v.title, 500);
  const kind = oneOf(v.kind, TASK_KINDS);
  const state = oneOf(v.state, TASK_STATES);
  const dependsOn = strings(v.dependsOn, 100);
  if (id === null || agent === null || title === null || kind === null || state === null || dependsOn === null) return null;
  const provider = nullable(v.provider, (x) => oneOf(x, TASK_PROVIDERS));
  const nullableStr = (x: unknown, max: number) => nullable(x, (y) => str(y, max)) ?? null;
  return {
    id,
    agent,
    title,
    instructions: str(v.instructions, 20_000) ?? '',
    dependsOn,
    kind,
    state,
    attempts: num(v.attempts) ?? 0,
    provider: provider ?? null,
    model: nullableStr(v.model, 200),
    startedAt: nullable(v.startedAt, num) ?? null,
    endedAt: nullable(v.endedAt, num) ?? null,
    costUsd: num(v.costUsd) ?? 0,
    usage: parseUsage(v.usage) ?? { inputTokens: 0, outputTokens: 0, cacheReadTokens: 0, cacheWriteTokens: 0 },
    result: nullableStr(v.result, 200_000),
    error: nullableStr(v.error, 5000),
    artifacts: strings(v.artifacts) ?? [],
    evidence: strings(v.evidence) ?? [],
    log: list(v.log, parseLogLine, 500) ?? [],
  };
}

export function parseEvidence(v: unknown): Evidence | null {
  if (!isObj(v)) return null;
  const id = str(v.id, 16);
  const source = str(v.source, 2000);
  const startLine = num(v.startLine);
  const endLine = num(v.endLine);
  if (id === null || !/^S\d+$/.test(id) || source === null || startLine === null || endLine === null) return null;
  return {
    id,
    collection: str(v.collection, 200) ?? '',
    collectionName: str(v.collectionName, 300) ?? '',
    source,
    startLine,
    endLine,
    heading: nullable(v.heading, (x) => str(x, 1000)) ?? null,
    excerpt: str(v.excerpt, 10_000) ?? '',
    taskId: str(v.taskId, 64) ?? '',
    root: str(v.root, 4000) ?? '',
  };
}

function parseClaim(v: unknown): ClaimCheck | null {
  if (!isObj(v)) return null;
  const claim = str(v.claim, 2000);
  const status = oneOf(v.status, CLAIM_STATUSES);
  if (claim === null || status === null) return null;
  return { claim, status, sources: strings(v.sources, 50) ?? [], note: str(v.note, 2000) ?? '' };
}

export function parseVerification(v: unknown): Verification | null {
  if (!isObj(v)) return null;
  const claims = list(v.claims, parseClaim, 100);
  if (claims === null) return null;
  return {
    supported: num(v.supported) ?? 0,
    unsupported: num(v.unsupported) ?? 0,
    contradicted: num(v.contradicted) ?? 0,
    claims,
    summary: str(v.summary, 4000) ?? '',
  };
}

export function parseArtifact(v: unknown): Artifact | null {
  if (!isObj(v)) return null;
  const id = str(v.id, 100);
  const name = str(v.name, 300);
  const kind = oneOf(v.kind, ARTIFACT_KINDS);
  const path = str(v.path, 4000);
  if (id === null || name === null || kind === null || path === null) return null;
  return {
    id,
    taskId: str(v.taskId, 64) ?? '',
    name,
    kind,
    size: num(v.size) ?? 0,
    path,
    createdAt: num(v.createdAt) ?? 0,
  };
}

export function parseGoalSummary(v: unknown): GoalSummary | null {
  if (!isObj(v)) return null;
  const id = str(v.id, 64);
  const title = str(v.title, 500);
  const state = oneOf(v.state, GOAL_STATES);
  if (id === null || title === null || state === null) return null;
  return {
    id,
    title,
    state,
    autonomy: oneOf(v.autonomy, AUTONOMIES) ?? 'assistant',
    createdAt: num(v.createdAt) ?? 0,
    updatedAt: num(v.updatedAt) ?? 0,
    spentUsd: num(v.spentUsd) ?? 0,
    budgetUsd: num(v.budgetUsd) ?? 0,
    tasks: num(v.tasks) ?? 0,
    done: num(v.done) ?? 0,
    failed: num(v.failed) ?? 0,
    error: nullable(v.error, (x) => str(x, 5000)) ?? null,
  };
}

export function parseGoal(v: unknown): Goal | null {
  const summary = parseGoalSummary(v);
  if (!summary || !isObj(v)) return null;
  const tasks = list(v.tasks, parseTask, 100);
  if (tasks === null) return null;
  return {
    id: summary.id,
    title: summary.title,
    text: str(v.text, 100_000) ?? '',
    attachments:
      list(v.attachments, (a) => (isObj(a) && str(a.name, 300) !== null ? { name: String(a.name), text: str(a.text, 300_000) ?? '' } : null), 10) ?? [],
    projectRoot: nullable(v.projectRoot, (x) => str(x, 4000)) ?? null,
    autonomy: summary.autonomy,
    budgetUsd: summary.budgetUsd,
    allowOverDaily: bool(v.allowOverDaily) ?? false,
    locale: oneOf(v.locale, LOCALES) ?? 'es',
    state: summary.state,
    createdAt: summary.createdAt,
    updatedAt: summary.updatedAt,
    planSummary: str(v.planSummary, 5000) ?? '',
    tasks,
    answer: nullable(v.answer, (x) => str(x, 500_000)) ?? null,
    verification: nullable(v.verification, parseVerification) ?? null,
    evidence: list(v.evidence, parseEvidence) ?? [],
    artifacts: list(v.artifacts, parseArtifact) ?? [],
    spentUsd: summary.spentUsd,
    usage: parseUsage(v.usage) ?? { inputTokens: 0, outputTokens: 0, cacheReadTokens: 0, cacheWriteTokens: 0 },
    error: summary.error,
  };
}

export function parseApproval(v: unknown): ApprovalView | null {
  if (!isObj(v)) return null;
  const id = str(v.id, 100);
  const goalId = str(v.goalId, 64);
  if (id === null || goalId === null) return null;
  const base = {
    id,
    goalId,
    taskId: nullable(v.taskId, (x) => str(x, 64)) ?? null,
    daily: bool(v.daily) ?? false,
    createdAt: num(v.createdAt) ?? 0,
  };
  if (v.kind === 'budget') {
    return { ...base, kind: 'budget', spentUsd: num(v.spentUsd) ?? 0, budgetUsd: num(v.budgetUsd) ?? 0, proposedUsd: num(v.proposedUsd) ?? 0 };
  }
  if (v.kind === 'tokens') {
    const proposedTokens = num(v.proposedTokens);
    if (proposedTokens === null) return null;
    return { ...base, kind: 'tokens', spentTokens: num(v.spentTokens) ?? 0, budgetTokens: num(v.budgetTokens) ?? 0, proposedTokens };
  }
  return null;
}

export function parseRemoteStatus(v: unknown): RemoteStatus | null {
  if (!isObj(v)) return null;
  const state = oneOf(v.state, REMOTE_STATES);
  if (state === null) return null;
  return {
    state,
    url: nullable(v.url, (x) => str(x, 500)) ?? null,
    who: nullable(v.who, (x) => str(x, 200)) ?? null,
  };
}

export function parseQuestion(v: unknown): QuestionView | null {
  if (!isObj(v)) return null;
  const id = str(v.id, 100);
  const goalId = str(v.goalId, 64);
  const taskId = str(v.taskId, 64);
  const text = str(v.text, 4000);
  if (id === null || goalId === null || taskId === null || text === null) return null;
  return { id, goalId, taskId, text, createdAt: num(v.createdAt) ?? 0 };
}

export function parseAgent(v: unknown): AgentInfo | null {
  if (!isObj(v)) return null;
  const id = str(v.id, 64);
  const color = str(v.color, 32);
  if (id === null || color === null || !/^#[0-9a-fA-F]{6}$/.test(color)) return null;
  return {
    id,
    description: str(v.description, 2000) ?? '',
    color,
    purpose: str(v.purpose, 32) ?? '',
    tools: strings(v.tools, 50) ?? [],
    plannable: bool(v.plannable) ?? false,
    available: bool(v.available) ?? false,
  };
}

export function parseKbProgress(v: unknown): KbProgress | null {
  if (!isObj(v)) return null;
  const id = str(v.id, 200);
  const phase = oneOf(v.phase, KB_PHASES);
  if (id === null || phase === null) return null;
  return { id, phase, done: num(v.done) ?? 0, total: num(v.total) ?? 0, message: nullable(v.message, (x) => str(x, 2000)) ?? null };
}

export function parseCollection(v: unknown): CollectionInfo | null {
  if (!isObj(v)) return null;
  const id = str(v.id, 200);
  const name = str(v.name, 500);
  const kind = oneOf(v.kind, ['project', 'artifacts'] as const);
  if (id === null || name === null || kind === null) return null;
  return {
    id,
    name,
    kind,
    root: str(v.root, 4000) ?? '',
    files: num(v.files) ?? 0,
    chunks: num(v.chunks) ?? 0,
    semantic: bool(v.semantic) ?? false,
    embedModel: nullable(v.embedModel, (x) => str(x, 200)) ?? null,
    updatedAt: num(v.updatedAt) ?? 0,
    skipped: num(v.skipped) ?? 0,
    truncated: bool(v.truncated) ?? false,
    progress: nullable(v.progress, parseKbProgress) ?? null,
  };
}

export function parseHit(v: unknown): Hit | null {
  if (!isObj(v) || !isObj(v.chunk)) return null;
  const c: Obj = v.chunk;
  const source = str(c.source, 2000);
  const text = str(c.text, 20_000);
  if (source === null || text === null) return null;
  return {
    collection: str(v.collection, 200) ?? '',
    collectionName: str(v.collectionName, 500) ?? '',
    source,
    startLine: num(c.startLine) ?? 0,
    endLine: num(c.endLine) ?? 0,
    heading: nullable(c.heading, (x) => str(x, 1000)) ?? null,
    text,
    score: num(v.score) ?? 0,
    lexical: bool(v.lexical) ?? false,
    semantic: bool(v.semantic) ?? false,
  };
}

export function parseAudit(v: unknown): AuditEntry | null {
  if (!isObj(v)) return null;
  const at = num(v.at);
  const kind = oneOf(v.kind, AUDIT_KINDS);
  const detail = str(v.detail, 2000);
  if (at === null || kind === null || detail === null) return null;
  return { at, kind, taskId: nullable(v.taskId, (x) => str(x, 64)) ?? null, detail };
}

export function parseList<T>(v: unknown, parse: (x: unknown) => T | null): T[] {
  return list(v, parse) ?? [];
}

export function parseMadEvent(v: unknown): MadEvent | null {
  if (!isObj(v) || typeof v.type !== 'string') return null;
  const goalId = str(v.goalId, 64);
  switch (v.type) {
    case 'goal': {
      const goal = parseGoalSummary(v.goal);
      return goal && { type: 'goal', goal };
    }
    case 'plan': {
      const tasks = list(v.tasks, parseTask, 100);
      return goalId !== null && tasks !== null ? { type: 'plan', goalId, summary: str(v.summary, 5000) ?? '', tasks } : null;
    }
    case 'task': {
      const task = parseTask(v.task);
      return goalId !== null && task ? { type: 'task', goalId, task } : null;
    }
    case 'log': {
      const taskId = str(v.taskId, 64);
      const line = parseLogLine(v.line);
      return goalId !== null && taskId !== null && line ? { type: 'log', goalId, taskId, line } : null;
    }
    case 'cost': {
      const usage = parseUsage(v.usage);
      const spentUsd = num(v.spentUsd);
      if (goalId === null || usage === null || spentUsd === null) return null;
      return {
        type: 'cost',
        goalId,
        usage,
        spentUsd,
        budgetUsd: num(v.budgetUsd) ?? 0,
        daySpentUsd: num(v.daySpentUsd) ?? 0,
        dayBudgetUsd: num(v.dayBudgetUsd) ?? 0,
      };
    }
    case 'evidence': {
      const items = list(v.items, parseEvidence, 500);
      return goalId !== null && items ? { type: 'evidence', goalId, items } : null;
    }
    case 'artifact': {
      const artifact = parseArtifact(v.artifact);
      return goalId !== null && artifact ? { type: 'artifact', goalId, artifact } : null;
    }
    case 'answerDelta': {
      const text = str(v.text, 100_000);
      return goalId !== null && text !== null ? { type: 'answerDelta', goalId, text } : null;
    }
    case 'done': {
      const state = oneOf(v.state, GOAL_STATES);
      if (goalId === null || state === null) return null;
      return {
        type: 'done',
        goalId,
        state,
        answer: nullable(v.answer, (x) => str(x, 500_000)) ?? null,
        verification: nullable(v.verification, parseVerification) ?? null,
        error: nullable(v.error, (x) => str(x, 5000)) ?? null,
      };
    }
    case 'approval': {
      const approval = parseApproval(v.approval);
      return approval && { type: 'approval', approval };
    }
    case 'approvalClosed': {
      const id = str(v.id, 100);
      return id === null ? null : { type: 'approvalClosed', id };
    }
    case 'question': {
      const question = parseQuestion(v.question);
      return question && { type: 'question', question };
    }
    case 'questionClosed': {
      const id = str(v.id, 100);
      return id === null ? null : { type: 'questionClosed', id };
    }
    case 'kb': {
      const collections = list(v.collections, parseCollection, 500);
      return collections && { type: 'kb', collections };
    }
    case 'kbProgress': {
      const progress = parseKbProgress(v.progress);
      return progress && { type: 'kbProgress', progress };
    }
    case 'goalDeleted':
      return goalId === null ? null : { type: 'goalDeleted', goalId };
    case 'remote': {
      const status = parseRemoteStatus(v);
      return status && { type: 'remote', ...status };
    }
    default:
      return null;
  }
}
