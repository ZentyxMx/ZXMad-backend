// In-memory services for the browser preview (`npm run dev` without Tauri) and for tests.
// The MAD fake plays a scripted multi-agent RAG run: plan → parallel retrievers → analyst
// and docs → cited synthesis → verification.

import type { ChatInput, ChatService } from '../services/ChatService';
import type { MadService, MadSubmitInput } from '../services/MadService';
import type { SettingsService } from '../services/SettingsService';
import {
  PROVIDERS,
  ZERO_USAGE,
  type ProviderId,
  type RouteSettings,
  type SecretKey,
  type Settings,
  type TextModel,
} from '../services/types';
import { TEXT_MODEL_IDS } from '../lib/catalog';
import type { Evidence, Goal, Task } from '../panels/mad/model/types';

const DEFAULTS: Record<'chat' | 'plan' | 'work' | 'code', Record<ProviderId, string>> = {
  chat: { anthropic: 'claude-opus-5-5', nvidia: 'nvidia/nemotron-3-super-120b-a12b', openai: 'gpt-6-sol', gemini: 'gemini-3.8-flash' },
  plan: { anthropic: 'claude-opus-5-5', nvidia: 'nvidia/nemotron-3-ultra-550b-a55b', openai: 'gpt-6-astra', gemini: 'gemini-3.1-pro-preview' },
  work: { anthropic: 'claude-sonnet-5-5', nvidia: 'nvidia/nemotron-3.5-lightning-30b-a3b', openai: 'gpt-6-luna', gemini: 'gemini-3.5-flash-lite' },
  code: { anthropic: 'claude-opus-5-5', nvidia: 'poolside/laguna-xs-2.1', openai: 'gpt-6-sol', gemini: 'gemini-3.8-flash' },
};

function route(purpose: keyof typeof DEFAULTS): RouteSettings {
  return { order: [...PROVIDERS], models: { ...DEFAULTS[purpose] } };
}

export function defaultSettings(): Settings {
  return {
    locale: 'es',
    theme: 'system',
    router: { chat: route('chat'), plan: route('plan'), work: route('work'), code: route('code') },
    projectRoots: ['C:\\Users\\demo\\proyectos\\madi'],
    mad: {
      autonomy: 'assistant',
      goalBudgetUsd: 2,
      dailyBudgetUsd: 10,
      concurrency: 4,
      maxTasks: 30,
      maxRounds: 8,
      maxRetries: 1,
      taskTimeoutSecs: 600,
      semanticSearch: true,
      rerank: false,
      verify: true,
      server: { enabled: false, url: '' },
    },
  };
}

export class FakeSettingsService implements SettingsService {
  settings: Settings = defaultSettings();
  keys = new Set<SecretKey>(['nvidia_api_key']);

  async get() {
    return structuredClone(this.settings);
  }
  async save(s: Settings) {
    this.settings = structuredClone(s);
    return structuredClone(s);
  }
  async secrets() {
    const all: SecretKey[] = ['anthropic_api_key', 'nvidia_api_key', 'nvidia_media_api_key', 'openai_api_key', 'gemini_api_key', 'mad_server_token'];
    return all.map((key) => ({ key, present: this.keys.has(key) }));
  }
  async setSecret(key: SecretKey) {
    this.keys.add(key);
  }
  async deleteSecret(key: SecretKey) {
    this.keys.delete(key);
  }
  async providers() {
    const keyOf: Record<ProviderId, SecretKey> = {
      anthropic: 'anthropic_api_key',
      nvidia: 'nvidia_api_key',
      openai: 'openai_api_key',
      gemini: 'gemini_api_key',
    };
    return PROVIDERS.map((provider) => ({ provider, ready: this.keys.has(keyOf[provider]) }));
  }
  async textModels(): Promise<TextModel[]> {
    return PROVIDERS.flatMap((provider) =>
      TEXT_MODEL_IDS[provider].map((id) => ({ id, provider, label: id, inputUsd: 0, outputUsd: 0 })),
    );
  }
  async pickFolder() {
    return 'C:\\Users\\demo\\proyectos\\otro';
  }
}

export class FakeChatService implements ChatService {
  reply = 'Hola, soy **MADI**. Para objetivos de varios pasos, encárgaselos a MAD en su pestaña.';

  async send(_input: ChatInput, onEvent: (e: unknown) => void): Promise<void> {
    onEvent({ type: 'attempt', provider: 'nvidia', model: 'nvidia/nemotron-3-super-120b-a12b' });
    for (const word of this.reply.split(/(?<= )/)) {
      await sleep(40);
      onEvent({ type: 'delta', text: word });
    }
    onEvent({ type: 'done', provider: 'nvidia', model: 'nvidia/nemotron-3-super-120b-a12b', usage: ZERO_USAGE, costUsd: 0 });
  }
  async cancel() {}
}

function sleep(ms: number) {
  return new Promise((r) => setTimeout(r, ms));
}

function demoTask(id: string, agent: string, title: string, dependsOn: string[] = []): Task {
  return {
    id, agent, title, instructions: title, dependsOn, kind: 'planned', state: 'queued', attempts: 0, provider: null, model: null,
    startedAt: null, endedAt: null, costUsd: 0, usage: ZERO_USAGE, result: null, error: null, artifacts: [], evidence: [], log: [],
  };
}

const ROOT = 'C:\\Users\\demo\\proyectos\\madi';
const EVIDENCE: Evidence[] = [
  { id: 'S1', collection: 'project-demo', collectionName: 'madi', source: 'CLAUDE.md', startLine: 113, endLine: 118, heading: 'Reglas que NUNCA se rompen', excerpt: 'Regla de oro: si la app no corre o el pipe no acepta la conexión en <150 ms, madi-hook termina con código 0 sin imprimir nada.', taskId: 'r1', root: ROOT },
  { id: 'S2', collection: 'project-demo', collectionName: 'madi', source: 'CLAUDE.md', startLine: 236, endLine: 240, heading: 'Módulo 1 › Aprobaciones', excerpt: 'Aprobaciones: mostrar comando/archivo con Denegar (N) / Permitir (Y) / Siempre. Timeout configurable (por defecto 120 s).', taskId: 'r1', root: ROOT },
  { id: 'S3', collection: 'project-demo', collectionName: 'madi', source: 'crates/madi-hook/src/main.rs', startLine: 40, endLine: 72, heading: null, excerpt: 'fn ask_permission(...) -> Option<Decision> { // espera la respuesta con --wait; al vencer no decide }', taskId: 'r2', root: ROOT },
];

const ANSWER =
  'MADI aprueba permisos con el hook **PermissionRequest**: la tarjeta muestra el comando y ofrece Denegar (N), Permitir (Y) o Siempre [S2]. ' +
  'Si la app no responde a tiempo, el hook no decide y Claude Code pregunta en la terminal como siempre [S1, S3].\n\n' +
  'El documento **guia-de-aprobaciones.md** resume el flujo completo.';

/** Scripted MAD backend. `speed` divides every delay (tests use a large value). */
export class FakeMadService implements MadService {
  #handlers = new Set<(e: unknown) => void>();
  goalsById = new Map<string, Goal>();
  #speed: number;

  constructor(speed = 1) {
    this.#speed = speed;
  }

  #emit(e: unknown) {
    for (const h of this.#handlers) h(structuredClone(e));
  }

  #wait(ms: number) {
    return sleep(ms / this.#speed);
  }

  async subscribe(handler: (e: unknown) => void) {
    this.#handlers.add(handler);
    return () => this.#handlers.delete(handler);
  }

  #summary(g: Goal) {
    const planned = g.tasks.filter((t) => t.kind === 'planned');
    return {
      id: g.id, title: g.title, state: g.state, autonomy: g.autonomy, createdAt: g.createdAt, updatedAt: Date.now(),
      spentUsd: g.spentUsd, budgetUsd: g.budgetUsd, tasks: planned.length,
      done: planned.filter((t) => t.state === 'done').length, failed: 0, error: g.error,
    };
  }

  #setState(g: Goal, state: Goal['state']) {
    g.state = state;
    this.#emit({ type: 'goal', goal: this.#summary(g) });
  }

  #task(g: Goal, id: string, patch: Partial<Task>) {
    const t = g.tasks.find((x) => x.id === id);
    if (!t) return;
    Object.assign(t, patch);
    this.#emit({ type: 'task', goalId: g.id, task: { ...t, log: [] } });
  }

  #log(g: Goal, taskId: string, kind: string, text: string) {
    const line = { at: Date.now(), kind, text };
    g.tasks.find((t) => t.id === taskId)?.log.push(line as Task['log'][number]);
    this.#emit({ type: 'log', goalId: g.id, taskId, line });
  }

  async submit(input: MadSubmitInput): Promise<string> {
    const id = `g-demo${this.goalsById.size + 1}`;
    const g: Goal = {
      id, title: input.text.split('\n')[0]?.slice(0, 80) ?? 'Objetivo', text: input.text, attachments: input.attachments,
      projectRoot: input.projectRoot, autonomy: input.autonomy ?? 'assistant', budgetUsd: input.budgetUsd ?? 2,
      allowOverDaily: false, locale: 'es', state: 'planning', createdAt: Date.now(), updatedAt: Date.now(), planSummary: '',
      tasks: [], answer: null, verification: null, evidence: [], artifacts: [], spentUsd: 0, usage: ZERO_USAGE, error: null,
    };
    this.goalsById.set(id, g);
    this.#emit({ type: 'goal', goal: this.#summary(g) });
    void this.#play(g);
    return id;
  }

  async #play(g: Goal) {
    await this.#wait(900);
    g.planSummary = 'Buscar en paralelo cómo funcionan las aprobaciones y el hook, combinarlo y escribir una guía.';
    g.tasks = [
      demoTask('r1', 'retriever', 'Reglas y flujo de aprobaciones'),
      demoTask('r2', 'retriever', 'Cómo espera madi-hook la respuesta'),
      demoTask('a1', 'analyst', 'Combinar y detectar riesgos', ['r1', 'r2']),
      demoTask('d1', 'docs', 'Escribir la guía de aprobaciones', ['a1']),
    ];
    this.#emit({ type: 'plan', goalId: g.id, summary: g.planSummary, tasks: g.tasks });
    this.#setState(g, 'running');
    const model = { provider: 'nvidia', model: 'nvidia/nemotron-3.5-lightning-30b-a3b' } as const;
    for (const id of ['r1', 'r2']) {
      this.#task(g, id, { state: 'running', attempts: 1, startedAt: Date.now(), ...model });
      this.#log(g, id, 'info', 'model: nvidia/nemotron-3.5-lightning-30b-a3b');
    }
    await this.#wait(600);
    this.#log(g, 'r1', 'tool', 'kb_search "aprobaciones permisos"');
    this.#log(g, 'r2', 'tool', 'kb_search "madi-hook wait answer"');
    await this.#wait(500);
    g.evidence = EVIDENCE;
    this.#emit({ type: 'evidence', goalId: g.id, items: EVIDENCE });
    this.#log(g, 'r1', 'tool', 'read_file CLAUDE.md');
    await this.#wait(700);
    this.#task(g, 'r1', { state: 'done', endedAt: Date.now(), result: '- Permitir/Denegar/Siempre [S2]\n- Regla de oro y fail-safe [S1]', evidence: ['S1', 'S2'] });
    await this.#wait(400);
    this.#task(g, 'r2', { state: 'done', endedAt: Date.now(), result: '- Espera con --wait y no decide al vencer [S3]', evidence: ['S3'] });
    this.#task(g, 'a1', { state: 'running', attempts: 1, startedAt: Date.now(), provider: 'nvidia', model: 'nvidia/nemotron-3-ultra-550b-a55b' });
    this.#log(g, 'a1', 'info', 'model: nvidia/nemotron-3-ultra-550b-a55b');
    await this.#wait(900);
    this.#task(g, 'a1', { state: 'done', endedAt: Date.now(), result: 'El flujo es seguro por diseño [S1, S3]. Riesgo: timeout del hook menor al de la app.' });
    this.#task(g, 'd1', { state: 'running', attempts: 1, startedAt: Date.now(), ...model });
    await this.#wait(900);
    const artifact = { id: 'a-demo1', taskId: 'd1', name: 'guia-de-aprobaciones.md', kind: 'markdown', size: 1830, path: `${ROOT}\\guia.md`, createdAt: Date.now() };
    g.artifacts.push(artifact as Goal['artifacts'][number]);
    this.#emit({ type: 'artifact', goalId: g.id, artifact });
    this.#task(g, 'd1', { state: 'done', endedAt: Date.now(), result: '# Guía de aprobaciones\n…', artifacts: ['a-demo1'] });
    this.#setState(g, 'synthesizing');
    const synth: Task = { ...demoTask('synthesis', 'mad', 'Respuesta final', ['r1', 'r2', 'a1', 'd1']), kind: 'synthesis', state: 'running', startedAt: Date.now() };
    g.tasks.push(synth);
    this.#emit({ type: 'task', goalId: g.id, task: synth });
    for (const piece of ANSWER.match(/.{1,24}/gs) ?? []) {
      await this.#wait(60);
      this.#emit({ type: 'answerDelta', goalId: g.id, text: piece });
    }
    this.#task(g, 'synthesis', { state: 'done', endedAt: Date.now(), result: ANSWER });
    this.#setState(g, 'verifying');
    await this.#wait(700);
    g.answer = ANSWER;
    g.verification = {
      supported: 2, unsupported: 1, contradicted: 0,
      claims: [
        { claim: 'La tarjeta ofrece Denegar, Permitir o Siempre', status: 'supported', sources: ['S2'], note: '' },
        { claim: 'Si la app no responde, el hook no decide', status: 'supported', sources: ['S1', 'S3'], note: '' },
        { claim: 'El documento resume el flujo completo', status: 'unsupported', sources: [], note: 'Afirmación sobre el propio resultado.' },
      ],
      summary: 'Las afirmaciones clave están respaldadas por la evidencia.',
    };
    g.state = 'done';
    this.#emit({ type: 'goal', goal: this.#summary(g) });
    this.#emit({ type: 'done', goalId: g.id, state: 'done', answer: g.answer, verification: g.verification, error: null });
  }

  async goals() {
    return [...this.goalsById.values()].map((g) => this.#summary(g));
  }
  async goal(id: string) {
    return structuredClone(this.goalsById.get(id) ?? null);
  }
  async pending() {
    return { approvals: [], questions: [] };
  }
  async agents() {
    return [
      { id: 'mad', description: '', color: '#ff6b8b', purpose: 'plan', tools: [], plannable: false, available: true },
      { id: 'verifier', description: '', color: '#f5b942', purpose: 'plan', tools: [], plannable: false, available: true },
      { id: 'retriever', description: '', color: '#4f8cff', purpose: 'work', tools: ['kb_search', 'read_file'], plannable: true, available: true },
      { id: 'research', description: '', color: '#34b3e4', purpose: 'work', tools: ['kb_search', 'list_files', 'read_file', 'search_files', 'web_search', 'ask_user'], plannable: true, available: true },
      { id: 'analyst', description: '', color: '#9b6dff', purpose: 'plan', tools: ['kb_search', 'ask_user'], plannable: true, available: true },
      { id: 'docs', description: '', color: '#2fbf71', purpose: 'chat', tools: ['kb_search'], plannable: true, available: true },
      { id: 'code', description: '', color: '#f2994a', purpose: 'code', tools: [], plannable: false, available: false },
      { id: 'image', description: '', color: '#eb5a9a', purpose: 'work', tools: [], plannable: false, available: false },
    ];
  }
  async execute() {}
  async cancelGoal(id: string) {
    const g = this.goalsById.get(id);
    if (g) {
      this.#setState(g, 'cancelled');
      this.#emit({ type: 'done', goalId: id, state: 'cancelled', answer: null, verification: null, error: null });
    }
  }
  async cancelTask() {}
  async retryTask() {}
  async reply() {
    return true;
  }
  async approve() {
    return true;
  }
  async deleteGoal(id: string) {
    this.goalsById.delete(id);
    this.#emit({ type: 'goalDeleted', goalId: id });
  }
  async audit() {
    return [
      { at: Date.now(), kind: 'plan', taskId: null, detail: '4 tasks: r1=retriever, r2=retriever, a1=analyst, d1=docs' },
      { at: Date.now(), kind: 'tool', taskId: 'r1', detail: 'kb_search "aprobaciones permisos"' },
    ];
  }
  async readArtifact() {
    return '# Guía de aprobaciones\n\n1. MADI recibe el **PermissionRequest** [S2].\n2. Si nadie responde, no decide [S1].';
  }
  async revealArtifact() {}
  async saveArtifact() {}
  async pickSavePath() {
    return null;
  }
  async openSource() {}
  async openUrl() {}
  async kbList() {
    return [
      { id: 'project-demo', name: 'madi', kind: 'project', root: ROOT, files: 118, chunks: 940, semantic: true, embedModel: 'nvidia:nvidia/nemotron-3-embed-1b@1024', updatedAt: Date.now(), skipped: 2, truncated: false, progress: null },
      { id: 'artifacts', name: 'Resultados de MAD', kind: 'artifacts', root: '', files: 3, chunks: 12, semantic: true, embedModel: 'nvidia:nvidia/nemotron-3-embed-1b@1024', updatedAt: Date.now(), skipped: 0, truncated: false, progress: null },
    ];
  }
  async kbReindex() {
    return this.kbList();
  }
  async kbSearch(query: string) {
    return EVIDENCE.map((e, i) => ({
      collection: e.collection, collectionName: e.collectionName,
      chunk: { source: e.source, startLine: e.startLine, endLine: e.endLine, heading: e.heading, text: `${e.excerpt}\n(${query})` },
      score: 0.03 - i * 0.004, lexical: true, semantic: i !== 2,
    }));
  }
  async kbRemove() {}
  remote: unknown = { state: 'off', url: null, who: null };
  async remoteStatus() {
    return structuredClone(this.remote);
  }
  /** Sends a raw event as if it came from the backend (tests). */
  push(e: unknown) {
    this.#emit(e);
  }
}
