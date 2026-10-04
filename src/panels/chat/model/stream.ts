// How much "data" is flowing into MADI right now (0..1): streamed text and finished
// artifacts bump it, time decays it. Drives the dots that fly toward the sphere.

export interface Inflow {
  level: number;
  at: number;
}

const HALF_LIFE_MS = 700;

export function decayed(inflow: Inflow, now: number): number {
  const dt = Math.max(0, now - inflow.at);
  return inflow.level * Math.pow(0.5, dt / HALF_LIFE_MS);
}

/** Adds `amount` (characters, or 200 for an artifact) to the flow. */
export function bump(inflow: Inflow, amount: number, now: number): Inflow {
  const level = Math.min(1, decayed(inflow, now) + Math.min(1, amount / 120));
  return { level, at: now };
}
