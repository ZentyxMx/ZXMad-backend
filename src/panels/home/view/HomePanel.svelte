<script lang="ts">
  import { formatTime, formatUsd } from '../../../lib/format';
  import { t } from '../../../lib/i18n.svelte';
  import { PROVIDER_LABELS } from '../../../lib/catalog';
  import { PROVIDERS } from '../../../services/types';
  import type { MadViewModel } from '../../mad/viewmodel/MadViewModel.svelte';
  import type { SettingsViewModel } from '../../settings/viewmodel/SettingsViewModel.svelte';

  interface Props {
    settings: SettingsViewModel;
    mad: MadViewModel;
    onGo: (tab: 'chat' | 'mad' | 'settings') => void;
  }

  let { settings, mad, onGo }: Props = $props();
  const locale = $derived(settings.settings?.locale ?? 'es');
  const collections = $derived(mad.state.collections);
  const chunks = $derived(collections.reduce((n, c) => n + c.chunks, 0));
  const recent = $derived(mad.state.goals.slice(0, 4));

  function openGoal(id: string) {
    void mad.select(id);
    onGo('mad');
  }
</script>

<div class="home">
  <section class="hero card">
    <h1>{t('home.title')}</h1>
    <p class="muted">{t('home.subtitle')}</p>
    <ol class="flow">
      <li><strong>{t('home.flow.plan')}</strong><span>{t('home.flow.planHint')}</span></li>
      <li><strong>{t('home.flow.retrieve')}</strong><span>{t('home.flow.retrieveHint')}</span></li>
      <li><strong>{t('home.flow.combine')}</strong><span>{t('home.flow.combineHint')}</span></li>
      <li><strong>{t('home.flow.verify')}</strong><span>{t('home.flow.verifyHint')}</span></li>
    </ol>
    <div class="actions">
      <button type="button" class="btn primary" onclick={() => { mad.compose(); onGo('mad'); }}>{t('home.newGoal')}</button>
      <button type="button" class="btn" onclick={() => onGo('chat')}>{t('home.openChat')}</button>
    </div>
  </section>

  <section class="card status">
    <h2>{t('home.providers')}</h2>
    <ul>
      {#each PROVIDERS as p (p)}
        <li>
          <span class="badge {settings.ready(p) ? 'ok' : ''}">{settings.ready(p) ? t('home.ready') : t('home.noKey')}</span>
          {PROVIDER_LABELS[p]}
        </li>
      {/each}
    </ul>
    {#if settings.readyCount === 0}
      <p class="muted">{t('home.addKey')}</p>
      <button type="button" class="btn small" onclick={() => onGo('settings')}>{t('home.goSettings')}</button>
    {/if}
  </section>

  <section class="card status">
    <h2>{t('home.knowledge')}</h2>
    {#if collections.length === 0}
      <p class="muted">{t('home.noKnowledge')}</p>
      <button type="button" class="btn small" onclick={() => onGo('settings')}>{t('home.addFolder')}</button>
    {:else}
      <p>{t('home.knowledgeSummary', { n: collections.length, chunks })}</p>
      <ul>
        {#each collections as c (c.id)}
          <li>
            <span class="badge {c.semantic ? 'info' : ''}">{c.semantic ? t('kb.semantic') : t('kb.lexical')}</span>
            {c.name}
          </li>
        {/each}
      </ul>
    {/if}
  </section>

  <section class="card status recent">
    <h2>{t('home.recent')}</h2>
    {#if recent.length === 0}
      <p class="muted">{t('home.noGoals')}</p>
    {:else}
      <ul>
        {#each recent as g (g.id)}
          <li>
            <button type="button" class="link" onclick={() => openGoal(g.id)}>{g.title}</button>
            <span class="muted">· {t(`goalState.${g.state}`)} · {formatTime(g.createdAt, locale)} · {formatUsd(g.spentUsd, locale)}</span>
          </li>
        {/each}
      </ul>
    {/if}
  </section>
</div>

<style>
  .home {
    height: 100%;
    overflow: auto;
    padding: 1rem;
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 1rem;
    align-content: start;
  }
  .hero {
    grid-column: 1 / -1;
    padding: 1.2rem 1.4rem;
  }
  h1 {
    margin: 0 0 0.3rem;
    font-size: 1.4rem;
  }
  h2 {
    margin: 0 0 0.6rem;
    font-size: 1rem;
  }
  .flow {
    list-style: none;
    padding: 0;
    margin: 1rem 0;
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 0.6rem;
    counter-reset: step;
  }
  .flow li {
    counter-increment: step;
    background: var(--surface-2);
    border-radius: var(--radius-sm);
    padding: 0.6rem 0.7rem;
    display: flex;
    flex-direction: column;
    gap: 0.2rem;
  }
  .flow li strong::before {
    content: counter(step) '. ';
    color: var(--accent);
  }
  .flow span {
    font-size: 0.85rem;
    color: var(--text-dim);
  }
  .actions {
    display: flex;
    gap: 0.5rem;
    flex-wrap: wrap;
  }
  .status {
    padding: 1rem 1.1rem;
  }
  .status ul {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
  }
  .recent {
    grid-column: span 1;
  }
  .link {
    border: none;
    background: none;
    padding: 0;
    color: var(--accent);
    cursor: pointer;
    text-align: left;
  }
  @container panel (max-width: 900px) {
    .home {
      grid-template-columns: minmax(0, 1fr);
    }
    .flow {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }
</style>
