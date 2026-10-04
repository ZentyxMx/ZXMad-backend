<script lang="ts">
  import { t } from '../../lib/i18n.svelte';
  import type { ActivityItem } from '../model/activity';

  interface Props {
    items: ActivityItem[];
    onOpen: () => void;
  }

  let { items, onOpen }: Props = $props();
  const shown = $derived(items.slice(0, 3));
</script>

<div class="bar" role="status" aria-live="polite">
  {#if shown.length === 0}
    <span class="idle muted">{t('activity.idle')}</span>
  {:else}
    {#each shown as item (item.id)}
      <button type="button" class="item {item.tone}" onclick={onOpen}>
        <span class="pip"></span>
        <span class="text">MAD · {t(item.key, item.params)}</span>
      </button>
    {/each}
    {#if items.length > shown.length}<span class="badge">+{items.length - shown.length}</span>{/if}
  {/if}
</div>

<style>
  .bar {
    flex: 1;
    min-width: 0;
    display: flex;
    gap: 0.4rem;
    align-items: center;
    overflow: hidden;
    padding: 0.35rem 0.6rem;
    border-radius: 999px;
    background: var(--surface);
    border: 1px solid var(--border);
    min-height: 2.3rem;
  }
  .idle {
    font-size: 0.85rem;
    padding-left: 0.2rem;
  }
  .item {
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    border: none;
    border-radius: 999px;
    padding: 0.15rem 0.6rem;
    font-size: 0.82rem;
    cursor: pointer;
    background: var(--surface-2);
    min-width: 0;
  }
  .text {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .pip {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    flex: none;
    background: var(--accent);
  }
  .item.warn {
    background: var(--warn-soft);
    color: var(--warn);
  }
  .item.warn .pip {
    background: var(--warn);
    animation: pulse 1.1s ease-in-out infinite;
  }
  .item.ok .pip {
    background: var(--ok);
  }
  .item.error .pip {
    background: var(--error);
  }
  @keyframes pulse {
    50% {
      opacity: 0.35;
    }
  }
</style>
