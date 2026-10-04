<script lang="ts">
  // Composition root: the only place that knows which service implementations run.
  import { onDestroy, onMount } from 'svelte';
  import Shell from './Shell.svelte';
  import { FakeChatService, FakeMadService, FakeSettingsService } from './dev/fakes';
  import { i18n } from './lib/i18n.svelte';
  import { ChatViewModel } from './panels/chat/viewmodel/ChatViewModel.svelte';
  import { MadViewModel } from './panels/mad/viewmodel/MadViewModel.svelte';
  import { SettingsViewModel } from './panels/settings/viewmodel/SettingsViewModel.svelte';
  import { tauriChat, tauriMad, tauriSettings } from './services/tauri';
  import type { Settings } from './services/types';

  const inTauri = typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window;
  const services = inTauri
    ? { settings: tauriSettings, chat: tauriChat, mad: tauriMad }
    : { settings: new FakeSettingsService(), chat: new FakeChatService(), mad: new FakeMadService() };

  function applySettings(s: Settings) {
    i18n.locale = s.locale;
    const root = document.documentElement;
    if (s.theme === 'system') delete root.dataset.theme;
    else root.dataset.theme = s.theme;
    root.lang = s.locale;
  }

  const settings = new SettingsViewModel(services.settings, applySettings);
  const chat = new ChatViewModel(services.chat);
  const mad = new MadViewModel(services.mad);

  onMount(() => {
    void settings.load();
    void mad.init();
  });
  onDestroy(() => mad.dispose());
</script>

<Shell {settings} {chat} {mad} demo={!inTauri} />
