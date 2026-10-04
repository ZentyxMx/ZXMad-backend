import { describe, expect, it } from 'vitest';
import { levels, progress } from './dag';
import { goal, summary, task } from './fixtures';
import { parseGoal, parseMadEvent } from './parse';
import { applyMadEvent, emptyMadState, loadGoal, runningTasks } from './reducer';
import type { MadEvent } from './types';

describe('parseMadEvent', () => {
  it('accepts valid events from Rust', () => {
    const e = parseMadEvent({
      type: 'task',
      goalId: 'g-1',
      task: { ...task('r1', 'retriever'), state: 'running', log: [] },
    });
    expect(e?.type).toBe('task');
    expect(parseMadEvent({ type: 'answerDelta', goalId: 'g-1', text: 'Hola' })).toEqual({ type: 'answerDelta', goalId: 'g-1', text: 'Hola' });
  });

  it('rejects malformed or unknown events', () => {
    expect(parseMadEvent(null)).toBeNull();
    expect(parseMadEvent({ type: 'nope' })).toBeNull();
    expect(parseMadEvent({ type: 'task', goalId: 'g', task: { id: 'x' } })).toBeNull();
    expect(parseMadEvent({ type: 'log', goalId: 'g', taskId: 't', line: { at: 1, kind: 'html', text: 'x' } })).toBeNull();
    expect(parseMadEvent({ type: 'evidence', goalId: 'g', items: [{ id: '<b>', source: 'a', startLine: 1, endLine: 2 }] })).toEqual({
      type: 'evidence',
      goalId: 'g',
      items: [],
    });
    expect(parseMadEvent({ type: 'approval', approval: { id: 'a', goalId: 'g', kind: 'delete' } })).toBeNull();
  });

  it('parses full goals and drops bad nested items', () => {
    const g = parseGoal({ ...goal('g-1', [task('a', 'docs')]), evidence: [{ id: 'S1', source: 'a.md', startLine: 1, endLine: 3 }, { bad: true }] });
    expect(g?.tasks).toHaveLength(1);
    expect(g?.evidence).toHaveLength(1);
    expect(parseGoal({ id: 'x' })).toBeNull();
  });
});

describe('applyMadEvent', () => {
  const apply = (events: MadEvent[]) => events.reduce(applyMadEvent, emptyMadState());

  it('builds a goal from events and keeps logs across task updates', () => {
    const s = apply([
      { type: 'goal', goal: summary('g1', { state: 'planning' }) },
      { type: 'plan', goalId: 'g1', summary: 'Plan', tasks: [task('r1', 'retriever'), task('a1', 'analyst', ['r1'])] },
      { type: 'task', goalId: 'g1', task: task('r1', 'retriever', [], { state: 'running' }) },
      { type: 'log', goalId: 'g1', taskId: 'r1', line: { at: 1, kind: 'tool', text: 'kb_search "x"' } },
      { type: 'task', goalId: 'g1', task: task('r1', 'retriever', [], { state: 'done', result: 'ok [S1]' }) },
      { type: 'evidence', goalId: 'g1', items: [{ id: 'S1', collection: 'c', collectionName: 'demo', source: 'a.md', startLine: 1, endLine: 2, heading: null, excerpt: 'x', taskId: 'r1', root: '/p' }] },
      { type: 'answerDelta', goalId: 'g1', text: 'Respu' },
      { type: 'answerDelta', goalId: 'g1', text: 'esta' },
    ]);
    const g = s.details.g1!;
    expect(g.planSummary).toBe('Plan');
    expect(g.tasks[0]?.state).toBe('done');
    expect(g.tasks[0]?.log).toHaveLength(1);
    expect(g.evidence).toHaveLength(1);
    expect(s.streaming.g1).toBe('Respuesta');
    const done = applyMadEvent(s, { type: 'done', goalId: 'g1', state: 'done', answer: 'Respuesta [S1]', verification: null, error: null });
    expect(done.streaming.g1).toBeUndefined();
    expect(done.details.g1?.answer).toBe('Respuesta [S1]');
    expect(done.goals[0]?.state).toBe('done');
  });

  it('tracks approvals, questions, costs, knowledge and deletions', () => {
    let s = apply([{ type: 'goal', goal: summary('g1') }]);
    s = applyMadEvent(s, { type: 'approval', approval: { id: 'a1', goalId: 'g1', taskId: null, kind: 'budget', spentUsd: 2, budgetUsd: 2, proposedUsd: 4, daily: false, createdAt: 1 } });
    s = applyMadEvent(s, { type: 'question', question: { id: 'q1', goalId: 'g1', taskId: 't', text: '¿?', createdAt: 1 } });
    s = applyMadEvent(s, { type: 'cost', goalId: 'g1', spentUsd: 0.5, budgetUsd: 2, daySpentUsd: 1, dayBudgetUsd: 10, usage: { inputTokens: 1, outputTokens: 2, cacheReadTokens: 0, cacheWriteTokens: 0 } });
    expect(s.approvals).toHaveLength(1);
    expect(s.questions).toHaveLength(1);
    expect(s.details.g1?.spentUsd).toBe(0.5);
    expect(s.costs.g1?.daySpentUsd).toBe(1);
    s = applyMadEvent(s, { type: 'approvalClosed', id: 'a1' });
    s = applyMadEvent(s, { type: 'questionClosed', id: 'q1' });
    expect(s.approvals).toHaveLength(0);
    expect(s.questions).toHaveLength(0);
    s = applyMadEvent(s, { type: 'kbProgress', progress: { id: 'project-1', phase: 'scanning', done: 0, total: 0, message: null } });
    expect(s.collections[0]?.progress?.phase).toBe('scanning');
    s = applyMadEvent(s, { type: 'goalDeleted', goalId: 'g1' });
    expect(s.goals).toHaveLength(0);
    expect(s.details.g1).toBeUndefined();
  });

  it('lists running tasks and loads snapshots', () => {
    let s = loadGoal(emptyMadState(), goal('g1', [task('a', 'docs', [], { state: 'running' }), task('b', 'docs')]));
    expect(runningTasks(s).map((r) => r.task.id)).toEqual(['a']);
    s = applyMadEvent(s, { type: 'task', goalId: 'g1', task: task('synthesis', 'mad', ['a', 'b'], { kind: 'synthesis', state: 'running' }) });
    expect(s.details.g1?.tasks).toHaveLength(3);
  });
});

describe('dag', () => {
  it('lays out fan-out and fan-in with MAD steps last', () => {
    const tasks = [
      task('r1', 'retriever'),
      task('r2', 'retriever'),
      task('a1', 'analyst', ['r1', 'r2']),
      task('d1', 'docs', ['a1']),
      task('synthesis', 'mad', ['r1', 'r2', 'a1', 'd1'], { kind: 'synthesis' }),
      task('verification', 'verifier', [], { kind: 'verification' }),
    ];
    const ls = levels(tasks);
    expect(ls.map((l) => l.tasks.map((t) => t.id))).toEqual([['r1', 'r2'], ['a1'], ['d1'], ['synthesis'], ['verification']]);
    expect(progress(tasks)).toEqual({ total: 4, done: 0, failed: 0, running: 0 });
  });
});
