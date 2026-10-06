<script lang="ts">
  import { baseName } from '../../../lib/format';
  import { t } from '../../../lib/i18n.svelte';
  import type { Autonomy } from '../../../services/types';
  import type { MadViewModel } from '../viewmodel/MadViewModel.svelte';

  interface Props {
    vm: MadViewModel;
    roots: string[];
  }

  let { vm, roots }: Props = $props();
  let fileInput: HTMLInputElement | undefined = $state();

  const examples = ['mad.example1', 'mad.example2', 'mad.example3'];

  async function onFiles(e: Event) {
    const input = e.currentTarget as HTMLInputElement;
    await vm.addFiles([...(input.files ?? [])]);
    input.value = '';
  }

  function onKey(e: KeyboardEvent) {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      void vm.submit();
    }
  }
</script>

<div class="composer">
  <h1>{t('mad.composeTitle')}</h1>
  <p class="muted">{t('mad.composeHint')}</p>

  <form class="card box" onsubmit={(e) => { e.preventDefault(); void vm.submit(); }}>
    <textarea rows="6" bind:value={vm.draft} onkeydown={onKey} placeholder={t('mad.placeholder')} aria-label={t('mad.placeholder')}></textarea>
    {#if vm.attachments.length}
      <div class="chips">
        {#each vm.attachments as a (a.id)}
          <span class="badge">{a.name}<button type="button" class="x" aria-label={t('common.remove')} onclick={() => vm.removeAttachment(a.id)}>×</button></span>
        {/each}
      </div>
    {/if}
    {#if vm.attachmentError}<p class="error">{t(`attachments.${vm.attachmentError}`)}</p>{/if}
    <div class="options">
      {#if !vm.onServer}
      <label>
        {t('mad.project')}
        <select bind:value={vm.projectRoot}>
          <option value={null}>{roots.length ? t('mad.projectDefault') : t('mad.noProject')}</option>
          {#each roots as r (r)}<option value={r}>{baseName(r)}</option>{/each}
        </select>
      </label>
      {/if}
      <label>
        {t('settings.autonomy')}
        <select bind:value={vm.autonomy}>
          <option value={null}>{t('mad.autonomyDefault')}</option>
          {#each ['advisor', 'assistant', 'autonomous'] as a (a)}<option value={a as Autonomy}>{t(`autonomy.${a}`)}</option>{/each}
        </select>
      </label>
      {#if !vm.onServer}
      <label>
        {t('mad.budget')}
        <input type="number" min="0" step="0.5" placeholder={t('mad.budgetDefault')} bind:value={vm.budgetUsd} />
      </label>
      {/if}
    </div>
    <div class="row">
      <input type="file" multiple hidden bind:this={fileInput} onchange={onFiles} />
      <button type="button" class="btn ghost" onclick={() => fileInput?.click()}>📎 {t('mad.attach')}</button>
      <span class="spacer"></span>
      <span class="muted small">Ctrl+Enter</span>
      <button type="submit" class="btn primary" disabled={!vm.canSubmit}>{vm.busy ? t('common.sending') : t('mad.submit')}</button>
    </div>
  </form>

  <div class="examples">
    <span class="muted small">{t('mad.examples')}</span>
    {#each examples as key (key)}
      <button type="button" class="btn small" onclick={() => (vm.draft = t(key))}>{t(key)}</button>
    {/each}
  </div>
</div>

<style>
  .composer {
    max-width: 860px;
    margin: 0 auto;
    display: flex;
    flex-direction: column;
    gap: 0.8rem;
  }
  h1 {
    margin: 0;
    font-size: 1.35rem;
  }
  p {
    margin: 0;
  }
  .box {
    padding: 0.8rem;
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
  }
  textarea {
    border: none;
    background: transparent;
  }
  .options {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
    gap: 0.6rem;
  }
  .options label {
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
    font-size: 0.85rem;
  }
  .row {
    display: flex;
    gap: 0.5rem;
    align-items: center;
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
  }
  .examples {
    display: flex;
    gap: 0.4rem;
    flex-wrap: wrap;
    align-items: center;
  }
  .small {
    font-size: 0.82rem;
  }
  .error {
    color: var(--error);
    font-size: 0.85rem;
  }
</style>
