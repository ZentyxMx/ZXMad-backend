// Layout of the plan graph in levels: a task sits one level after its deepest dependency.
// MAD's own steps (synthesis, verification) come last.

import type { Task } from './types';

export interface Level {
  index: number;
  tasks: Task[];
}

export function levels(tasks: Task[]): Level[] {
  const byId = new Map(tasks.map((t) => [t.id, t]));
  const depth = new Map<string, number>();
  const visiting = new Set<string>();
  const depthOf = (t: Task): number => {
    const known = depth.get(t.id);
    if (known !== undefined) return known;
    if (visiting.has(t.id)) return 0; // Defensive: plans are validated, cycles never reach here.
    visiting.add(t.id);
    let d = 0;
    for (const dep of t.dependsOn) {
      const parent = byId.get(dep);
      if (parent && parent.kind === 'planned') d = Math.max(d, depthOf(parent) + 1);
    }
    visiting.delete(t.id);
    depth.set(t.id, d);
    return d;
  };
  const planned = tasks.filter((t) => t.kind === 'planned');
  let max = -1;
  for (const t of planned) max = Math.max(max, depthOf(t));
  const out: Level[] = [];
  for (let i = 0; i <= max; i++) out.push({ index: i, tasks: planned.filter((t) => depth.get(t.id) === i) });
  const synthesis = tasks.filter((t) => t.kind === 'synthesis');
  const verification = tasks.filter((t) => t.kind === 'verification');
  if (synthesis.length) out.push({ index: out.length, tasks: synthesis });
  if (verification.length) out.push({ index: out.length, tasks: verification });
  return out;
}

export interface Progress {
  done: number;
  total: number;
  failed: number;
  running: number;
}

export function progress(tasks: Task[]): Progress {
  const planned = tasks.filter((t) => t.kind === 'planned');
  return {
    total: planned.length,
    done: planned.filter((t) => t.state === 'done').length,
    failed: planned.filter((t) => t.state === 'failed').length,
    running: planned.filter((t) => t.state === 'running' || t.state === 'waitingUser').length,
  };
}

export function duration(t: Task, now: number): number | null {
  if (t.startedAt === null) return null;
  return (t.endedAt ?? now) - t.startedAt;
}
