<script lang="ts">
  import { computeFrame, type CharacterInput, type Frame } from '../model/frame';

  interface Props {
    input: CharacterInput;
    size?: number;
    label?: string;
  }

  let { input, size = 120, label = 'MADI' }: Props = $props();

  let canvas: HTMLCanvasElement | undefined = $state();
  const reduceMotion =
    typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;

  function draw(ctx: CanvasRenderingContext2D, f: Frame, px: number) {
    const c = px / 2;
    const unit = px / 5.2;
    ctx.clearRect(0, 0, px, px);
    const at = (x: number, y: number) => [c + x * unit, c + y * unit] as const;

    // Back orbiters.
    for (const o of f.orbiters.filter((o) => o.back)) dot(ctx, ...at(o.x, o.y), o.r * unit, o.color, 0.55);

    // Glow.
    const r = unit * f.scale;
    const glow = ctx.createRadialGradient(c, c, r * 0.6, c, c, r * 1.9);
    glow.addColorStop(0, f.palette.glow);
    glow.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.globalAlpha = f.glow;
    ctx.fillStyle = glow;
    ctx.beginPath();
    ctx.arc(c, c, r * 1.9, 0, Math.PI * 2);
    ctx.fill();
    ctx.globalAlpha = 1;

    // Inflow particles.
    for (const p of f.particles) dot(ctx, ...at(p.x, p.y), p.r * unit, f.palette.mid, p.alpha);

    // Sphere.
    const body = ctx.createRadialGradient(c - r * 0.35, c - r * 0.4, r * 0.1, c, c, r);
    body.addColorStop(0, f.palette.core);
    body.addColorStop(0.55, f.palette.mid);
    body.addColorStop(1, f.palette.edge);
    ctx.fillStyle = body;
    ctx.beginPath();
    ctx.arc(c, c, r, 0, Math.PI * 2);
    ctx.fill();

    // Eyes.
    const ey = c + (f.eyes.dy - 0.08) * unit;
    ctx.fillStyle = 'rgba(10, 20, 40, 0.85)';
    ctx.strokeStyle = 'rgba(10, 20, 40, 0.85)';
    ctx.lineWidth = Math.max(1.5, unit * 0.06);
    ctx.lineCap = 'round';
    for (const dx of [-0.3, 0.3]) {
      const ex = c + dx * unit;
      if (f.eyes.shape === 'arc') {
        ctx.beginPath();
        ctx.arc(ex, ey + unit * 0.05, unit * 0.1, Math.PI * 1.1, Math.PI * 1.9);
        ctx.stroke();
      } else {
        ctx.beginPath();
        ctx.ellipse(ex, ey, unit * 0.075, unit * 0.11 * Math.max(0.1, f.eyes.open), 0, 0, Math.PI * 2);
        ctx.fill();
        if (f.eyes.shape === 'droop') {
          ctx.beginPath();
          ctx.moveTo(ex - unit * 0.12, ey - unit * 0.16 + (dx < 0 ? unit * 0.05 : 0));
          ctx.lineTo(ex + unit * 0.12, ey - unit * 0.16 + (dx < 0 ? 0 : unit * 0.05));
          ctx.stroke();
        }
      }
    }

    // MCP ring.
    if (f.ring) {
      ctx.save();
      ctx.translate(c, c);
      ctx.rotate(f.ring.rotation);
      ctx.globalAlpha = f.ring.alpha;
      ctx.strokeStyle = f.palette.edge;
      ctx.setLineDash([unit * 0.18, unit * 0.12]);
      ctx.lineWidth = Math.max(1, unit * 0.05);
      ctx.beginPath();
      ctx.ellipse(0, 0, r * 1.3, r * 1.3, 0, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }

    // Front orbiters.
    for (const o of f.orbiters.filter((o) => !o.back)) dot(ctx, ...at(o.x, o.y), o.r * unit, o.color, 1);
  }

  function dot(ctx: CanvasRenderingContext2D, x: number, y: number, r: number, color: string, alpha: number) {
    ctx.globalAlpha = alpha;
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fill();
    ctx.globalAlpha = 1;
  }

  $effect(() => {
    const el = canvas;
    if (!el) return;
    const ctx = el.getContext('2d');
    if (!ctx) return;
    const dpr = window.devicePixelRatio || 1;
    const px = Math.round(size * dpr);
    el.width = px;
    el.height = px;
    if (reduceMotion) {
      // Static frame, redrawn whenever the input changes (read here, so it is tracked).
      draw(ctx, computeFrame(input, 0, true), px);
      return;
    }
    let frameId = 0;
    const render = (t: number) => {
      draw(ctx, computeFrame(input, t, false), px);
      frameId = requestAnimationFrame(render);
    };
    frameId = requestAnimationFrame(render);
    return () => cancelAnimationFrame(frameId);
  });

  const extra = $derived(computeFrame(input, 0, true).extra);
</script>

<div class="madi" style:width="{size}px" style:height="{size}px" role="img" aria-label={label}>
  <canvas bind:this={canvas} style:width="{size}px" style:height="{size}px"></canvas>
  {#if extra > 0}
    <span class="extra">+{extra}</span>
  {/if}
</div>

<style>
  .madi {
    position: relative;
    flex: none;
  }
  canvas {
    display: block;
  }
  .extra {
    position: absolute;
    right: 4%;
    bottom: 8%;
    font-size: 0.7rem;
    font-weight: 600;
    padding: 0 0.35rem;
    border-radius: 999px;
    background: var(--surface-2);
    color: var(--text);
    border: 1px solid var(--border);
  }
</style>
