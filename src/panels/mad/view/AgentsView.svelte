<script lang="ts">
  import { t } from '../../../lib/i18n.svelte';
  import type { MadViewModel } from '../viewmodel/MadViewModel.svelte';
  import AgentOrb from './AgentOrb.svelte';

  interface Props {
    vm: MadViewModel;
  }

  let { vm }: Props = $props();
  const running = $derived(new Set(vm.running.map((r) => r.task.agent)));
</script>

<div class="agents">
  <h1>{t('mad.agents')}</h1>
  <p class="muted">{t('agentsView.hint')}</p>
  <ul>
    {#each vm.agents as a (a.id)}
      <li class="card" class:soon={!a.available}>
        <div class="top">
          <AgentOrb color={a.color} size={26} active={running.has(a.id)} />
          <div>
            <strong>{t(`agents.${a.id}.name`)}</strong>
            <div class="badges">
              {#if !a.available}<span class="badge">{t('agentsView.soon')}</span>
              {:else if !a.plannable}<span class="badge info">{t('agentsView.internal')}</span>
              {:else}<span class="badge ok">{t('agentsView.ready')}</span>{/if}
              {#if running.has(a.id)}<span class="badge info">{t('agentsView.working')}</span>{/if}
            </div>
          </div>
        </div>
        <p>{t(`agents.${a.id}.desc`)}</p>
        {#if a.tools.length}
          <div class="tools">{#each a.tools as tool (tool)}<span class="badge mono">{tool}</span>{/each}</div>
        {/if}
      </li>
    {/each}
  </ul>
</div>

<style>
  .agents {
    max-width: 1000px;
    margin: 0 auto;
  }
  h1 {
    margin: 0;
    font-size: 1.25rem;
  }
  ul {
    list-style: none;
    padding: 0;
    margin: 1rem 0 0;
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
    gap: 0.7rem;
  }
  li {
    padding: 0.8rem 0.9rem;
    box-shadow: none;
  }
  li.soon {
    opacity: 0.6;
  }
  .top {
    display: flex;
    gap: 0.6rem;
    align-items: center;
  }
  .badges {
    display: flex;
    gap: 0.3rem;
    margin-top: 0.15rem;
  }
  p {
    margin: 0.5rem 0;
    font-size: 0.9rem;
  }
  .tools {
    display: flex;
    flex-wrap: wrap;
    gap: 0.3rem;
  }
</style>
