// MADI's sphere as a pure function of state and time. Units are sphere radii, origin at the
// sphere's center; the view scales and draws. Deterministic for a given (input, t).

export type Mood = 'idle' | 'thinking' | 'working' | 'permission' | 'happy' | 'sad';
export const MOODS: readonly Mood[] = ['idle', 'thinking', 'working', 'permission', 'happy', 'sad'];

export interface Palette {
  core: string;
  mid: string;
  edge: string;
  glow: string;
}

export const PALETTES: Record<Mood, Palette> = {
  idle: { core: '#d9f1ff', mid: '#6fb3ff', edge: '#2f6fd6', glow: 'rgba(80, 150, 255, 0.35)' },
  thinking: { core: '#efe4ff', mid: '#a98bff', edge: '#5b3fd1', glow: 'rgba(150, 110, 255, 0.38)' },
  working: { core: '#dcfffb', mid: '#45d6c7', edge: '#11867c', glow: 'rgba(40, 210, 190, 0.38)' },
  permission: { core: '#fff3d6', mid: '#ffbf47', edge: '#c77800', glow: 'rgba(255, 180, 60, 0.45)' },
  happy: { core: '#e8ffe0', mid: '#7ddc5c', edge: '#2f9a1c', glow: 'rgba(120, 220, 90, 0.4)' },
  sad: { core: '#e6ebf2', mid: '#8b9bb4', edge: '#4c5a72', glow: 'rgba(120, 135, 160, 0.3)' },
};

export interface Orbiter {
  /** Agent color (CSS). */
  color: string;
}

export interface CharacterInput {
  mood: Mood;
  /** Active sub-agents; at most three are drawn, the rest become a counter. */
  orbiters: Orbiter[];
  /** An agent is using MCP right now. */
  mcpRing: boolean;
  /** 0..1 intensity of data flowing into MADI (streamed text, finished artifacts). */
  inflow: number;
}

export interface FrameOrbiter {
  x: number;
  y: number;
  r: number;
  color: string;
  /** Behind the sphere (drawn first, dimmer). */
  back: boolean;
}

export interface Particle {
  x: number;
  y: number;
  r: number;
  alpha: number;
}

export interface Frame {
  palette: Palette;
  scale: number;
  glow: number;
  eyes: { open: number; dy: number; shape: 'dot' | 'arc' | 'droop' };
  orbiters: FrameOrbiter[];
  extra: number;
  ring: { rotation: number; alpha: number } | null;
  particles: Particle[];
}

export const MAX_ORBITERS = 3;
const ORBIT_RX = 1.6;
const ORBIT_RY = 0.5;
const GOLDEN = 2.399963229728653;

const MOTION: Record<Mood, { speed: number; amp: number; glow: number }> = {
  idle: { speed: 0.0012, amp: 0.02, glow: 0.55 },
  thinking: { speed: 0.0018, amp: 0.035, glow: 0.7 },
  working: { speed: 0.0042, amp: 0.025, glow: 0.8 },
  permission: { speed: 0.006, amp: 0.04, glow: 0.95 },
  happy: { speed: 0.003, amp: 0.05, glow: 0.85 },
  sad: { speed: 0.0008, amp: 0.012, glow: 0.35 },
};

function blink(t: number): number {
  const period = 4200;
  const phase = t % period;
  return phase < 130 ? Math.abs(phase - 65) / 65 : 1;
}

export function computeFrame(input: CharacterInput, t: number, reduceMotion: boolean): Frame {
  const time = reduceMotion ? 0 : t;
  const motion = MOTION[input.mood];
  const scale = 1 + motion.amp * Math.sin(time * motion.speed);

  const visible = Math.min(MAX_ORBITERS, input.orbiters.length);
  const orbiters: FrameOrbiter[] = input.orbiters.slice(0, visible).map((o, i) => {
    const angle = time * 0.0011 + (i * 2 * Math.PI) / Math.max(visible, 1);
    const y = Math.sin(angle) * ORBIT_RY;
    return {
      x: Math.cos(angle) * ORBIT_RX,
      y,
      r: 0.17,
      color: o.color,
      back: Math.sin(angle) < 0,
    };
  });

  const inflow = Math.max(0, Math.min(1, input.inflow));
  const count = reduceMotion ? 0 : Math.round(inflow * 14);
  const particles: Particle[] = [];
  for (let i = 0; i < count; i++) {
    const phase = (time * 0.0007 + i / count) % 1;
    const theta = i * GOLDEN;
    const dist = 1.05 + 1.9 * (1 - phase);
    particles.push({
      x: Math.cos(theta) * dist,
      y: Math.sin(theta) * dist,
      r: 0.035 + 0.03 * phase,
      alpha: Math.min(1, phase * 1.4),
    });
  }

  const shape = input.mood === 'happy' ? 'arc' : input.mood === 'sad' ? 'droop' : 'dot';
  return {
    palette: PALETTES[input.mood],
    scale,
    glow: motion.glow,
    eyes: {
      open: reduceMotion ? 1 : blink(t),
      dy: input.mood === 'sad' ? 0.08 : input.mood === 'thinking' ? -0.06 : 0,
      shape,
    },
    orbiters,
    extra: Math.max(0, input.orbiters.length - visible),
    ring: input.mcpRing ? { rotation: time * 0.0009, alpha: 0.75 } : null,
    particles,
  };
}
