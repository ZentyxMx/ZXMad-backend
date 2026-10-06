<script lang="ts">
  // Approval and question cards. Text is rendered as plain text; buttons never take focus
  // automatically.
  import { formatInt, formatUsd } from '../../../lib/format';
  import { t } from '../../../lib/i18n.svelte';
  import type { Locale } from '../../../services/types';
  import type { ApprovalView, QuestionView } from '../model/types';
  import type { MadViewModel } from '../viewmodel/MadViewModel.svelte';

  interface Props {
    vm: MadViewModel;
    approvals: ApprovalView[];
    questions: QuestionView[];
    locale: Locale;
  }

  let { vm, approvals, questions, locale }: Props = $props();

  function onKey(e: KeyboardEvent, id: string) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      void vm.reply(id);
    }
  }
</script>

{#each approvals as a (a.id)}
  <div class="card prompt warn" role="alert">
    <strong>{t(a.daily ? 'approval.dailyTitle' : 'approval.budgetTitle')}</strong>
    <p class="plain">
      {#if a.kind === 'tokens'}
        {t(a.daily ? 'approval.tokensDailyBody' : 'approval.tokensBody', {
          spent: formatInt(a.spentTokens, locale),
          budget: formatInt(a.budgetTokens, locale),
          proposed: formatInt(a.proposedTokens, locale),
        })}
      {:else}
        {t('approval.budgetBody', {
          spent: formatUsd(a.spentUsd, locale),
          budget: formatUsd(a.budgetUsd, locale),
          proposed: formatUsd(a.proposedUsd, locale),
        })}
      {/if}
    </p>
    <div class="row">
      <button type="button" class="btn" onclick={() => vm.approve(a.id, false)}>{t('approval.deny')}</button>
      <button type="button" class="btn primary" onclick={() => vm.approve(a.id, true)}>{t(a.daily ? 'approval.allowDaily' : 'approval.allowBudget')}</button>
    </div>
  </div>
{/each}

{#each questions as q (q.id)}
  <div class="card prompt ask" role="alert">
    <strong>{t('question.title', { agent: t(`agents.${vm.selectedGoal?.tasks.find((x) => x.id === q.taskId)?.agent ?? 'mad'}.name`) })}</strong>
    <p class="plain">{q.text}</p>
    <div class="row">
      <input
        type="text"
        placeholder={t('question.placeholder')}
        bind:value={vm.replies[q.id]}
        onkeydown={(e) => onKey(e, q.id)}
        aria-label={t('question.placeholder')}
      />
      <button type="button" class="btn primary" disabled={!vm.replies[q.id]?.trim()} onclick={() => vm.reply(q.id)}>{t('question.send')}</button>
    </div>
  </div>
{/each}

<style>
  .prompt {
    padding: 0.8rem 1rem;
    display: flex;
    flex-direction: column;
    gap: 0.4rem;
  }
  .prompt.warn {
    background: linear-gradient(135deg, var(--warn-soft), var(--surface) 70%);
    border-color: var(--warn);
  }
  .prompt.ask {
    background: linear-gradient(135deg, var(--accent-soft), var(--surface) 70%);
    border-color: var(--accent);
  }
  p {
    margin: 0;
  }
  .row {
    display: flex;
    gap: 0.5rem;
    justify-content: flex-end;
  }
  .row input {
    flex: 1;
  }
</style>
