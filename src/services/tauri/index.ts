// Tauri implementations of the services. Only App.svelte imports this module.

import { Channel, invoke } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';
import { open, save } from '@tauri-apps/plugin-dialog';
import { openUrl } from '@tauri-apps/plugin-opener';
import type { ChatInput, ChatService } from '../ChatService';
import type { MadService, MadSubmitInput } from '../MadService';
import type { SettingsService } from '../SettingsService';
import type { ProviderStatus, SecretKey, SecretStatus, Settings, TextModel } from '../types';

export const tauriSettings: SettingsService = {
  get: () => invoke<Settings>('settings_get'),
  save: (settings) => invoke<Settings>('settings_save', { settings }),
  secrets: () => invoke<SecretStatus[]>('secrets_status'),
  setSecret: (key: SecretKey, value: string) => invoke<void>('secret_set', { key, value }),
  deleteSecret: (key: SecretKey) => invoke<void>('secret_delete', { key }),
  providers: () => invoke<ProviderStatus[]>('providers_status'),
  textModels: () => invoke<TextModel[]>('catalog_text_models'),
  pickFolder: async () => {
    const picked = await open({ directory: true, multiple: false });
    return typeof picked === 'string' ? picked : null;
  },
};

export const tauriChat: ChatService = {
  send: async (input: ChatInput, onEvent) => {
    const channel = new Channel<unknown>();
    channel.onmessage = onEvent;
    await invoke<void>('chat_send', { input, onEvent: channel });
  },
  cancel: (id) => invoke<void>('chat_cancel', { id }),
};

export const tauriMad: MadService = {
  submit: (input: MadSubmitInput) => invoke<string>('mad_submit', { input }),
  goals: () => invoke('mad_goals'),
  goal: (goalId) => invoke('mad_goal', { goalId }),
  pending: () => invoke('mad_pending'),
  agents: () => invoke('mad_agents'),
  execute: (goalId) => invoke('mad_execute', { goalId }),
  cancelGoal: (goalId) => invoke('mad_cancel_goal', { goalId }),
  cancelTask: (goalId, taskId) => invoke('mad_cancel_task', { goalId, taskId }),
  retryTask: (goalId, taskId) => invoke('mad_retry_task', { goalId, taskId }),
  reply: (questionId, text) => invoke<boolean>('mad_reply', { questionId, text }),
  approve: (approvalId, allow) => invoke<boolean>('mad_approve', { approvalId, allow }),
  deleteGoal: (goalId) => invoke('mad_delete_goal', { goalId }),
  audit: (goalId) => invoke('mad_audit', { goalId }),
  readArtifact: (goalId, artifactId) => invoke<string>('mad_artifact_read', { goalId, artifactId }),
  revealArtifact: (goalId, artifactId) => invoke('mad_artifact_reveal', { goalId, artifactId }),
  saveArtifact: (goalId, artifactId, dest) => invoke('mad_artifact_save', { goalId, artifactId, dest }),
  pickSavePath: async (defaultName) => (await save({ defaultPath: defaultName })) ?? null,
  openSource: (root, source) => invoke('mad_open_source', { root, source }),
  openUrl: (url) => openUrl(url),
  kbList: () => invoke('kb_list'),
  kbReindex: () => invoke('kb_reindex'),
  kbSearch: (query, k) => invoke('kb_search', { query, k }),
  kbRemove: (id) => invoke('kb_remove', { id }),
  remoteStatus: () => invoke('mad_remote_status'),
  subscribe: (handler) => listen<unknown>('madi:mad', (e) => handler(e.payload)),
};
