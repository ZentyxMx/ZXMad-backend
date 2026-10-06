import { newId } from '../../../lib/ids';
import type { MadService } from '../../../services/MadService';
import type { Autonomy } from '../../../services/types';
import { readAttachment, type AttachmentError, type TextAttachment } from '../../chat/model/attachments';
import {
  parseAgent,
  parseApproval,
  parseAudit,
  parseCollection,
  parseGoal,
  parseGoalSummary,
  parseHit,
  parseList,
  parseMadEvent,
  parseQuestion,
  parseRemoteStatus,
} from '../model/parse';
import { applyMadEvent, emptyMadState, loadGoal, runningTasks, type MadState } from '../model/reducer';
import {
  ACTIVE_GOAL_STATES,
  type AgentInfo,
  type ApprovalView,
  type Artifact,
  type AuditEntry,
  type Evidence,
  type Goal,
  type GoalSummary,
  type Hit,
  type QuestionView,
  type RemoteStatus,
  type Task,
} from '../model/types';

export type MadView = 'compose' | 'goal' | 'knowledge' | 'agents';
export type GoalTab = 'plan' | 'answer' | 'sources' | 'artifacts' | 'audit';

const FALLBACK_COLOR = '#8a94a6';

export class MadViewModel {
  state = $state<MadState>(emptyMadState());
  agents = $state<AgentInfo[]>([]);
  view = $state<MadView>('compose');
  tab = $state<GoalTab>('plan');
  selectedGoalId = $state<string | null>(null);
  selectedTaskId = $state<string | null>(null);

  draft = $state('');
  attachments = $state<TextAttachment[]>([]);
  attachmentError = $state<AttachmentError | null>(null);
  autonomy = $state<Autonomy | null>(null);
  budgetUsd = $state<number | null>(null);
  projectRoot = $state<string | null>(null);

  busy = $state(false);
  error = $state<string | null>(null);
  replies = $state<Record<string, string>>({});
  audit = $state<AuditEntry[]>([]);
  preview = $state<{ artifact: Artifact; text: string } | null>(null);
  kbQuery = $state('');
  kbResults = $state<Hit[]>([]);
  kbSearching = $state(false);
  reindexing = $state(false);
  /** Goal that finished most recently, for MADI's mood. */
  lastFinished = $state<{ id: string; ok: boolean; at: number } | null>(null);
  /** Evidence highlighted in the Sources tab after clicking a citation. */
  focusEvidence = $state<string | null>(null);

  #service: MadService;
  #now: () => number;
  #unsubscribe: (() => void) | null = null;

  constructor(service: MadService, now: () => number = () => Date.now()) {
    this.#service = service;
    this.#now = now;
  }

  // ---- derived -------------------------------------------------------------------------

  get selectedGoal(): Goal | null {
    return this.selectedGoalId ? (this.state.details[this.selectedGoalId] ?? null) : null;
  }

  get selectedTask(): Task | null {
    return this.selectedGoal?.tasks.find((t) => t.id === this.selectedTaskId) ?? null;
  }

  get streamingAnswer(): string | null {
    return this.selectedGoalId ? (this.state.streaming[this.selectedGoalId] ?? null) : null;
  }

  get activeGoals(): GoalSummary[] {
    return this.state.goals.filter((g) => ACTIVE_GOAL_STATES.includes(g.state));
  }

  get running(): { goalId: string; task: Task }[] {
    return runningTasks(this.state);
  }

  get remote(): RemoteStatus {
    return this.state.remote;
  }

  /** MAD runs on the organization's server (even while reconnecting). */
  get onServer(): boolean {
    return this.state.remote.state !== 'off';
  }

  get approvals(): ApprovalView[] {
    return this.state.approvals;
  }

  get questions(): QuestionView[] {
    return this.state.questions;
  }

  get indexing(): number {
    return this.state.collections.filter((c) => c.progress && !['ready', 'error', 'idle'].includes(c.progress.phase)).length;
  }

  agentColor(id: string): string {
    return this.agents.find((a) => a.id === id)?.color ?? FALLBACK_COLOR;
  }

  evidenceById(id: string): Evidence | null {
    return this.selectedGoal?.evidence.find((e) => e.id === id) ?? null;
  }

  showEvidence(id: string): void {
    this.focusEvidence = id;
    this.tab = 'sources';
  }

  // ---- lifecycle -------------------------------------------------------------------------

  async init(): Promise<void> {
    this.#unsubscribe = await this.#service.subscribe((raw) => this.handle(raw));
    const remote = parseRemoteStatus(await this.#service.remoteStatus().catch(() => null));
    if (remote) this.state = applyMadEvent(this.state, { type: 'remote', ...remote });
    await this.refresh();
    const active = this.activeGoals[0];
    if (active) await this.select(active.id);
  }

  /**
   * Loads goals, pending prompts, agents and knowledge. With `reset`, drops what was shown
   * first: MAD moved between this machine and the server, or the server stream reconnected
   * and events may have been missed.
   */
  async refresh(reset = false): Promise<void> {
    if (reset) {
      this.state = { ...emptyMadState(), remote: this.state.remote };
      this.audit = [];
      this.preview = null;
      this.kbResults = [];
    }
    await this.#guard(async () => {
      const [goals, agents, pending, kb] = await Promise.all([
        this.#service.goals(),
        this.#service.agents(),
        this.#service.pending(),
        this.#service.kbList(),
      ]);
      let s = this.state;
      for (const g of parseList(goals, parseGoalSummary)) s = applyMadEvent(s, { type: 'goal', goal: g });
      const p = pending as { approvals?: unknown; questions?: unknown } | null;
      for (const a of parseList(p?.approvals, parseApproval)) s = applyMadEvent(s, { type: 'approval', approval: a });
      for (const q of parseList(p?.questions, parseQuestion)) s = applyMadEvent(s, { type: 'question', question: q });
      s = applyMadEvent(s, { type: 'kb', collections: parseList(kb, parseCollection) });
      this.state = s;
      this.agents = parseList(agents, parseAgent);
    });
    const selected = this.selectedGoalId;
    if (reset && selected) {
      if (this.state.goals.some((g) => g.id === selected)) await this.select(selected);
      else if (this.view === 'goal') this.compose();
    }
  }

  dispose(): void {
    this.#unsubscribe?.();
    this.#unsubscribe = null;
  }

  handle(raw: unknown): void {
    const e = parseMadEvent(raw);
    if (!e) return;
    const before = this.state.remote.state;
    this.state = applyMadEvent(this.state, e);
    if (e.type === 'remote' && e.state !== before && (e.state === 'connected' || e.state === 'off')) {
      void this.refresh(true);
    }
    if (e.type === 'done') this.lastFinished = { id: e.goalId, ok: e.state === 'done', at: this.#now() };
    if (e.type === 'plan' && e.goalId === this.selectedGoalId && this.tab !== 'plan') this.tab = 'plan';
    if (e.type === 'done' && e.goalId === this.selectedGoalId && e.state === 'done') this.tab = 'answer';
  }

  async #guard(f: () => Promise<void>): Promise<void> {
    this.error = null;
    try {
      await f();
    } catch (e) {
      this.error = e instanceof Error ? e.message : String(e);
    }
  }

  // ---- composer --------------------------------------------------------------------------

  compose(text = ''): void {
    this.view = 'compose';
    this.selectedGoalId = null;
    if (text) this.draft = text;
  }

  async addFiles(files: File[]): Promise<void> {
    this.attachmentError = null;
    for (const file of files) {
      const result = await readAttachment(file, this.attachments.length, newId('file'));
      if (typeof result === 'string') this.attachmentError = result;
      else this.attachments = [...this.attachments, result];
    }
  }

  removeAttachment(id: string): void {
    this.attachments = this.attachments.filter((a) => a.id !== id);
  }

  get canSubmit(): boolean {
    return !this.busy && this.draft.trim().length > 0;
  }

  async submit(): Promise<void> {
    if (!this.canSubmit) return;
    this.busy = true;
    await this.#guard(async () => {
      const id = await this.#service.submit({
        text: this.draft.trim(),
        attachments: this.attachments.map((a) => ({ name: a.name, text: a.text })),
        projectRoot: this.projectRoot,
        autonomy: this.autonomy,
        budgetUsd: this.budgetUsd,
      });
      this.draft = '';
      this.attachments = [];
      await this.select(id);
    });
    this.busy = false;
  }

  // ---- goal ------------------------------------------------------------------------------

  async select(goalId: string): Promise<void> {
    this.selectedGoalId = goalId;
    this.selectedTaskId = null;
    this.view = 'goal';
    this.preview = null;
    this.audit = [];
    const current = this.state.details[goalId];
    this.tab = current?.answer ? 'answer' : 'plan';
    await this.#guard(async () => {
      const goal = parseGoal(await this.#service.goal(goalId));
      if (goal) {
        this.state = loadGoal(this.state, goal);
        if (goal.answer) this.tab = 'answer';
      }
    });
  }

  selectTask(taskId: string | null): void {
    this.selectedTaskId = this.selectedTaskId === taskId ? null : taskId;
  }

  async setTab(tab: GoalTab): Promise<void> {
    this.tab = tab;
    if (tab === 'audit' && this.selectedGoalId) {
      const id = this.selectedGoalId;
      await this.#guard(async () => {
        this.audit = parseList(await this.#service.audit(id), parseAudit);
      });
    }
  }

  async execute(): Promise<void> {
    const id = this.selectedGoalId;
    if (id) await this.#guard(() => this.#service.execute(id));
  }

  async cancelGoal(): Promise<void> {
    const id = this.selectedGoalId;
    if (id) await this.#guard(() => this.#service.cancelGoal(id));
  }

  async cancelTask(taskId: string): Promise<void> {
    const id = this.selectedGoalId;
    if (id) await this.#guard(() => this.#service.cancelTask(id, taskId));
  }

  async retryTask(taskId: string): Promise<void> {
    const id = this.selectedGoalId;
    if (!id) return;
    await this.#guard(async () => {
      await this.#service.retryTask(id, taskId);
      this.tab = 'plan';
    });
  }

  async deleteGoal(goalId: string): Promise<void> {
    await this.#guard(async () => {
      await this.#service.deleteGoal(goalId);
      if (this.selectedGoalId === goalId) this.compose();
    });
  }

  async approve(approvalId: string, allow: boolean): Promise<void> {
    await this.#guard(async () => {
      await this.#service.approve(approvalId, allow);
    });
  }

  async reply(questionId: string): Promise<void> {
    const text = (this.replies[questionId] ?? '').trim();
    if (!text) return;
    await this.#guard(async () => {
      if (await this.#service.reply(questionId, text)) {
        const { [questionId]: _, ...rest } = this.replies;
        this.replies = rest;
      }
    });
  }

  // ---- artifacts and sources -------------------------------------------------------------

  async openArtifact(artifact: Artifact): Promise<void> {
    const id = this.selectedGoalId;
    if (!id) return;
    await this.#guard(async () => {
      this.preview = { artifact, text: await this.#service.readArtifact(id, artifact.id) };
    });
  }

  closePreview(): void {
    this.preview = null;
  }

  async revealArtifact(artifact: Artifact): Promise<void> {
    const id = this.selectedGoalId;
    if (id) await this.#guard(() => this.#service.revealArtifact(id, artifact.id));
  }

  async saveArtifact(artifact: Artifact): Promise<void> {
    const id = this.selectedGoalId;
    if (!id) return;
    await this.#guard(async () => {
      const dest = await this.#service.pickSavePath(artifact.name);
      if (dest) await this.#service.saveArtifact(id, artifact.id, dest);
    });
  }

  async openSource(e: Evidence): Promise<void> {
    await this.#guard(() => this.#service.openSource(e.root, e.source));
  }

  async openUrl(url: string): Promise<void> {
    if (!/^https?:\/\//.test(url)) return;
    await this.#guard(() => this.#service.openUrl(url));
  }

  // ---- knowledge -------------------------------------------------------------------------

  async reindex(): Promise<void> {
    this.reindexing = true;
    await this.#guard(async () => {
      const list = parseList(await this.#service.kbReindex(), parseCollection);
      this.state = applyMadEvent(this.state, { type: 'kb', collections: list });
    });
    this.reindexing = false;
  }

  async searchKb(): Promise<void> {
    const q = this.kbQuery.trim();
    if (!q) return;
    this.kbSearching = true;
    await this.#guard(async () => {
      this.kbResults = parseList(await this.#service.kbSearch(q, 8), parseHit);
    });
    this.kbSearching = false;
  }

  async removeCollection(id: string): Promise<void> {
    await this.#guard(() => this.#service.kbRemove(id));
  }
}
