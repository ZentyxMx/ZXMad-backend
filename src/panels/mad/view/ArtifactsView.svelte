<script lang="ts">
  import Markdown from '../../../lib/Markdown.svelte';
  import { formatBytes, formatTime } from '../../../lib/format';
  import { t } from '../../../lib/i18n.svelte';
  import type { Locale } from '../../../services/types';
  import type { Goal } from '../model/types';
  import type { MadViewModel } from '../viewmodel/MadViewModel.svelte';

  interface Props {
    vm: MadViewModel;
    goal: Goal;
    locale: Locale;
  }

  let { vm, goal, locale }: Props = $props();
</script>

{#if goal.artifacts.length === 0}
  <p class="muted">{t('mad.noArtifacts')}</p>
{:else}
  <ul class="list">
    {#each goal.artifacts as a (a.id)}
      <li class="card" class:open={vm.preview?.artifact.id === a.id}>
        <span class="icon" aria-hidden="true">{a.kind === 'markdown' ? '📝' : '📄'}</span>
        <span class="name">{a.name}</span>
        <span class="muted small">{formatBytes(a.size)} · {formatTime(a.createdAt, locale)}</span>
        <span class="spacer"></span>
        <button type="button" class="btn small" onclick={() => vm.openArtifact(a)}>{t('mad.preview')}</button>
        <button type="button" class="btn small" onclick={() => vm.saveArtifact(a)}>{t('mad.saveAs')}</button>
        <button type="button" class="btn small ghost" onclick={() => vm.revealArtifact(a)}>{t('mad.reveal')}</button>
      </li>
    {/each}
  </ul>
{/if}

{#if vm.preview}
  <section class="preview card">
    <header>
      <strong>{vm.preview.artifact.name}</strong>
      <button type="button" class="btn small ghost" onclick={() => vm.closePreview()} aria-label={t('common.close')}>×</button>
    </header>
    {#if vm.preview.artifact.kind === 'markdown'}
      <Markdown text={vm.preview.text} onCite={(id) => vm.showEvidence(id)} onLink={(href) => vm.openUrl(href)} />
    {:else}
      <pre class="plain mono">{vm.preview.text}</pre>
    {/if}
  </section>
{/if}

<style>
  .list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }
  li {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    padding: 0.5rem 0.7rem;
    flex-wrap: wrap;
    box-shadow: none;
  }
  li.open {
    outline: 2px solid var(--accent);
  }
  .name {
    font-weight: 600;
  }
  .spacer {
    flex: 1;
  }
  .small {
    font-size: 0.8rem;
  }
  .preview {
    margin-top: 0.8rem;
    padding: 0.7rem 1rem;
    max-width: 90ch;
  }
  .preview header {
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
</style>
