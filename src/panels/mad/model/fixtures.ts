// Builders shared by tests and the browser demo.

import { ZERO_USAGE } from '../../../services/types';
import type { Goal, GoalSummary, Task } from './types';

export function task(id: string, agent: string, dependsOn: string[] = [], patch: Partial<Task> = {}): Task {
  return {
    id,
    agent,
    title: id,
    instructions: '',
    dependsOn,
    kind: 'planned',
    state: 'queued',
    attempts: 0,
    provider: null,
    model: null,
    startedAt: null,
    endedAt: null,
    costUsd: 0,
    usage: ZERO_USAGE,
    result: null,
    error: null,
    artifacts: [],
    evidence: [],
    log: [],
    ...patch,
  };
}

export function summary(id: string, patch: Partial<GoalSummary> = {}): GoalSummary {
  return {
    id,
    title: `Objetivo ${id}`,
    state: 'planning',
    autonomy: 'assistant',
    createdAt: 1,
    updatedAt: 1,
    spentUsd: 0,
    budgetUsd: 2,
    tasks: 0,
    done: 0,
    failed: 0,
    error: null,
    ...patch,
  };
}

export function goal(id: string, tasks: Task[] = [], patch: Partial<Goal> = {}): Goal {
  return {
    id,
    title: `Objetivo ${id}`,
    text: `Objetivo ${id}`,
    attachments: [],
    projectRoot: null,
    autonomy: 'assistant',
    budgetUsd: 2,
    allowOverDaily: false,
    locale: 'es',
    state: 'running',
    createdAt: 1,
    updatedAt: 1,
    planSummary: '',
    tasks,
    answer: null,
    verification: null,
    evidence: [],
    artifacts: [],
    spentUsd: 0,
    usage: ZERO_USAGE,
    error: null,
    ...patch,
  };
}
