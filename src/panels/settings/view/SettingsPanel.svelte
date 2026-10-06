<script lang="ts">
  import { formatUsd } from '../../../lib/format';
  import { t } from '../../../lib/i18n.svelte';
  import { PROVIDER_LABELS } from '../../../lib/catalog';
  import { PURPOSES, SECRET_KEYS, type Autonomy, type MadSettings } from '../../../services/types';
  import type { SettingsViewModel } from '../viewmodel/SettingsViewModel.svelte';

  interface Props {
    vm: SettingsViewModel;
  }

  let { vm }: Props = $props();
  const s = $derived(vm.settings);
  const autonomies: Autonomy[] = ['advisor', 'assistant', 'autonomous'];

  function num(key: keyof MadSettings, e: Event) {
    const v = Number((e.currentTarget as HTMLInputElement).value);
    if (Number.isFinite(v)) void vm.setMad(key, v as never);
  }
</script>

<div class="settings">
  {#if vm.error}<p class="banner error">{vm.error}</p>{/if}
  {#if !s}
    <p class="muted">{t('common.loading')}</p>
  {:else}
    <section class="card">
      <h2>{t('settings.keys')}</h2>
      <p class="muted">{t('settings.keysHint')}</p>
      {#each SECRET_KEYS as key (key)}
        <div class="key-row">
          <span class="label">{t(`secrets.${key}`)}</span>
          {#if vm.hasSecret(key)}
            <span class="badge ok">{t('settings.saved')}</span>
            <button type="button" class="btn small danger" onclick={() => vm.deleteSecret(key)}>{t('common.remove')}</button>
          {:else}
            <input
              type="password"
              autocomplete="off"
              spellcheck="false"
              placeholder={t('settings.pasteKey')}
              bind:value={vm.drafts[key]}
              aria-label={t(`secrets.${key}`)}
            />
            <button type="button" class="btn small primary" disabled={!vm.drafts[key]?.trim()} onclick={() => vm.saveSecret(key)}>
              {t('common.save')}
            </button>
          {/if}
        </div>
      {/each}
      <p class="muted small">{t('settings.nvidiaTrial')}</p>
    </section>

    <section class="card">
      <h2>{t('settings.server')}</h2>
      <p class="muted">{t('settings.serverHint')}</p>
      <div class="key-row">
        <span class="label">{t('settings.serverUrl')}</span>
        <input
          type="url"
          spellcheck="false"
          placeholder="https://mad.empresa.local"
          value={s.mad.server.url}
          onchange={(e) => vm.setServer({ url: (e.currentTarget as HTMLInputElement).value })}
          aria-label={t('settings.serverUrl')}
        />
      </div>
      {#if vm.serverError}<p class="error small">{t(vm.serverError)}</p>{/if}
      <div class="key-row">
        <span class="label">{t('secrets.mad_server_token')}</span>
        {#if vm.hasSecret('mad_server_token')}
          <span class="badge ok">{t('settings.saved')}</span>
          <button type="button" class="btn small danger" onclick={() => vm.deleteSecret('mad_server_token')}>{t('common.remove')}</button>
        {:else}
          <input
            type="password"
            autocomplete="off"
            spellcheck="false"
            placeholder={t('settings.pasteToken')}
            bind:value={vm.drafts.mad_server_token}
            aria-label={t('secrets.mad_server_token')}
          />
          <button type="button" class="btn small primary" disabled={!vm.drafts.mad_server_token?.trim()} onclick={() => vm.saveSecret('mad_server_token')}>
            {t('common.save')}
          </button>
        {/if}
      </div>
      <label class="toggle">
        <input
          type="checkbox"
          checked={s.mad.server.enabled}
          disabled={!s.mad.server.url}
          onchange={(e) => vm.setServer({ enabled: (e.currentTarget as HTMLInputElement).checked })}
        />
        <span><strong>{t('settings.serverEnabled')}</strong><br /><span class="muted small">{t('settings.serverEnabledHint')}</span></span>
      </label>
    </section>

    <section class="card">
      <h2>{t('settings.folders')}</h2>
      <p class="muted">{t('settings.foldersHint')}</p>
      <ul class="folders">
        {#each s.projectRoots as root (root)}
          <li>
            <span class="mono">{root}</span>
            <button type="button" class="btn small danger" onclick={() => vm.removeFolder(root)}>{t('common.remove')}</button>
          </li>
        {/each}
      </ul>
      <button type="button" class="btn" onclick={() => vm.addFolder()}>{t('settings.addFolder')}</button>
    </section>

    <section class="card">
      <h2>{t('settings.mad')}</h2>
      <div class="grid">
        <label>
          {t('settings.autonomy')}
          <select value={s.mad.autonomy} onchange={(e) => vm.setMad('autonomy', (e.currentTarget as HTMLSelectElement).value as Autonomy)}>
            {#each autonomies as a (a)}<option value={a}>{t(`autonomy.${a}`)}</option>{/each}
          </select>
          <span class="muted small">{t(`autonomy.${s.mad.autonomy}Hint`)}</span>
        </label>
        <label>
          {t('settings.goalBudget')} ({formatUsd(s.mad.goalBudgetUsd, s.locale)})
          <input type="number" min="0" step="0.5" value={s.mad.goalBudgetUsd} onchange={(e) => num('goalBudgetUsd', e)} />
        </label>
        <label>
          {t('settings.dailyBudget')} ({formatUsd(s.mad.dailyBudgetUsd, s.locale)})
          <input type="number" min="0" step="1" value={s.mad.dailyBudgetUsd} onchange={(e) => num('dailyBudgetUsd', e)} />
        </label>
        <label>
          {t('settings.concurrency')}
          <input type="number" min="1" max="8" value={s.mad.concurrency} onchange={(e) => num('concurrency', e)} />
        </label>
        <label>
          {t('settings.maxTasks')}
          <input type="number" min="1" max="30" value={s.mad.maxTasks} onchange={(e) => num('maxTasks', e)} />
        </label>
        <label>
          {t('settings.maxRounds')}
          <input type="number" min="1" max="20" value={s.mad.maxRounds} onchange={(e) => num('maxRounds', e)} />
        </label>
        <label>
          {t('settings.maxRetries')}
          <input type="number" min="0" max="3" value={s.mad.maxRetries} onchange={(e) => num('maxRetries', e)} />
        </label>
        <label>
          {t('settings.timeout')}
          <input type="number" min="30" max="3600" step="30" value={s.mad.taskTimeoutSecs} onchange={(e) => num('taskTimeoutSecs', e)} />
        </label>
      </div>
      <h3>{t('settings.knowledge')}</h3>
      <label class="toggle">
        <input type="checkbox" checked={s.mad.semanticSearch} onchange={(e) => vm.setMad('semanticSearch', (e.currentTarget as HTMLInputElement).checked)} />
        <span><strong>{t('settings.semantic')}</strong><br /><span class="muted small">{t('settings.semanticHint')}</span></span>
      </label>
      <label class="toggle">
        <input type="checkbox" checked={s.mad.rerank} onchange={(e) => vm.setMad('rerank', (e.currentTarget as HTMLInputElement).checked)} />
        <span><strong>{t('settings.rerank')}</strong><br /><span class="muted small">{t('settings.rerankHint')}</span></span>
      </label>
      <label class="toggle">
        <input type="checkbox" checked={s.mad.verify} onchange={(e) => vm.setMad('verify', (e.currentTarget as HTMLInputElement).checked)} />
        <span><strong>{t('settings.verify')}</strong><br /><span class="muted small">{t('settings.verifyHint')}</span></span>
      </label>
    </section>

    <section class="card">
      <h2>{t('settings.router')}</h2>
      <p class="muted">{t('settings.routerHint')}</p>
      {#each PURPOSES as purpose (purpose)}
        <h3>{t(`purpose.${purpose}`)}</h3>
        <ol class="route">
          {#each s.router[purpose].order as provider, i (provider)}
            <li>
              <span class="badge {vm.ready(provider) ? 'ok' : ''}">{i + 1}</span>
              <span class="pname">{PROVIDER_LABELS[provider]}</span>
              <select
                value={s.router[purpose].models[provider] ?? ''}
                onchange={(e) => vm.setModel(purpose, provider, (e.currentTarget as HTMLSelectElement).value)}
                aria-label={t('settings.model')}
              >
                {#each vm.modelsOf(provider) as m (m.id)}<option value={m.id}>{m.label}</option>{/each}
              </select>
              <button type="button" class="btn small ghost" disabled={i === 0} onclick={() => vm.moveProvider(purpose, provider, -1)} aria-label={t('settings.up')}>↑</button>
              <button type="button" class="btn small ghost" disabled={i === s.router[purpose].order.length - 1} onclick={() => vm.moveProvider(purpose, provider, 1)} aria-label={t('settings.down')}>↓</button>
            </li>
          {/each}
        </ol>
      {/each}
    </section>

    <section class="card">
      <h2>{t('settings.appearance')}</h2>
      <div class="grid">
        <label>
          {t('settings.language')}
          <select value={s.locale} onchange={(e) => vm.setLocale((e.currentTarget as HTMLSelectElement).value as 'es' | 'en')}>
            <option value="es">Español</option>
            <option value="en">English</option>
          </select>
        </label>
        <label>
          {t('settings.theme')}
          <select value={s.theme} onchange={(e) => vm.setTheme((e.currentTarget as HTMLSelectElement).value as 'system' | 'light' | 'dark')}>
            <option value="system">{t('settings.themeSystem')}</option>
            <option value="light">{t('settings.themeLight')}</option>
            <option value="dark">{t('settings.themeDark')}</option>
          </select>
        </label>
      </div>
    </section>
  {/if}
</div>

<style>
  .settings {
    height: 100%;
    overflow: auto;
    padding: 1rem;
    display: flex;
    flex-direction: column;
    gap: 1rem;
    max-width: 980px;
    margin: 0 auto;
  }
  section {
    padding: 1rem 1.2rem;
  }
  h2 {
    margin: 0 0 0.3rem;
    font-size: 1.05rem;
  }
  h3 {
    margin: 1rem 0 0.4rem;
    font-size: 0.95rem;
  }
  .key-row {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    padding: 0.3rem 0;
    flex-wrap: wrap;
  }
  .key-row .label {
    min-width: 14rem;
  }
  .key-row input {
    flex: 1;
    min-width: 12rem;
  }
  .folders {
    list-style: none;
    padding: 0;
    margin: 0.6rem 0;
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
  }
  .folders li {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    justify-content: space-between;
    background: var(--surface-2);
    padding: 0.35rem 0.6rem;
    border-radius: var(--radius-sm);
  }
  .grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
    gap: 0.8rem;
    margin-top: 0.6rem;
  }
  .grid label {
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
  }
  .toggle {
    display: flex;
    gap: 0.6rem;
    align-items: flex-start;
    padding: 0.4rem 0;
  }
  .route {
    list-style: none;
    padding: 0;
    margin: 0;
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
  }
  .route li {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    flex-wrap: wrap;
  }
  .pname {
    width: 5rem;
  }
  .route select {
    flex: 1;
    min-width: 14rem;
  }
  .small {
    font-size: 0.82rem;
  }
  p.error {
    color: var(--error);
    margin: 0.2rem 0;
  }
  .banner.error {
    background: var(--error-soft);
    color: var(--error);
    padding: 0.6rem 0.8rem;
    border-radius: var(--radius-sm);
    margin: 0;
  }
</style>
