<script lang="ts">
  interface Props {
    color: string;
    size?: number;
    active?: boolean;
    label?: string;
  }
  let { color, size = 14, active = false, label }: Props = $props();
</script>

<span
  class="orb"
  class:active
  style:--c={color}
  style:width="{size}px"
  style:height="{size}px"
  role={label ? 'img' : undefined}
  aria-label={label}
  title={label}
></span>

<style>
  .orb {
    display: inline-block;
    flex: none;
    border-radius: 50%;
    background: radial-gradient(circle at 35% 30%, #fff 0%, var(--c) 45%, color-mix(in srgb, var(--c) 70%, #000) 100%);
    box-shadow: 0 0 0 1px color-mix(in srgb, var(--c) 40%, transparent);
  }
  .active {
    animation: glow 1.4s ease-in-out infinite;
  }
  @keyframes glow {
    50% {
      box-shadow: 0 0 0 4px color-mix(in srgb, var(--c) 25%, transparent);
    }
  }
</style>
