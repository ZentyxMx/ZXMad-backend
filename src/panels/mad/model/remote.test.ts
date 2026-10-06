import { describe, expect, it } from 'vitest';
import { task } from './fixtures';
import {
  parseAgent,
  parseApproval,
  parseAudit,
  parseCollection,
  parseGoal,
  parseGoalSummary,
  parseHit,
  parseList,
  parseMadEvent,
  parseTask,
} from './parse';
import { applyMadEvent, emptyMadState } from './reducer';
import fixture from './server-fixture.json';

// Data as the MAD server (`server/`) sends it.
describe('MAD server data', () => {
  it('parses token-budget approvals', () => {
    const a = parseApproval({
      id: 'ap-1',
      goalId: 'g-1',
      taskId: null,
      kind: 'tokens',
      spentTokens: 210,
      budgetTokens: 200,
      proposedTokens: 50_210,
      daily: false,
      createdAt: 1,
    });
    expect(a).toMatchObject({ kind: 'tokens', proposedTokens: 50_210, daily: false });
    expect(parseApproval({ id: 'ap-1', goalId: 'g-1', kind: 'tokens' })).toBeNull();
    expect(parseApproval({ id: 'ap-1', goalId: 'g-1', kind: 'budget', proposedUsd: 4 })).toMatchObject({ kind: 'budget' });
  });

  it('accepts tasks served by the local pool and guard audit entries', () => {
    expect(parseTask({ ...task('c1', 'code'), provider: 'local' })?.provider).toBe('local');
    expect(parseTask({ ...task('c1', 'code'), provider: 'acme' })?.provider).toBeNull();
  });

  it('tracks the server connection', () => {
    const e = parseMadEvent({ type: 'remote', state: 'connected', url: 'https://mad.example.com', who: 'Ana · Finanzas' });
    expect(e).toEqual({ type: 'remote', state: 'connected', url: 'https://mad.example.com', who: 'Ana · Finanzas' });
    expect(parseMadEvent({ type: 'remote', state: 'hacked' })).toBeNull();
    const s = applyMadEvent(emptyMadState(), e!);
    expect(s.remote).toEqual({ state: 'connected', url: 'https://mad.example.com', who: 'Ana · Finanzas' });
    expect(emptyMadState().remote.state).toBe('off');
  });
});

// Recorded from the real server by `server/tests/capture_fixture.py`: if the server's shapes
// drift, these fail.
describe('MAD server contract', () => {
  it('every recorded payload passes the parsers', () => {
    expect(parseGoal(fixture.goal)).not.toBeNull();
    expect(parseGoal(fixture.goal)?.tasks.filter((t) => t.kind === 'planned')).toHaveLength(3);
    expect(parseList(fixture.goals, parseGoalSummary)).toHaveLength(fixture.goals.length);
    expect(parseList(fixture.agents, parseAgent)).toHaveLength(fixture.agents.length);
    expect(parseList(fixture.audit, parseAudit)).toHaveLength(fixture.audit.length);
    expect(parseList(fixture.kb, parseCollection)).toHaveLength(1);
    expect(parseList(fixture.hits, parseHit).length).toBeGreaterThan(0);
    expect(parseApproval(fixture.tokensApproval)?.kind).toBe('tokens');
    const rejected = fixture.events.filter((e) => parseMadEvent(e) === null);
    expect(rejected).toEqual([]);
    let s = emptyMadState();
    for (const e of fixture.events) s = applyMadEvent(s, parseMadEvent(e)!);
    expect(s.goals[0]?.state).toBe('done');
  });
});
