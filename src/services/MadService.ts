import type { Autonomy } from './types';

export interface MadSubmitInput {
  text: string;
  attachments: { name: string; text: string }[];
  projectRoot: string | null;
  autonomy: Autonomy | null;
  budgetUsd: number | null;
}

/** Results are `unknown`: the view model validates everything it receives. */
export interface MadService {
  submit(input: MadSubmitInput): Promise<string>;
  goals(): Promise<unknown>;
  goal(goalId: string): Promise<unknown>;
  pending(): Promise<unknown>;
  agents(): Promise<unknown>;
  execute(goalId: string): Promise<void>;
  cancelGoal(goalId: string): Promise<void>;
  cancelTask(goalId: string, taskId: string): Promise<void>;
  retryTask(goalId: string, taskId: string): Promise<void>;
  reply(questionId: string, text: string): Promise<boolean>;
  approve(approvalId: string, allow: boolean): Promise<boolean>;
  deleteGoal(goalId: string): Promise<void>;
  audit(goalId: string): Promise<unknown>;
  readArtifact(goalId: string, artifactId: string): Promise<string>;
  revealArtifact(goalId: string, artifactId: string): Promise<void>;
  saveArtifact(goalId: string, artifactId: string, dest: string): Promise<void>;
  pickSavePath(defaultName: string): Promise<string | null>;
  openSource(root: string, source: string): Promise<void>;
  openUrl(url: string): Promise<void>;
  kbList(): Promise<unknown>;
  kbReindex(): Promise<unknown>;
  kbSearch(query: string, k: number): Promise<unknown>;
  kbRemove(id: string): Promise<void>;
  /** Connection to the organization's MAD server (`state: 'off'` when MAD runs here). */
  remoteStatus(): Promise<unknown>;
  /** Subscribes to `madi:mad`; resolves to an unsubscribe function. */
  subscribe(handler: (event: unknown) => void): Promise<() => void>;
}
