<script lang="ts">
  import { formatTokens, formatUsd } from '../../../lib/format';
  import { t } from '../../../lib/i18n.svelte';
  import type { Locale } from '../../../services/types';
  import { progress } from '../model/dag';
  import { ACTIVE_GOAL_STATES, type Goal } from '../model/types';
  import type { GoalTab, MadViewModel } from '../viewmodel/MadViewModel.svelte';
  import AnswerView from './AnswerView.svelte';
  import ArtifactsView from './ArtifactsView.svelte';
  import AuditView from './AuditView.svelte';
  import PlanView from './PlanView.svelte';
  import Prompts from './Prompts.svelte';
  import SourcesView from './SourcesView.svelte';

  interface Props {
    vm: MadViewModel;
    goal: Goal;
    locale: Locale;
  }

  let { vm, goal, locale }: Props = $props();

  const active = $derived(ACTIVE_GOAL_STATES.includes(goal.state));
  const p = $derived(progress(goal.tasks));
  const spentRatio = $derived(goal.budgetUsd > 0 ? Math.min(1, goal.spentUsd / goal.budgetUsd) : 0);
  const approvals = $derived(vm.approvals.filter((a) => a.goalId === goal.id));
  const questions = $derived(vm.questions.filter((q) => q.goalId === goal.id));
  const tabs: GoalTab[] = ['plan', 'answer', 'sources', 'artifacts', 'audit'];
  const count = (tab: GoalTab) =>
    tab === 'sources' ? goal.evidence.length : tab === 'artifacts' ? goal.artifacts.length : null;
  const stateTone = $derived(
    goal.state === 'done' ? 'ok' : goal.state === 'failed' ? 'error' : goal.state === 'paused' || goal.state === 'proposed' ? 'warn' : 'info',
  );
</script>

<article class="goal">
  <header>
    <div class="head">
      <h1>{goal.title}</h1>
      <div class="actions">
        {#if goal.state === 'proposed'}
          <button type="button" class="btn primary" onclick={() => vm.execute()}>{t('mad.execute')}</button>
        {/if}
        {#if active || goal.state === 'proposed'}
          <button type="button" class="btn danger" onclick={() => vm.cancelGoal()}>{t('mad.cancel')}</button>
        {:else}
          <button type="button" class="btn ghost" onclick={() => vm.compose(goal.text)}>{t('mad.again')}</button>
          <button type="button" class="btn ghost danger" onclick={() => vm.deleteGoal(goal.id)}>{t('common.delete')}</button>
        {/if}
      </div>
    </div>
    <div class="stats">
      <span class="badge {stateTone}">{t(`goalState.${goal.state}`)}</span>
      {#if p.total}<span>{t('mad.progress', { done: p.done, total: p.total })}</span>{/if}
      {#if p.running}<span class="muted">· {t('mad.runningN', { n: p.running })}</span>{/if}
      <span class="muted">· {t(`autonomy.${goal.autonomy}`)}</span>
      <span class="spacer"></span>
      <span class="cost" title={t('mad.costHint')}>
        {formatUsd(goal.spentUsd, locale)} / {formatUsd(goal.budgetUsd, locale)}
        <span class="meter"><span style:width="{spentRatio * 100}%" class:hot={spentRatio > 0.8}></span></span>
        <span class="muted">{formatTokens(goal.usage)} tok</span>
      </span>
    </div>
    {#if goal.planSummary}<p class="summary muted">{goal.planSummary}</p>{/if}
    {#if goal.error}<p class="err">{goal.error}</p>{/if}
  </header>

  <Prompts {vm} {approvals} {questions} {locale} />

  <div class="tabs" role="tablist">
    {#each tabs as tab (tab)}
      <button type="button" role="tab" aria-selected={vm.tab === tab} class:active={vm.tab === tab} onclick={() => vm.setTab(tab)}>
        {t(`mad.tab.${tab}`)}
        {#if count(tab)}<span class="badge">{count(tab)}</span>{/if}
      </button>
    {/each}
  </div>

  <div class="content">
    {#if vm.tab === 'plan'}
      <PlanView {vm} {goal} {locale} />
    {:else if vm.tab === 'answer'}
      <AnswerView {vm} {goal} />
    {:else if vm.tab === 'sources'}
      <SourcesView {vm} {goal} />
    {:else if vm.tab === 'artifacts'}
      <ArtifactsView {vm} {goal} {locale} />
    {:else}
      <AuditView {vm} {locale} />
    {/if}
  </div>
</article>

<style>
  .goal {
    display: flex;
    flex-direction: column;
    gap: 0.8rem;
    max-width: 1200px;
    margin: 0 auto;
  }
  .head {
    display: flex;
    gap: 1rem;
    align-items: flex-start;
    justify-content: space-between;
  }
  h1 {
    margin: 0;
    font-size: 1.25rem;
  }
  .actions {
    display: flex;
    gap: 0.4rem;
    flex: none;
  }
  .stats {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    flex-wrap: wrap;
    margin-top: 0.4rem;
    font-size: 0.88rem;
  }
  .spacer {
    flex: 1;
  }
  .cost {
    display: inline-flex;
    gap: 0.45rem;
    align-items: center;
  }
  .meter {
    width: 90px;
    height: 6px;
    border-radius: 999px;
    background: var(--surface-3);
    overflow: hidden;
  }
  .meter span {
    display: block;
    height: 100%;
    background: var(--ok);
  }
  .meter span.hot {
    background: var(--warn);
  }
  .summary {
    margin: 0.4rem 0 0;
  }
  .err {
    color: var(--error);
    margin: 0.4rem 0 0;
  }
  .tabs {
    display: flex;
    gap: 0.2rem;
    border-bottom: 1px solid var(--border);
    overflow-x: auto;
  }
  .tabs button {
    border: none;
    background: none;
    padding: 0.45rem 0.8rem;
    cursor: pointer;
    color: var(--text-dim);
    border-bottom: 2px solid transparent;
    margin-bottom: -1px;
    display: inline-flex;
    gap: 0.35rem;
    align-items: center;
  }
  .tabs button.active {
    color: var(--text);
    border-bottom-color: var(--accent);
    font-weight: 600;
  }
</style>
