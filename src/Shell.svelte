<script lang="ts">
  import Madi from './character/view/Madi.svelte';
  import { deriveCharacter } from './character/model/derive';
  import ActivityBar from './island/view/ActivityBar.svelte';
  import { collectActivity } from './island/model/activity';
  import { t } from './lib/i18n.svelte';
  import { PROVIDER_LABELS } from './lib/catalog';
  import ChatPanel from './panels/chat/view/ChatPanel.svelte';
  import { decayed } from './panels/chat/model/stream';
  import type { ChatViewModel } from './panels/chat/viewmodel/ChatViewModel.svelte';
  import HomePanel from './panels/home/view/HomePanel.svelte';
  import MadPanel from './panels/mad/view/MadPanel.svelte';
  import type { MadViewModel } from './panels/mad/viewmodel/MadViewModel.svelte';
  import SettingsPanel from './panels/settings/view/SettingsPanel.svelte';
  import type { SettingsViewModel } from './panels/settings/viewmodel/SettingsViewModel.svelte';
  import type { ProviderId } from './services/types';

  interface Props {
    settings: SettingsViewModel;
    chat: ChatViewModel;
    mad: MadViewModel;
    demo: boolean;
  }

  let { settings, chat, mad, demo }: Props = $props();

  type Tab = 'home' | 'chat' | 'mad' | 'settings';
  let tab = $state<Tab>('home');
  let now = $state(Date.now());

  $effect(() => {
    const id = setInterval(() => (now = Date.now()), 250);
    return () => clearInterval(id);
  });

  const goals = $derived(mad.state.goals);
  const waiting = $derived(mad.approvals.length + mad.questions.length);
  const recent = $derived(
    mad.lastFinished && now - mad.lastFinished.at < 6000 ? (mad.lastFinished.ok ? 'ok' : 'error') : null,
  );

  const character = $derived(
    deriveCharacter({
      waitingUser: waiting > 0,
      planning: goals.some((g) => g.state === 'planning'),
      working:
        mad.running.length > 0 || goals.some((g) => g.state === 'synthesizing' || g.state === 'verifying'),
      chatStreaming: chat.streaming,
      recent,
      agents: mad.running.map((r) => mad.agentColor(r.task.agent)),
      inflow: decayed(chat.inflow, now),
    }),
  );

  const activity = $derived(
    collectActivity({
      approvals: mad.approvals.length,
      questions: mad.questions.length,
      planning: goals.filter((g) => g.state === 'planning').length,
      synthesizing: goals.filter((g) => g.state === 'synthesizing' || g.state === 'verifying').length,
      running: mad.running.map((r) => ({ agent: t(`agents.${r.task.agent}.name`), title: r.task.title })),
      chatStreaming: chat.streaming,
      chatProvider: chat.provider ? PROVIDER_LABELS[chat.provider as ProviderId] : null,
      indexing: mad.indexing,
      lastDone:
        recent && mad.lastFinished
          ? { title: goals.find((g) => g.id === mad.lastFinished?.id)?.title ?? '', ok: mad.lastFinished.ok }
          : null,
    }),
  );

  function handOff(text: string) {
    mad.compose(text);
    tab = 'mad';
  }

  const tabs: { id: Tab; key: string }[] = [
    { id: 'home', key: 'tabs.home' },
    { id: 'chat', key: 'tabs.chat' },
    { id: 'mad', key: 'tabs.mad' },
    { id: 'settings', key: 'tabs.settings' },
  ];
</script>

<div class="shell">
  <header>
    <div class="brand">
      <Madi input={character} size={64} label={t(`mood.${character.mood}`)} />
      <div class="titles">
        <strong>MADI</strong>
        <span class="muted">{t(`mood.${character.mood}`)}</span>
      </div>
    </div>
    <ActivityBar items={activity} onOpen={() => (tab = 'mad')} />
    {#if demo}<span class="badge warn" title={t('app.demoHint')}>{t('app.demo')}</span>{/if}
  </header>

  <nav aria-label={t('tabs.label')}>
    {#each tabs as item (item.id)}
      <button
        type="button"
        class:active={tab === item.id}
        aria-current={tab === item.id ? 'page' : undefined}
        onclick={() => (tab = item.id)}
      >
        {t(item.key)}
        {#if item.id === 'mad' && waiting > 0}<span class="dot warn" aria-label={t('activity.waiting')}></span>{/if}
        {#if item.id === 'mad' && waiting === 0 && mad.running.length > 0}<span class="dot info"></span>{/if}
      </button>
    {/each}
  </nav>

  <main>
    {#if tab === 'home'}
      <HomePanel {settings} {mad} onGo={(t) => (tab = t)} />
    {:else if tab === 'chat'}
      <ChatPanel vm={chat} onHandOff={handOff} onSettings={() => (tab = 'settings')} />
    {:else if tab === 'mad'}
      <MadPanel vm={mad} roots={settings.settings?.projectRoots ?? []} locale={settings.settings?.locale ?? 'es'} />
    {:else}
      <SettingsPanel vm={settings} />
    {/if}
  </main>
</div>

<style>
  .shell {
    display: grid;
    grid-template-rows: auto auto 1fr;
    height: 100%;
    container: panel / inline-size;
  }
  header {
    display: flex;
    align-items: center;
    gap: 1rem;
    padding: 0.4rem 1rem 0.2rem;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    flex: none;
  }
  .titles {
    display: flex;
    flex-direction: column;
    line-height: 1.2;
  }
  .titles strong {
    font-size: 1.05rem;
    letter-spacing: 0.04em;
  }
  .titles span {
    font-size: 0.8rem;
  }
  nav {
    display: flex;
    gap: 0.2rem;
    padding: 0 1rem;
    border-bottom: 1px solid var(--border);
  }
  nav button {
    position: relative;
    border: none;
    background: none;
    padding: 0.55rem 0.9rem;
    cursor: pointer;
    color: var(--text-dim);
    border-bottom: 2px solid transparent;
    margin-bottom: -1px;
  }
  nav button.active {
    color: var(--text);
    border-bottom-color: var(--accent);
    font-weight: 600;
  }
  .dot {
    display: inline-block;
    width: 7px;
    height: 7px;
    border-radius: 50%;
    margin-left: 0.3rem;
    vertical-align: middle;
  }
  .dot.warn {
    background: var(--warn);
  }
  .dot.info {
    background: var(--accent);
  }
  main {
    min-height: 0;
    overflow: hidden;
  }
  @container panel (max-width: 560px) {
    header {
      flex-wrap: wrap;
    }
  }
</style>
