<script lang="ts">
  import { t } from '../../../lib/i18n.svelte';
  import type { Goal } from '../model/types';
  import type { MadViewModel } from '../viewmodel/MadViewModel.svelte';

  interface Props {
    vm: MadViewModel;
    goal: Goal;
  }

  let { vm, goal }: Props = $props();
  const cited = $derived(new Set((goal.answer ?? '').match(/S\d+/g) ?? []));

  $effect(() => {
    const id = vm.focusEvidence;
    if (!id) return;
    document.getElementById(`ev-${id}`)?.scrollIntoView({ block: 'center' });
  });
</script>

{#if goal.evidence.length === 0}
  <p class="muted">{t('mad.noSources')}</p>
{:else}
  <p class="muted small">{t('mad.sourcesHint')}</p>
  <ol class="sources">
    {#each goal.evidence as e (e.id)}
      <li id="ev-{e.id}" class="card" class:focus={vm.focusEvidence === e.id}>
        <header>
          <span class="id">{e.id}</span>
          <span class="mono path">{e.source}:{e.startLine}-{e.endLine}</span>
          {#if cited.has(e.id)}<span class="badge info">{t('mad.cited')}</span>{/if}
          <span class="spacer"></span>
          <span class="muted small">{e.collectionName} · {t(`agents.retriever.name`)} {e.taskId}</span>
          {#if e.root}<button type="button" class="btn small" onclick={() => vm.openSource(e)}>{t('common.open')}</button>{/if}
        </header>
        {#if e.heading}<div class="heading muted">{e.heading}</div>{/if}
        <pre class="excerpt">{e.excerpt}</pre>
      </li>
    {/each}
  </ol>
{/if}

<style>
  .sources {
    list-style: none;
    padding: 0;
    margin: 0;
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
  }
  li {
    padding: 0.6rem 0.8rem;
    box-shadow: none;
  }
  li.focus {
    outline: 2px solid var(--accent);
  }
  header {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    flex-wrap: wrap;
  }
  .id {
    font-weight: 700;
    color: var(--accent);
  }
  .path {
    word-break: break-all;
  }
  .spacer {
    flex: 1;
  }
  .heading {
    font-size: 0.82rem;
    margin-top: 0.2rem;
  }
  .excerpt {
    margin: 0.4rem 0 0;
    white-space: pre-wrap;
    word-break: break-word;
    font-family: var(--mono);
    font-size: 0.8rem;
    background: var(--surface-2);
    padding: 0.5rem 0.6rem;
    border-radius: var(--radius-sm);
    max-height: 220px;
    overflow: auto;
  }
  .small {
    font-size: 0.8rem;
  }
</style>
