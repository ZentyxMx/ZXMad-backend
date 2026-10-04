import type { ProviderStatus, SecretKey, SecretStatus, Settings, TextModel } from './types';

export interface SettingsService {
  get(): Promise<Settings>;
  save(settings: Settings): Promise<Settings>;
  secrets(): Promise<SecretStatus[]>;
  setSecret(key: SecretKey, value: string): Promise<void>;
  deleteSecret(key: SecretKey): Promise<void>;
  providers(): Promise<ProviderStatus[]>;
  textModels(): Promise<TextModel[]>;
  /** Native folder picker. `null` when the user cancels. */
  pickFolder(): Promise<string | null>;
}
