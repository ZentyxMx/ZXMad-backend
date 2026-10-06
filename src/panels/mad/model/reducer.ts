// Pure reducer: MAD events → UI state. Never mutates its input.

import { ZERO_USAGE } from '../../../services/types';
import type {
  ApprovalView,
  CollectionInfo,
  CostSnapshot,
  Goal,
  GoalSummary,
  MadEvent,
  QuestionView,
  RemoteStatus,
  Task,
} from './types';

export const MAX_LOG = 200;

export interface MadState {
  goals: GoalSummary[];
  details: Record<string, Goal>;
  /** Answer text streaming in during synthesis. */
  streaming: Record<string, string>;
  costs: Record<string, CostSnapshot>;
  approvals: ApprovalView[];
  questions: QuestionView[];
  collections: CollectionInfo[];
  /** Where MAD runs: this machine (`off`) or the organization's server. */
  remote: RemoteStatus;
}

export function emptyMadState(): MadState {
  return {
    goals: [],
    details: {},
    streaming: {},
    costs: {},
    approvals: [],
    questions: [],
    collections: [],
    remote: { state: 'off', url: null, who: null },
  };
}

function skeleton(s: GoalSummary): Goal {
  return {
    id: s.id,
    title: s.title,
    text: s.title,
    attachments: [],
    projectRoot: null,
    autonomy: s.autonomy,
    budgetUsd: s.budgetUsd,
    allowOverDaily: false,
    locale: 'es',
    state: s.state,
    createdAt: s.createdAt,
    updatedAt: s.updatedAt,
    planSummary: '',
    tasks: [],
    answer: null,
    verification: null,
    evidence: [],
    artifacts: [],
    spentUsd: s.spentUsd,
    usage: ZERO_USAGE,
    error: s.error,
  };
}

function upsertSummary(list: GoalSummary[], goal: GoalSummary): GoalSummary[] {
  const rest = list.filter((g) => g.id !== goal.id);
  return [goal, ...rest].sort((a, b) => b.createdAt - a.createdAt);
}

function withGoal(state: MadState, goalId: string, f: (g: Goal) => Goal): MadState {
  const goal = state.details[goalId];
  if (!goal) return state;
  return { ...state, details: { ...state.details, [goalId]: f(goal) } };
}

function mergeTask(previous: Task | undefined, next: Task): Task {
  // Events carry tasks without logs; keep the log we already have.
  return previous && next.log.length === 0 ? { ...next, log: previous.log } : next;
}

/** Replaces a goal's detail with a fresh snapshot (from `mad_goal`). */
export function loadGoal(state: MadState, goal: Goal): MadState {
  return { ...state, details: { ...state.details, [goal.id]: goal } };
}

export function applyMadEvent(state: MadState, e: MadEvent): MadState {
  switch (e.type) {
    case 'goal': {
      const details = state.details[e.goal.id]
        ? {
            ...state.details,
            [e.goal.id]: {
              ...(state.details[e.goal.id] as Goal),
              state: e.goal.state,
              title: e.goal.title,
              spentUsd: e.goal.spentUsd,
              budgetUsd: e.goal.budgetUsd,
              updatedAt: e.goal.updatedAt,
              error: e.goal.error,
              autonomy: e.goal.autonomy,
            },
          }
        : { ...state.details, [e.goal.id]: skeleton(e.goal) };
      return { ...state, goals: upsertSummary(state.goals, e.goal), details };
    }
    case 'plan':
      return withGoal(state, e.goalId, (g) => ({
        ...g,
        planSummary: e.summary,
        tasks: e.tasks.map((t) => mergeTask(g.tasks.find((p) => p.id === t.id), t)),
      }));
    case 'task':
      return withGoal(state, e.goalId, (g) => {
        const exists = g.tasks.some((t) => t.id === e.task.id);
        const tasks = exists
          ? g.tasks.map((t) => (t.id === e.task.id ? mergeTask(t, e.task) : t))
          : [...g.tasks, e.task];
        return { ...g, tasks };
      });
    case 'log':
      return withGoal(state, e.goalId, (g) => ({
        ...g,
        tasks: g.tasks.map((t) => (t.id === e.taskId ? { ...t, log: [...t.log, e.line].slice(-MAX_LOG) } : t)),
      }));
    case 'cost': {
      const next = withGoal(state, e.goalId, (g) => ({ ...g, spentUsd: e.spentUsd, budgetUsd: e.budgetUsd, usage: e.usage }));
      return {
        ...next,
        costs: {
          ...next.costs,
          [e.goalId]: { spentUsd: e.spentUsd, budgetUsd: e.budgetUsd, daySpentUsd: e.daySpentUsd, dayBudgetUsd: e.dayBudgetUsd },
        },
      };
    }
    case 'evidence':
      return withGoal(state, e.goalId, (g) => {
        const known = new Set(g.evidence.map((x) => x.id));
        return { ...g, evidence: [...g.evidence, ...e.items.filter((x) => !known.has(x.id))] };
      });
    case 'artifact':
      return withGoal(state, e.goalId, (g) =>
        g.artifacts.some((a) => a.id === e.artifact.id) ? g : { ...g, artifacts: [...g.artifacts, e.artifact] },
      );
    case 'answerDelta':
      return { ...state, streaming: { ...state.streaming, [e.goalId]: (state.streaming[e.goalId] ?? '') + e.text } };
    case 'done': {
      const { [e.goalId]: _, ...streaming } = state.streaming;
      const next = withGoal(state, e.goalId, (g) => ({
        ...g,
        state: e.state,
        answer: e.answer,
        verification: e.verification,
        error: e.error,
      }));
      return {
        ...next,
        streaming,
        goals: next.goals.map((g) => (g.id === e.goalId ? { ...g, state: e.state, error: e.error } : g)),
      };
    }
    case 'approval':
      return { ...state, approvals: [...state.approvals.filter((a) => a.id !== e.approval.id), e.approval] };
    case 'approvalClosed':
      return { ...state, approvals: state.approvals.filter((a) => a.id !== e.id) };
    case 'question':
      return { ...state, questions: [...state.questions.filter((q) => q.id !== e.question.id), e.question] };
    case 'questionClosed':
      return { ...state, questions: state.questions.filter((q) => q.id !== e.id) };
    case 'kb':
      return {
        ...state,
        // Keep in-flight progress of collections the list does not know yet.
        collections: [
          ...e.collections,
          ...state.collections.filter((c) => c.progress && !e.collections.some((n) => n.id === c.id) && c.files === 0),
        ],
      };
    case 'kbProgress': {
      const p = e.progress;
      const exists = state.collections.some((c) => c.id === p.id);
      const collections = exists
        ? state.collections.map((c) => (c.id === p.id ? { ...c, progress: p } : c))
        : [
            ...state.collections,
            {
              id: p.id,
              name: p.id,
              kind: 'project' as const,
              root: '',
              files: 0,
              chunks: 0,
              semantic: false,
              embedModel: null,
              updatedAt: 0,
              skipped: 0,
              truncated: false,
              progress: p,
            },
          ];
      return { ...state, collections };
    }
    case 'goalDeleted': {
      const { [e.goalId]: _, ...details } = state.details;
      return { ...state, details, goals: state.goals.filter((g) => g.id !== e.goalId) };
    }
    case 'remote':
      return { ...state, remote: { state: e.state, url: e.url, who: e.who } };
  }
}

/** Planned tasks in a running state, for MADI's orbiting spheres and the activity bar. */
export function runningTasks(state: MadState): { goalId: string; task: Task }[] {
  const out: { goalId: string; task: Task }[] = [];
  for (const g of Object.values(state.details)) {
    for (const t of g.tasks) {
      if (t.state === 'running' || t.state === 'waitingUser' || t.state === 'waitingApproval') out.push({ goalId: g.id, task: t });
    }
  }
  return out;
}
