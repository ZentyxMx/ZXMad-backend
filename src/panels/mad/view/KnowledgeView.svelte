<script lang="ts">
  import { formatTime } from '../../../lib/format';
  import { t } from '../../../lib/i18n.svelte';
  import type { Locale } from '../../../services/types';
  import type { MadViewModel } from '../viewmodel/MadViewModel.svelte';

  interface Props {
    vm: MadViewModel;
    locale: Locale;
  }

  let { vm, locale }: Props = $props();
  const busyPhases = ['scanning', 'chunking', 'embedding', 'saving'];
</script>

<div class="kb">
  <header>
    <div>
      <h1>{t('kb.title')}</h1>
      <p class="muted">{t('kb.hint')}</p>
    </div>
    <button type="button" class="btn" disabled={vm.reindexing} onclick={() => vm.reindex()}>
      {vm.reindexing ? t('kb.reindexing') : t('kb.reindex')}
    </button>
  </header>

  {#if vm.state.collections.length === 0}
    <p class="muted">{t('kb.empty')}</p>
  {/if}
  <ul class="collections">
    {#each vm.state.collections as c (c.id)}
      <li class="card">
        <div class="top">
          <strong>{c.name}</strong>
          <span class="badge">{t(`kb.kind.${c.kind}`)}</span>
          <span class="badge {c.semantic ? 'info' : ''}">{c.semantic ? t('kb.semantic') : t('kb.lexical')}</span>
          {#if c.truncated}<span class="badge warn">{t('kb.truncated')}</span>{/if}
        </div>
        {#if c.root}<div class="mono muted path">{c.root}</div>{/if}
        <div class="muted small">
          {t('kb.stats', { files: c.files, chunks: c.chunks })}
          {#if c.skipped}· {t('kb.skipped', { n: c.skipped })}{/if}
          {#if c.updatedAt}· {formatTime(c.updatedAt, locale)}{/if}
        </div>
        {#if c.progress && busyPhases.includes(c.progress.phase)}
          <div class="progress">
            <span>{t(`kb.phase.${c.progress.phase}`)}</span>
            {#if c.progress.total}
              <span class="meter"><span style:width="{(c.progress.done / c.progress.total) * 100}%"></span></span>
              <span class="muted small">{c.progress.done}/{c.progress.total}</span>
            {/if}
          </div>
        {:else if c.progress?.phase === 'error'}
          <p class="err small">{c.progress.message}</p>
        {/if}
      </li>
    {/each}
  </ul>

  <section class="card search">
    <h2>{t('kb.testSearch')}</h2>
    <form onsubmit={(e) => { e.preventDefault(); void vm.searchKb(); }}>
      <input type="text" bind:value={vm.kbQuery} placeholder={t('kb.searchPlaceholder')} aria-label={t('kb.searchPlaceholder')} />
      <button type="submit" class="btn primary" disabled={vm.kbSearching || !vm.kbQuery.trim()}>{t('kb.search')}</button>
    </form>
    <ol class="results">
      {#each vm.kbResults as h, i (i)}
        <li>
          <div class="top">
            <span class="mono">{h.source}:{h.startLine}-{h.endLine}</span>
            <span class="muted small">{h.collectionName} · {h.score.toFixed(4)}</span>
            {#if h.lexical}<span class="badge">BM25</span>{/if}
            {#if h.semantic}<span class="badge info">{t('kb.semantic')}</span>{/if}
          </div>
          {#if h.heading}<div class="muted small">{h.heading}</div>{/if}
          <pre class="excerpt">{h.text}</pre>
        </li>
      {/each}
    </ol>
  </section>
</div>

<style>
  .kb {
    max-width: 1000px;
    margin: 0 auto;
    display: flex;
    flex-direction: column;
    gap: 0.8rem;
  }
  header {
    display: flex;
    justify-content: space-between;
    gap: 1rem;
    align-items: flex-start;
  }
  h1 {
    margin: 0;
    font-size: 1.25rem;
  }
  h2 {
    margin: 0 0 0.5rem;
    font-size: 1rem;
  }
  p {
    margin: 0.2rem 0 0;
  }
  .collections {
    list-style: none;
    padding: 0;
    margin: 0;
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
    gap: 0.6rem;
  }
  .collections li {
    padding: 0.7rem 0.8rem;
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
    box-shadow: none;
  }
  .top {
    display: flex;
    gap: 0.4rem;
    align-items: center;
    flex-wrap: wrap;
  }
  .path {
    font-size: 0.75rem;
    word-break: break-all;
  }
  .small {
    font-size: 0.8rem;
  }
  .progress {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    font-size: 0.85rem;
  }
  .meter {
    flex: 1;
    height: 6px;
    border-radius: 999px;
    background: var(--surface-3);
    overflow: hidden;
  }
  .meter span {
    display: block;
    height: 100%;
    background: var(--accent);
  }
  .err {
    color: var(--error);
  }
  .search {
    padding: 0.8rem 1rem;
  }
  form {
    display: flex;
    gap: 0.5rem;
  }
  form input {
    flex: 1;
  }
  .results {
    list-style: none;
    padding: 0;
    margin: 0.6rem 0 0;
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
  }
  .excerpt {
    margin: 0.3rem 0 0;
    white-space: pre-wrap;
    word-break: break-word;
    font-family: var(--mono);
    font-size: 0.8rem;
    background: var(--surface-2);
    padding: 0.5rem 0.6rem;
    border-radius: var(--radius-sm);
    max-height: 180px;
    overflow: auto;
  }
</style>
