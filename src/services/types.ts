// Data shapes shared with the Rust side (serde camelCase). Kept free of any Tauri import.

export type ProviderId = 'anthropic' | 'nvidia' | 'openai' | 'gemini';
export const PROVIDERS: readonly ProviderId[] = ['anthropic', 'nvidia', 'openai', 'gemini'];

export type Locale = 'es' | 'en';
export type Theme = 'system' | 'light' | 'dark';
export type Purpose = 'chat' | 'plan' | 'work' | 'code';
export const PURPOSES: readonly Purpose[] = ['chat', 'plan', 'work', 'code'];

export type ProviderModels = Record<ProviderId, string | null>;

export interface RouteSettings {
  order: ProviderId[];
  models: ProviderModels;
}

export type Router = Record<Purpose, RouteSettings>;

export type Autonomy = 'advisor' | 'assistant' | 'autonomous';

export interface MadSettings {
  autonomy: Autonomy;
  goalBudgetUsd: number;
  dailyBudgetUsd: number;
  concurrency: number;
  maxTasks: number;
  maxRounds: number;
  maxRetries: number;
  taskTimeoutSecs: number;
  semanticSearch: boolean;
  rerank: boolean;
  verify: boolean;
}

export interface Settings {
  locale: Locale;
  theme: Theme;
  router: Router;
  projectRoots: string[];
  mad: MadSettings;
}

export type SecretKey =
  | 'anthropic_api_key'
  | 'openai_api_key'
  | 'gemini_api_key'
  | 'nvidia_api_key'
  | 'nvidia_media_api_key';

export const SECRET_KEYS: readonly SecretKey[] = [
  'anthropic_api_key',
  'nvidia_api_key',
  'nvidia_media_api_key',
  'openai_api_key',
  'gemini_api_key',
];

export interface SecretStatus {
  key: SecretKey;
  present: boolean;
}

export interface ProviderStatus {
  provider: ProviderId;
  ready: boolean;
}

export interface TextModel {
  id: string;
  provider: ProviderId;
  label: string;
  inputUsd: number;
  outputUsd: number;
}

export interface Usage {
  inputTokens: number;
  outputTokens: number;
  cacheReadTokens: number;
  cacheWriteTokens: number;
}

export const ZERO_USAGE: Usage = { inputTokens: 0, outputTokens: 0, cacheReadTokens: 0, cacheWriteTokens: 0 };
