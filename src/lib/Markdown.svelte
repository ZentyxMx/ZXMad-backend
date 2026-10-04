<script lang="ts">
  import { parseMarkdown, type Inline } from './markdown';

  interface Props {
    text: string;
    onCite?: (id: string) => void;
    onLink?: (href: string) => void;
    citeTitle?: (id: string) => string;
  }

  let { text, onCite, onLink, citeTitle }: Props = $props();
  const blocks = $derived(parseMarkdown(text));
</script>

{#snippet inline(nodes: Inline[])}
  {#each nodes as n, i (i)}
    {#if n.kind === 'text'}{n.text}{:else if n.kind === 'code'}<code>{n.text}</code>{:else if n.kind === 'strong'}<strong
        >{@render inline(n.children)}</strong
      >{:else if n.kind === 'em'}<em>{@render inline(n.children)}</em>{:else if n.kind === 'link'}<button
        type="button"
        class="link"
        title={n.href}
        onclick={() => onLink?.(n.href)}>{n.text}</button
      >{:else if n.kind === 'cite'}{#each n.ids as id (id)}<button
          type="button"
          class="cite"
          title={citeTitle?.(id) ?? id}
          onclick={() => onCite?.(id)}>{id}</button
        >{/each}{/if}
  {/each}
{/snippet}

<div class="md">
  {#each blocks as b, i (i)}
    {#if b.kind === 'heading'}
      {#if b.level <= 1}<h2>{@render inline(b.inline)}</h2>
      {:else if b.level === 2}<h3>{@render inline(b.inline)}</h3>
      {:else}<h4>{@render inline(b.inline)}</h4>{/if}
    {:else if b.kind === 'paragraph'}
      <p>{@render inline(b.inline)}</p>
    {:else if b.kind === 'list'}
      {#if b.ordered}
        <ol>{#each b.items as item, j (j)}<li>{@render inline(item)}</li>{/each}</ol>
      {:else}
        <ul>{#each b.items as item, j (j)}<li>{@render inline(item)}</li>{/each}</ul>
      {/if}
    {:else if b.kind === 'code'}
      <pre><code>{b.text}</code></pre>
    {:else if b.kind === 'quote'}
      <blockquote>{@render inline(b.inline)}</blockquote>
    {:else if b.kind === 'table'}
      <div class="table-wrap">
        <table>
          <thead><tr>{#each b.header as c, j (j)}<th>{@render inline(c)}</th>{/each}</tr></thead>
          <tbody>
            {#each b.rows as row, r (r)}<tr>{#each row as c, j (j)}<td>{@render inline(c)}</td>{/each}</tr>{/each}
          </tbody>
        </table>
      </div>
    {:else if b.kind === 'rule'}
      <hr />
    {/if}
  {/each}
</div>

<style>
  .md {
    overflow-wrap: anywhere;
  }
  .md :global(h2),
  .md :global(h3),
  .md :global(h4) {
    margin: 0.9rem 0 0.4rem;
    line-height: 1.3;
  }
  .md :global(h2) {
    font-size: 1.2rem;
  }
  .md :global(h3) {
    font-size: 1.05rem;
  }
  .md :global(p) {
    margin: 0.45rem 0;
  }
  .md :global(ul),
  .md :global(ol) {
    margin: 0.4rem 0;
    padding-left: 1.4rem;
  }
  .md :global(code) {
    font-family: var(--mono);
    font-size: 0.86em;
    background: var(--surface-2);
    padding: 0.05rem 0.3rem;
    border-radius: 5px;
  }
  .md :global(pre) {
    background: var(--surface-2);
    padding: 0.7rem 0.8rem;
    border-radius: var(--radius-sm);
    overflow-x: auto;
  }
  .md :global(pre code) {
    background: none;
    padding: 0;
  }
  .md :global(blockquote) {
    margin: 0.5rem 0;
    padding-left: 0.8rem;
    border-left: 3px solid var(--border);
    color: var(--text-dim);
  }
  .table-wrap {
    overflow-x: auto;
  }
  .md :global(table) {
    border-collapse: collapse;
    margin: 0.5rem 0;
  }
  .md :global(th),
  .md :global(td) {
    border: 1px solid var(--border);
    padding: 0.3rem 0.55rem;
    text-align: left;
  }
  .cite {
    font-size: 0.72rem;
    font-weight: 700;
    padding: 0 0.35rem;
    margin: 0 0.1rem;
    border-radius: 999px;
    border: none;
    background: var(--accent-soft);
    color: var(--accent);
    cursor: pointer;
    vertical-align: 0.1em;
  }
  .link {
    border: none;
    background: none;
    padding: 0;
    color: var(--accent);
    text-decoration: underline;
    cursor: pointer;
  }
</style>
