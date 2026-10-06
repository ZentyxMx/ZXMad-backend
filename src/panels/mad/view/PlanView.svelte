<script lang="ts">
  import Markdown from '../../../lib/Markdown.svelte';
  import { formatDuration, formatTokens, formatUsd } from '../../../lib/format';
  import { t } from '../../../lib/i18n.svelte';
  import { PROVIDER_LABELS } from '../../../lib/catalog';
  import type { Locale } from '../../../services/types';
  import { duration, levels } from '../model/dag';
  import type { Goal, Task } from '../model/types';
  import type { MadViewModel } from '../viewmodel/MadViewModel.svelte';
  import AgentOrb from './AgentOrb.svelte';

  interface Props {
    vm: MadViewModel;
    goal: Goal;
    locale: Locale;
  }

  let { vm, goal, locale }: Props = $props();
  let now = $state(Date.now());
  $effect(() => {
    const id = setInterval(() => (now = Date.now()), 1000);
    return () => clearInterval(id);
  });

  const columns = $derived(levels(goal.tasks));
  const selected = $derived(vm.selectedTask);
  const doneStates = ['done', 'failed', 'cancelled'];
  const tone: Record<string, string> = { done: 'ok', failed: 'error', running: 'info', waitingUser: 'warn', waitingApproval: 'warn' };
  const canRetry = $derived(['done', 'failed', 'cancelled'].includes(goal.state));

  function stage(i: number, tasks: Task[]): string {
    const kind = tasks[0]?.kind;
    if (kind === 'synthesis') return t('mad.stage.synthesis');
    if (kind === 'verification') return t('mad.stage.verification');
    if (i === 0) return tasks.length > 1 ? t('mad.stage.parallel', { n: tasks.length }) : t('mad.stage.first');
    return t('mad.stage.then');
  }
</script>

{#if goal.state === 'planning' && goal.tasks.length === 0}
  <div class="planning card">
    <AgentOrb color={vm.agentColor('mad')} size={22} active />
    <div>
      <strong>{t('mad.planning')}</strong>
      <p class="muted">{t('mad.planningHint')}</p>
    </div>
  </div>
{:else}
  <div class="graph" role="list">
    {#each columns as col, i (col.index)}
      <div class="column" role="listitem">
        <span class="stage">{stage(i, col.tasks)}</span>
        {#each col.tasks as task (task.id)}
          <button
            type="button"
            class="task card {task.state}"
            class:selected={selected?.id === task.id}
            onclick={() => vm.selectTask(task.id)}
            aria-pressed={selected?.id === task.id}
          >
            <span class="top">
              <AgentOrb color={vm.agentColor(task.agent)} active={task.state === 'running'} label={t(`agents.${task.agent}.name`)} />
              <span class="agent">{t(`agents.${task.agent}.name`)}</span>
              <span class="badge {tone[task.state] ?? ''}">{t(`taskState.${task.state}`)}</span>
            </span>
            <span class="ttl">{task.title}</span>
            {#if task.dependsOn.length && task.kind === 'planned'}
              <span class="deps muted">← {task.dependsOn.join(', ')}</span>
            {/if}
            <span class="foot muted">
              {#if task.provider}{task.provider === 'local' ? t('mad.localPool') : PROVIDER_LABELS[task.provider]}{/if}
              {#if duration(task, now) !== null}· {formatDuration(duration(task, now) ?? 0)}{/if}
              {#if task.costUsd > 0}· {formatUsd(task.costUsd, locale)}{/if}
              {#if task.evidence.length}· {t('mad.sourcesN', { n: task.evidence.length })}{/if}
              {#if task.attempts > 1}· {t('mad.attempt', { n: task.attempts })}{/if}
            </span>
          </button>
        {/each}
      </div>
    {/each}
  </div>

  {#if selected}
    <section class="detail card">
      <header>
        <AgentOrb color={vm.agentColor(selected.agent)} size={18} active={selected.state === 'running'} />
        <h2>{selected.title}</h2>
        <span class="spacer"></span>
        {#if !doneStates.includes(selected.state) && selected.kind === 'planned'}
          <button type="button" class="btn small danger" onclick={() => vm.cancelTask(selected.id)}>{t('mad.cancelTask')}</button>
        {/if}
        {#if canRetry && (selected.state === 'failed' || selected.state === 'cancelled') && selected.kind === 'planned'}
          <button type="button" class="btn small primary" onclick={() => vm.retryTask(selected.id)}>{t('mad.retry')}</button>
        {/if}
        <button type="button" class="btn small ghost" onclick={() => vm.selectTask(null)} aria-label={t('common.close')}>×</button>
      </header>
      <p class="meta muted">
        {t(`agents.${selected.agent}.name`)}
        {#if selected.model}· {selected.model}{/if}
        · {formatTokens(selected.usage)} tok · {formatUsd(selected.costUsd, locale)}
      </p>
      {#if selected.instructions}
        <h3>{t('mad.instructions')}</h3>
        <p class="plain">{selected.instructions}</p>
      {/if}
      {#if selected.error}
        <h3>{t('mad.error')}</h3>
        <p class="plain err">{selected.error}</p>
      {/if}
      {#if selected.result}
        <h3>{t('mad.result')}</h3>
        <div class="result">
          <Markdown
            text={selected.result}
            onCite={(id) => vm.showEvidence(id)}
            onLink={(href) => vm.openUrl(href)}
            citeTitle={(id) => vm.evidenceById(id)?.source ?? id}
          />
        </div>
      {/if}
      {#if selected.log.length}
        <h3>{t('mad.log')}</h3>
        <ol class="log mono">
          {#each selected.log as line, i (i)}
            <li class={line.kind}><span class="muted">{new Date(line.at).toLocaleTimeString()}</span> {line.text}</li>
          {/each}
        </ol>
      {/if}
    </section>
  {/if}
{/if}

<style>
  .planning {
    display: flex;
    gap: 0.8rem;
    align-items: center;
    padding: 1rem;
  }
  .planning p {
    margin: 0.2rem 0 0;
  }
  .graph {
    display: flex;
    gap: 0.8rem;
    overflow-x: auto;
    padding-bottom: 0.4rem;
    align-items: flex-start;
  }
  .column {
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
    min-width: 220px;
    max-width: 280px;
    flex: 1;
    position: relative;
  }
  .column + .column::before {
    content: '→';
    position: absolute;
    left: -0.7rem;
    top: 2.2rem;
    color: var(--text-dim);
  }
  .stage {
    font-size: 0.75rem;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--text-dim);
  }
  .task {
    display: flex;
    flex-direction: column;
    align-items: stretch;
    gap: 0.3rem;
    padding: 0.6rem 0.7rem;
    text-align: left;
    cursor: pointer;
    box-shadow: none;
  }
  .task.selected {
    outline: 2px solid var(--accent);
  }
  .task.running {
    border-color: var(--accent);
  }
  .task.failed {
    border-color: var(--error);
  }
  .task.cancelled {
    opacity: 0.6;
  }
  .top {
    display: flex;
    gap: 0.4rem;
    align-items: center;
  }
  .agent {
    font-weight: 600;
    font-size: 0.85rem;
    flex: 1;
  }
  .ttl {
    font-size: 0.92rem;
  }
  .deps,
  .foot {
    font-size: 0.75rem;
  }
  .detail {
    margin-top: 0.8rem;
    padding: 0.9rem 1rem;
  }
  .detail header {
    display: flex;
    gap: 0.5rem;
    align-items: center;
  }
  .detail h2 {
    margin: 0;
    font-size: 1.05rem;
  }
  .detail h3 {
    font-size: 0.82rem;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--text-dim);
    margin: 0.9rem 0 0.3rem;
  }
  .spacer {
    flex: 1;
  }
  .meta {
    margin: 0.3rem 0 0;
    font-size: 0.82rem;
  }
  .err {
    color: var(--error);
  }
  .result {
    background: var(--surface-2);
    border-radius: var(--radius-sm);
    padding: 0.3rem 0.8rem;
  }
  .log {
    list-style: none;
    margin: 0;
    padding: 0.5rem 0.7rem;
    background: var(--surface-2);
    border-radius: var(--radius-sm);
    max-height: 260px;
    overflow: auto;
    font-size: 0.8rem;
    white-space: pre-wrap;
    word-break: break-word;
  }
  .log .warn {
    color: var(--warn);
  }
  .log .error {
    color: var(--error);
  }
  .log .tool {
    color: var(--accent);
  }
</style>
