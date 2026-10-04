import { describe, expect, it } from 'vitest';
import { computeFrame, MAX_ORBITERS, PALETTES, type CharacterInput } from './frame';

const base: CharacterInput = { mood: 'idle', orbiters: [], mcpRing: false, inflow: 0 };

describe('computeFrame', () => {
  it('caps visible orbiters and counts the rest', () => {
    const orbiters = Array.from({ length: 5 }, () => ({ color: '#fff' }));
    const f = computeFrame({ ...base, orbiters }, 1000, false);
    expect(f.orbiters).toHaveLength(MAX_ORBITERS);
    expect(f.extra).toBe(2);
  });

  it('uses the mood palette and eye shape', () => {
    expect(computeFrame({ ...base, mood: 'permission' }, 0, false).palette).toBe(PALETTES.permission);
    expect(computeFrame({ ...base, mood: 'happy' }, 0, false).eyes.shape).toBe('arc');
    expect(computeFrame({ ...base, mood: 'sad' }, 0, false).eyes.shape).toBe('droop');
  });

  it('shows the MCP ring only when an agent uses MCP', () => {
    expect(computeFrame(base, 0, false).ring).toBeNull();
    expect(computeFrame({ ...base, mcpRing: true }, 0, false).ring).not.toBeNull();
  });

  it('turns inflow into particles moving toward the sphere', () => {
    const a = computeFrame({ ...base, inflow: 1 }, 1000, false);
    const b = computeFrame({ ...base, inflow: 1 }, 1100, false);
    expect(a.particles.length).toBeGreaterThan(0);
    const dist = (p: { x: number; y: number }) => Math.hypot(p.x, p.y);
    expect(dist(b.particles[0]!)).toBeLessThan(dist(a.particles[0]!));
    for (const p of a.particles) expect(dist(p)).toBeGreaterThanOrEqual(1);
  });

  it('is still when motion is reduced', () => {
    const input = { ...base, mood: 'working' as const, orbiters: [{ color: '#f00' }], inflow: 1 };
    const a = computeFrame(input, 0, true);
    const b = computeFrame(input, 5000, true);
    expect(b).toEqual(a);
    expect(a.particles).toHaveLength(0);
  });
});
