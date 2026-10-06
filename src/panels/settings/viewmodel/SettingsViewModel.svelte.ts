import type { SettingsService } from '../../../services/SettingsService';
import { serverUrlProblem } from '../model/server';
import {
  PROVIDERS,
  type MadSettings,
  type ProviderId,
  type ProviderStatus,
  type Purpose,
  type SecretKey,
  type SecretStatus,
  type ServerSettings,
  type Settings,
  type TextModel,
} from '../../../services/types';

export class SettingsViewModel {
  settings = $state<Settings | null>(null);
  secrets = $state<SecretStatus[]>([]);
  providers = $state<ProviderStatus[]>([]);
  models = $state<TextModel[]>([]);
  drafts = $state<Partial<Record<SecretKey, string>>>({});
  saving = $state(false);
  error = $state<string | null>(null);
  notice = $state<string | null>(null);

  #service: SettingsService;
  #onSaved: (s: Settings) => void;

  constructor(service: SettingsService, onSaved: (s: Settings) => void = () => {}) {
    this.#service = service;
    this.#onSaved = onSaved;
  }

  async load(): Promise<void> {
    try {
      const [settings, secrets, providers, models] = await Promise.all([
        this.#service.get(),
        this.#service.secrets(),
        this.#service.providers(),
        this.#service.textModels(),
      ]);
      this.settings = settings;
      this.secrets = secrets;
      this.providers = providers;
      this.models = models;
      this.#onSaved(settings);
    } catch (e) {
      this.error = message(e);
    }
  }

  hasSecret(key: SecretKey): boolean {
    return this.secrets.some((s) => s.key === key && s.present);
  }

  ready(provider: ProviderId): boolean {
    return this.providers.some((p) => p.provider === provider && p.ready);
  }

  modelsOf(provider: ProviderId): TextModel[] {
    return this.models.filter((m) => m.provider === provider);
  }

  async #save(change: (s: Settings) => Settings): Promise<void> {
    if (!this.settings) return;
    this.saving = true;
    this.error = null;
    try {
      const saved = await this.#service.save(change($state.snapshot(this.settings) as Settings));
      this.settings = saved;
      this.#onSaved(saved);
    } catch (e) {
      this.error = message(e);
    } finally {
      this.saving = false;
    }
  }

  async saveSecret(key: SecretKey): Promise<void> {
    const value = (this.drafts[key] ?? '').trim();
    if (!value) return;
    this.error = null;
    try {
      await this.#service.setSecret(key, value);
      this.drafts = { ...this.drafts, [key]: '' };
      this.secrets = await this.#service.secrets();
      this.providers = await this.#service.providers();
      this.notice = 'settings.keySaved';
    } catch (e) {
      this.error = message(e);
    }
  }

  async deleteSecret(key: SecretKey): Promise<void> {
    try {
      await this.#service.deleteSecret(key);
      this.secrets = await this.#service.secrets();
      this.providers = await this.#service.providers();
    } catch (e) {
      this.error = message(e);
    }
  }

  async moveProvider(purpose: Purpose, provider: ProviderId, delta: -1 | 1): Promise<void> {
    await this.#save((s) => {
      const order = [...s.router[purpose].order];
      const i = order.indexOf(provider);
      const j = i + delta;
      if (i < 0 || j < 0 || j >= order.length) return s;
      [order[i], order[j]] = [order[j] as ProviderId, order[i] as ProviderId];
      return { ...s, router: { ...s.router, [purpose]: { ...s.router[purpose], order } } };
    });
  }

  async setModel(purpose: Purpose, provider: ProviderId, model: string): Promise<void> {
    await this.#save((s) => ({
      ...s,
      router: {
        ...s.router,
        [purpose]: { ...s.router[purpose], models: { ...s.router[purpose].models, [provider]: model } },
      },
    }));
  }

  async addFolder(): Promise<void> {
    const folder = await this.#service.pickFolder();
    if (!folder) return;
    await this.#save((s) => ({ ...s, projectRoots: s.projectRoots.includes(folder) ? s.projectRoots : [...s.projectRoots, folder] }));
  }

  async removeFolder(folder: string): Promise<void> {
    await this.#save((s) => ({ ...s, projectRoots: s.projectRoots.filter((r) => r !== folder) }));
  }

  async setMad<K extends keyof MadSettings>(key: K, value: MadSettings[K]): Promise<void> {
    await this.#save((s) => ({ ...s, mad: { ...s.mad, [key]: value } }));
  }

  /** i18n key of the problem with the server URL being edited, if any. */
  serverError = $state<string | null>(null);

  async setServer(patch: Partial<ServerSettings>): Promise<void> {
    if (!this.settings) return;
    const next = { ...this.settings.mad.server, ...patch };
    next.url = next.url.trim();
    const problem = next.url ? serverUrlProblem(next.url) : next.enabled ? 'invalid' : null;
    this.serverError = problem && `settings.serverUrl_${problem}`;
    if (problem && next.enabled) return;
    await this.#save((s) => ({ ...s, mad: { ...s.mad, server: next } }));
  }

  async setLocale(locale: Settings['locale']): Promise<void> {
    await this.#save((s) => ({ ...s, locale }));
  }

  async setTheme(theme: Settings['theme']): Promise<void> {
    await this.#save((s) => ({ ...s, theme }));
  }

  get readyCount(): number {
    return PROVIDERS.filter((p) => this.ready(p)).length;
  }
}

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}
