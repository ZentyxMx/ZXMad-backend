import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FakeChatService, FakeMadService, FakeSettingsService } from '../../../dev/fakes';
import { ChatViewModel } from '../../chat/viewmodel/ChatViewModel.svelte';
import { SettingsViewModel } from '../../settings/viewmodel/SettingsViewModel.svelte';
import { MadViewModel } from './MadViewModel.svelte';

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe('MadViewModel', () => {
  it('runs a scripted multi-agent RAG goal and shows the cited answer', async () => {
    const service = new FakeMadService();
    const vm = new MadViewModel(service);
    await vm.init();
    expect(vm.agents.length).toBeGreaterThan(4);
    expect(vm.state.collections).toHaveLength(2);
    vm.draft = '¿Cómo aprueba permisos MADI?';
    const submitting = vm.submit();
    await vi.advanceTimersByTimeAsync(10);
    await submitting;
    expect(vm.view).toBe('goal');
    expect(vm.selectedGoal?.state).toBe('planning');
    await vi.advanceTimersByTimeAsync(1500);
    expect(vm.selectedGoal?.tasks.map((t) => t.id)).toEqual(['r1', 'r2', 'a1', 'd1']);
    expect(vm.running.map((r) => r.task.id)).toEqual(['r1', 'r2']);
    await vi.advanceTimersByTimeAsync(4000);
    expect(vm.streamingAnswer).toContain('PermissionRequest');
    await vi.advanceTimersByTimeAsync(5000);
    const g = vm.selectedGoal!;
    expect(g.state).toBe('done');
    expect(g.answer).toContain('[S2]');
    expect(g.evidence.map((e) => e.id)).toEqual(['S1', 'S2', 'S3']);
    expect(g.verification?.supported).toBe(2);
    expect(vm.tab).toBe('answer');
    expect(vm.lastFinished?.ok).toBe(true);
    expect(vm.evidenceById('S3')?.source).toContain('madi-hook');
    await vm.setTab('audit');
    expect(vm.audit.length).toBe(2);
    vm.kbQuery = 'aprobaciones';
    await vm.searchKb();
    expect(vm.kbResults[0]?.source).toBe('CLAUDE.md');
    vm.dispose();
  });

  it('ignores malformed events and validates the composer', async () => {
    const vm = new MadViewModel(new FakeMadService());
    vm.handle({ type: 'goal', goal: { id: 1 } });
    vm.handle('<script>');
    expect(vm.state.goals).toHaveLength(0);
    expect(vm.canSubmit).toBe(false);
    vm.draft = '  ';
    await vm.submit();
    expect(vm.selectedGoalId).toBeNull();
  });

  it('reloads from scratch when MAD moves to the server', async () => {
    const service = new FakeMadService();
    const vm = new MadViewModel(service);
    await vm.init();
    expect(vm.onServer).toBe(false);
    vm.handle({ type: 'goal', goal: { id: 'g-local', title: 'local', state: 'done', autonomy: 'assistant', createdAt: 1, updatedAt: 1, spentUsd: 0, budgetUsd: 2, tasks: 0, done: 0, failed: 0, error: null } });
    expect(vm.state.goals.map((g) => g.id)).toEqual(['g-local']);
    service.push({ type: 'remote', state: 'connected', url: 'https://mad.example.com', who: 'Ana · Finanzas' });
    await vi.advanceTimersByTimeAsync(10);
    expect(vm.onServer).toBe(true);
    expect(vm.remote.who).toBe('Ana · Finanzas');
    expect(vm.state.goals.some((g) => g.id === 'g-local')).toBe(false);
    expect(vm.agents.length).toBeGreaterThan(4);
    service.push({ type: 'remote', state: 'offline', url: 'https://mad.example.com', who: null });
    expect(vm.remote.state).toBe('offline');
    expect(vm.onServer).toBe(true);
    vm.dispose();
  });
});

describe('ChatViewModel', () => {
  it('streams a reply and grows the inflow', async () => {
    const vm = new ChatViewModel(new FakeChatService(), () => Date.now());
    vm.draft = 'hola';
    const sending = vm.send();
    expect(vm.streaming).toBe(true);
    await vi.advanceTimersByTimeAsync(2000);
    await sending;
    const reply = vm.messages[1]!;
    expect(reply.status).toBe('done');
    expect(reply.text).toContain('MADI');
    expect(reply.provider).toBe('nvidia');
    expect(vm.inflow.level).toBeGreaterThan(0);
    expect(vm.lastUserText()).toBe('hola');
  });
});

describe('SettingsViewModel', () => {
  it('loads, reorders providers and stores keys without keeping them', async () => {
    const service = new FakeSettingsService();
    const saved: string[] = [];
    const vm = new SettingsViewModel(service, (s) => saved.push(s.locale));
    await vm.load();
    expect(vm.ready('nvidia')).toBe(true);
    await vm.moveProvider('chat', 'nvidia', -1);
    expect(vm.settings?.router.chat.order[0]).toBe('nvidia');
    vm.drafts = { anthropic_api_key: 'sk-ant-1234567890' };
    await vm.saveSecret('anthropic_api_key');
    expect(vm.hasSecret('anthropic_api_key')).toBe(true);
    expect(vm.drafts.anthropic_api_key).toBe('');
    await vm.setMad('semanticSearch', false);
    expect(service.settings.mad.semanticSearch).toBe(false);
    await vm.addFolder();
    expect(vm.settings?.projectRoots).toHaveLength(2);
    expect(saved.length).toBeGreaterThan(1);
  });

  it('only enables the MAD server on a safe address', async () => {
    const service = new FakeSettingsService();
    const vm = new SettingsViewModel(service);
    await vm.load();
    await vm.setServer({ url: 'http://10.0.0.5:8080' });
    expect(vm.serverError).toBe('settings.serverUrl_insecure');
    await vm.setServer({ enabled: true });
    expect(service.settings.mad.server.enabled).toBe(false);
    await vm.setServer({ url: ' https://mad.example.com ', enabled: true });
    expect(vm.serverError).toBeNull();
    expect(service.settings.mad.server).toEqual({ enabled: true, url: 'https://mad.example.com' });
  });
});
