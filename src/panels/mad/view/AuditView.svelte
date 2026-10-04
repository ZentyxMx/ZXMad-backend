<script lang="ts">
  import { t } from '../../../lib/i18n.svelte';
  import type { Locale } from '../../../services/types';
  import type { MadViewModel } from '../viewmodel/MadViewModel.svelte';

  interface Props {
    vm: MadViewModel;
    locale: Locale;
  }

  let { vm, locale }: Props = $props();
</script>

<p class="muted small">{t('mad.auditHint')}</p>
{#if vm.audit.length === 0}
  <p class="muted">{t('mad.noAudit')}</p>
{:else}
  <div class="wrap">
    <table>
      <thead>
        <tr><th>{t('audit.when')}</th><th>{t('audit.kind')}</th><th>{t('audit.task')}</th><th>{t('audit.detail')}</th></tr>
      </thead>
      <tbody>
        {#each vm.audit as e, i (i)}
          <tr>
            <td class="muted">{new Date(e.at).toLocaleTimeString(locale === 'es' ? 'es-MX' : 'en-US')}</td>
            <td><span class="badge">{t(`audit.kinds.${e.kind}`)}</span></td>
            <td class="mono">{e.taskId ?? '—'}</td>
            <td class="plain mono">{e.detail}</td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
{/if}

<style>
  .wrap {
    overflow-x: auto;
  }
  table {
    border-collapse: collapse;
    width: 100%;
    font-size: 0.85rem;
  }
  th,
  td {
    text-align: left;
    padding: 0.35rem 0.5rem;
    border-bottom: 1px solid var(--border);
    vertical-align: top;
  }
  .small {
    font-size: 0.82rem;
  }
</style>
