<script lang="ts">
  import Markdown from '../../../lib/Markdown.svelte';
  import { t } from '../../../lib/i18n.svelte';
  import { PROVIDER_LABELS } from '../../../lib/catalog';
  import type { ChatViewModel } from '../viewmodel/ChatViewModel.svelte';

  interface Props {
    vm: ChatViewModel;
    onHandOff: (text: string) => void;
    onSettings: () => void;
  }

  let { vm, onHandOff, onSettings }: Props = $props();
  let list: HTMLDivElement | undefined = $state();
  let fileInput: HTMLInputElement | undefined = $state();

  $effect(() => {
    // Follow the conversation as it grows.
    void vm.messages.length;
    void vm.messages[vm.messages.length - 1]?.text.length;
    list?.scrollTo({ top: list.scrollHeight });
  });

  function onKey(e: KeyboardEvent) {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      void vm.send();
    }
  }

  async function onFiles(e: Event) {
    const input = e.currentTarget as HTMLInputElement;
    await vm.addFiles([...(input.files ?? [])]);
    input.value = '';
  }
</script>

<div class="chat">
  <div class="messages" bind:this={list}>
    {#if vm.messages.length === 0}
      <div class="empty muted">
        <p>{t('chat.empty')}</p>
        <p>{t('chat.emptyMad')}</p>
      </div>
    {/if}
    {#each vm.messages as m (m.id)}
      <article class="msg {m.role}">
        {#if m.role === 'user'}
          <div class="bubble plain">{m.text}</div>
        {:else}
          <div class="bubble">
            {#if m.tools.length}
              <ul class="tools">
                {#each m.tools as tool (tool.id)}
                  <li class="mono" class:fail={tool.ok === false}>{tool.ok === null ? '…' : tool.ok ? '✓' : '✗'} {tool.detail}</li>
                {/each}
              </ul>
            {/if}
            {#if m.text}
              <Markdown text={m.text} />
            {:else if m.status === 'streaming'}
              <span class="muted">{t('chat.thinking')}</span>
            {/if}
            {#if m.status === 'error'}
              <p class="error">{m.noProviders ? t('chat.noProviders') : m.error}</p>
              {#if m.noProviders}<button type="button" class="btn small" onclick={onSettings}>{t('home.goSettings')}</button>{/if}
            {/if}
            {#if m.status === 'cancelled'}<p class="muted">{t('chat.cancelled')}</p>{/if}
            {#if m.provider}
              <footer class="muted">{PROVIDER_LABELS[m.provider]} · {m.model}</footer>
            {/if}
          </div>
        {/if}
      </article>
    {/each}
  </div>

  <form class="composer card" onsubmit={(e) => { e.preventDefault(); void vm.send(); }}>
    {#if vm.attachments.length}
      <div class="chips">
        {#each vm.attachments as a (a.id)}
          <span class="badge">{a.name}<button type="button" class="x" aria-label={t('common.remove')} onclick={() => vm.removeAttachment(a.id)}>×</button></span>
        {/each}
      </div>
    {/if}
    {#if vm.attachmentError}<p class="error small">{t(`attachments.${vm.attachmentError}`)}</p>{/if}
    <textarea
      rows="3"
      placeholder={t('chat.placeholder')}
      bind:value={vm.draft}
      onkeydown={onKey}
      aria-label={t('chat.placeholder')}
    ></textarea>
    <div class="row">
      <label><input type="checkbox" bind:checked={vm.useProject} /> {t('chat.useProject')}</label>
      <label><input type="checkbox" bind:checked={vm.web} /> {t('chat.web')}</label>
      <span class="spacer"></span>
      <input type="file" multiple hidden bind:this={fileInput} onchange={onFiles} />
      <button type="button" class="btn ghost" onclick={() => fileInput?.click()} title={t('chat.attach')}>📎</button>
      <button type="button" class="btn" disabled={!vm.lastUserText().trim() || vm.streaming} onclick={() => onHandOff(vm.lastUserText())}>
        {t('chat.handOff')}
      </button>
      <button type="button" class="btn ghost" disabled={vm.streaming || vm.messages.length === 0} onclick={() => vm.clear()}>{t('chat.clear')}</button>
      {#if vm.streaming}
        <button type="button" class="btn danger" onclick={() => vm.cancel()}>{t('common.stop')}</button>
      {:else}
        <button type="submit" class="btn primary" disabled={!vm.canSend}>{t('chat.send')}</button>
      {/if}
    </div>
  </form>
</div>

<style>
  .chat {
    display: grid;
    grid-template-rows: 1fr auto;
    height: 100%;
    max-width: 920px;
    margin: 0 auto;
    padding: 0 1rem 1rem;
  }
  .messages {
    overflow: auto;
    padding: 1rem 0;
    display: flex;
    flex-direction: column;
    gap: 0.8rem;
  }
  .empty {
    margin: auto;
    text-align: center;
  }
  .msg {
    display: flex;
  }
  .msg.user {
    justify-content: flex-end;
  }
  .bubble {
    max-width: min(78ch, 92%);
    padding: 0.6rem 0.85rem;
    border-radius: var(--radius);
    background: var(--surface);
    border: 1px solid var(--border);
  }
  .msg.user .bubble {
    background: var(--accent-soft);
    border-color: transparent;
  }
  .tools {
    list-style: none;
    margin: 0 0 0.4rem;
    padding: 0;
    color: var(--text-dim);
  }
  .tools .fail {
    color: var(--error);
  }
  footer {
    font-size: 0.75rem;
    margin-top: 0.3rem;
  }
  .error {
    color: var(--error);
  }
  .small {
    font-size: 0.85rem;
    margin: 0;
  }
  .composer {
    padding: 0.6rem;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }
  .composer textarea {
    border: none;
    background: transparent;
    resize: none;
  }
  .row {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    flex-wrap: wrap;
    font-size: 0.85rem;
  }
  .spacer {
    flex: 1;
  }
  .chips {
    display: flex;
    gap: 0.3rem;
    flex-wrap: wrap;
  }
  .x {
    border: none;
    background: none;
    cursor: pointer;
    padding: 0 0 0 0.2rem;
  }
</style>
