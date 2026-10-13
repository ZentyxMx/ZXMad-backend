// Named commands of Node repositories in mad-runner: `node /opt/toolchains/run.mjs <toolchain> <command>`
// (code/repos.json, or the projects MAD creates from its templates). The runner has no network,
// so each toolchain's Linux dependencies are installed in the image (Dockerfile.runner-node) and
// linked into the worktree: a real node_modules folder (kept out of diffs by the mirror's exclude
// and the project's .gitignore) with one link per package, so tool caches are written in the
// worktree, not in the read-only image.
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const ROOT = '/opt/toolchains';
const vitest = (deps) => [[`${deps}/vitest/vitest.mjs`, 'run']];
const tsc = (deps) => [[`${deps}/typescript/bin/tsc`, '--noEmit']];
const TOOLCHAINS = {
  madi: {
    test: vitest,
    check: (deps) => [[`${deps}/svelte-check/bin/svelte-check`, '--tsconfig', './tsconfig.json', '--threshold', 'error']],
  },
  's4b-frontend': {
    test: vitest,
    check: (deps) => [[`${deps}/astro/bin/astro.mjs`, 'check']],
    build: (deps) => [[`${deps}/astro/bin/astro.mjs`, 'check'], [`${deps}/astro/bin/astro.mjs`, 'build']],
    lint: (deps) => [[`${deps}/eslint/bin/eslint.js`, 'src/**/*.{ts,tsx}', 'vitest.config.ts']],
  },
  sveltekit: {
    test: vitest,
    check: (deps) => [
      [`${deps}/@sveltejs/kit/svelte-kit.js`, 'sync'],
      [`${deps}/svelte-check/bin/svelte-check`, '--tsconfig', './tsconfig.json', '--threshold', 'error'],
    ],
  },
  nextjs: { test: vitest, check: tsc },
  node: { test: vitest, check: tsc },
};

const [toolchain, name] = process.argv.slice(2);
const steps = TOOLCHAINS[toolchain]?.[name];
if (!steps) {
  console.error(`unknown command: ${toolchain ?? '(none)'} ${name ?? '(none)'}`);
  process.exit(2);
}

const deps = path.join(ROOT, toolchain, 'node_modules');
const local = path.join(process.cwd(), 'node_modules');
if (fs.lstatSync(local, { throwIfNoEntry: false })?.isSymbolicLink()) fs.unlinkSync(local);
fs.mkdirSync(local, { recursive: true });
for (const entry of fs.readdirSync(deps)) {
  const link = path.join(local, entry);
  if (!fs.lstatSync(link, { throwIfNoEntry: false })) fs.symlinkSync(path.join(deps, entry), link);
}

for (const argv of steps(deps)) {
  const result = spawnSync(process.execPath, argv, { stdio: 'inherit', env: { ...process.env, CI: '1', ASTRO_TELEMETRY_DISABLED: '1' } });
  if (result.status !== 0) process.exit(result.status ?? 1);
}
