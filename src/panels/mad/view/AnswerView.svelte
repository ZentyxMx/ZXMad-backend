<script lang="ts">
  import Markdown from '../../../lib/Markdown.svelte';
  import { t } from '../../../lib/i18n.svelte';
  import type { Goal } from '../model/types';
  import type { MadViewModel } from '../viewmodel/MadViewModel.svelte';
  import AgentOrb from './AgentOrb.svelte';

  interface Props {
    vm: MadViewModel;
    goal: Goal;
  }

  let { vm, goal }: Props = $props();
  const text = $derived(goal.answer ?? vm.streamingAnswer);
  const v = $derived(goal.verification);
  const statusTone = { supported: 'ok', unsupported: 'warn', contradicted: 'error' } as const;
</script>

{#if !text}
  <p class="muted">{goal.state === 'failed' || goal.state === 'cancelled' ? t('mad.noAnswer') : t('mad.answerPending')}</p>
{:else}
  <div class="answer card">
    <Markdown
      {text}
      onCite={(id) => vm.showEvidence(id)}
      onLink={(href) => vm.openUrl(href)}
      citeTitle={(id) => {
        const e = vm.evidenceById(id);
        return e ? `${e.source}:${e.startLine}-${e.endLine}` : id;
      }}
    />
    {#if !goal.answer}<span class="cursor" aria-hidden="true"></span>{/if}
  </div>
{/if}

{#if goal.state === 'verifying'}
  <div class="verify card pending">
    <AgentOrb color={vm.agentColor('verifier')} size={16} active />
    <span>{t('mad.verifying')}</span>
  </div>
{/if}

{#if v}
  <section class="verify card">
    <header>
      <AgentOrb color={vm.agentColor('verifier')} size={16} />
      <h2>{t('mad.verification')}</h2>
      <span class="badge ok">{t('claims.supported', { n: v.supported })}</span>
      {#if v.unsupported}<span class="badge warn">{t('claims.unsupported', { n: v.unsupported })}</span>{/if}
      {#if v.contradicted}<span class="badge error">{t('claims.contradicted', { n: v.contradicted })}</span>{/if}
    </header>
    {#if v.summary}<p class="plain">{v.summary}</p>{/if}
    <ul>
      {#each v.claims as c, i (i)}
        <li>
          <span class="badge {statusTone[c.status]}">{t(`claimStatus.${c.status}`)}</span>
          <span class="plain">{c.claim}</span>
          {#each c.sources as s (s)}<button type="button" class="cite" onclick={() => vm.showEvidence(s)}>{s}</button>{/each}
          {#if c.note}<div class="note muted plain">{c.note}</div>{/if}
        </li>
      {/each}
    </ul>
  </section>
{/if}

<style>
  .answer {
    padding: 0.6rem 1.1rem;
    max-width: 80ch;
  }
  .cursor {
    display: inline-block;
    width: 0.5rem;
    height: 1rem;
    background: var(--accent);
    animation: blink 1s steps(2) infinite;
    vertical-align: text-bottom;
  }
  @keyframes blink {
    50% {
      opacity: 0;
    }
  }
  .verify {
    margin-top: 0.8rem;
    padding: 0.8rem 1rem;
    max-width: 80ch;
  }
  .verify.pending {
    display: flex;
    gap: 0.5rem;
    align-items: center;
  }
  header {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    flex-wrap: wrap;
  }
  h2 {
    margin: 0;
    font-size: 1rem;
    margin-right: 0.3rem;
  }
  ul {
    list-style: none;
    padding: 0;
    margin: 0.6rem 0 0;
    display: flex;
    flex-direction: column;
    gap: 0.45rem;
  }
  li {
    display: flex;
    gap: 0.4rem;
    align-items: baseline;
    flex-wrap: wrap;
  }
  .note {
    width: 100%;
    font-size: 0.82rem;
    padding-left: 0.2rem;
  }
  .cite {
    font-size: 0.72rem;
    font-weight: 700;
    padding: 0 0.35rem;
    border-radius: 999px;
    border: none;
    background: var(--accent-soft);
    color: var(--accent);
    cursor: pointer;
  }
</style>
