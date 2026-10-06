<script lang="ts">
  import { formatTime, formatUsd } from '../../../lib/format';
  import { t } from '../../../lib/i18n.svelte';
  import type { Locale } from '../../../services/types';
  import type { MadViewModel } from '../viewmodel/MadViewModel.svelte';
  import AgentsView from './AgentsView.svelte';
  import Composer from './Composer.svelte';
  import GoalView from './GoalView.svelte';
  import KnowledgeView from './KnowledgeView.svelte';

  interface Props {
    vm: MadViewModel;
    roots: string[];
    locale: Locale;
  }

  let { vm, roots, locale }: Props = $props();

  const remoteTone: Record<string, string> = { connected: 'ok', connecting: 'info', offline: 'warn' };

  const tone: Record<string, string> = {
    done: 'ok',
    failed: 'error',
    cancelled: '',
    proposed: 'warn',
    paused: 'warn',
  };
</script>

<div class="mad">
  <aside>
    {#if vm.onServer}
      <div class="server" title={vm.remote.url ?? ''}>
        <span class="badge {remoteTone[vm.remote.state] ?? 'error'}">{t(`remote.${vm.remote.state}`)}</span>
        {#if vm.remote.who}<span class="muted small">{vm.remote.who}</span>{/if}
      </div>
    {/if}
    <button type="button" class="btn primary wide" onclick={() => vm.compose()}>{t('mad.newGoal')}</button>
    <nav>
      <button type="button" class:active={vm.view === 'knowledge'} onclick={() => (vm.view = 'knowledge')}>
        {t('mad.knowledge')}
        {#if vm.indexing > 0}<span class="badge info">{vm.indexing}</span>{/if}
      </button>
      <button type="button" class:active={vm.view === 'agents'} onclick={() => (vm.view = 'agents')}>{t('mad.agents')}</button>
    </nav>
    <h3>{t('mad.history')}</h3>
    {#if vm.state.goals.length === 0}
      <p class="muted small">{t('mad.noHistory')}</p>
    {/if}
    <ul class="history">
      {#each vm.state.goals as g (g.id)}
        <li>
          <button
            type="button"
            class:active={vm.view === 'goal' && vm.selectedGoalId === g.id}
            onclick={() => vm.select(g.id)}
          >
            <span class="title">{g.title}</span>
            <span class="meta">
              <span class="badge {tone[g.state] ?? 'info'}">{t(`goalState.${g.state}`)}</span>
              <span class="muted">{formatTime(g.createdAt, locale)} · {formatUsd(g.spentUsd, locale)}</span>
            </span>
          </button>
        </li>
      {/each}
    </ul>
  </aside>

  <section class="main">
    {#if vm.error}
      <p class="banner">{vm.error}<button type="button" class="btn small ghost" onclick={() => (vm.error = null)}>×</button></p>
    {/if}
    {#if vm.view === 'compose'}
      <Composer {vm} {roots} />
    {:else if vm.view === 'goal' && vm.selectedGoal}
      <GoalView {vm} goal={vm.selectedGoal} {locale} />
    {:else if vm.view === 'knowledge'}
      <KnowledgeView {vm} {locale} />
    {:else if vm.view === 'agents'}
      <AgentsView {vm} />
    {:else}
      <p class="muted">{t('common.loading')}</p>
    {/if}
  </section>
</div>

<style>
  .server {
    display: flex;
    flex-direction: column;
    gap: 0.2rem;
    padding: 0.2rem 0.1rem 0.4rem;
  }
  .mad {
    display: grid;
    grid-template-columns: 260px minmax(0, 1fr);
    height: 100%;
  }
  aside {
    border-right: 1px solid var(--border);
    padding: 0.8rem;
    overflow: auto;
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
  }
  .wide {
    justify-content: center;
  }
  nav {
    display: flex;
    flex-direction: column;
  }
  nav button,
  .history button {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 0.15rem;
    width: 100%;
    text-align: left;
    border: none;
    background: none;
    border-radius: var(--radius-sm);
    padding: 0.4rem 0.55rem;
    cursor: pointer;
  }
  nav button {
    flex-direction: row;
    justify-content: space-between;
  }
  nav button.active,
  .history button.active {
    background: var(--accent-soft);
  }
  nav button:hover,
  .history button:hover {
    background: var(--surface-2);
  }
  h3 {
    margin: 0.4rem 0 0;
    font-size: 0.8rem;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--text-dim);
  }
  .history {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  .title {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    max-width: 100%;
  }
  .meta {
    display: flex;
    gap: 0.35rem;
    align-items: center;
    font-size: 0.75rem;
  }
  .small {
    font-size: 0.82rem;
  }
  .main {
    min-width: 0;
    overflow: auto;
    padding: 1rem 1.2rem;
  }
  .banner {
    display: flex;
    justify-content: space-between;
    align-items: center;
    background: var(--error-soft);
    color: var(--error);
    padding: 0.5rem 0.8rem;
    border-radius: var(--radius-sm);
    margin: 0 0 0.8rem;
  }
  @container panel (max-width: 760px) {
    .mad {
      grid-template-columns: minmax(0, 1fr);
      grid-template-rows: auto 1fr;
    }
    aside {
      border-right: none;
      border-bottom: 1px solid var(--border);
      max-height: 34vh;
    }
  }
</style>
