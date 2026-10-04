import { describe, expect, it } from 'vitest';
import { baseName, formatBytes, formatDuration, formatTokens, formatUsd } from './format';

describe('format', () => {
  it('money', () => {
    expect(formatUsd(1.5, 'en')).toBe('$1.50');
    expect(formatUsd(0.0042, 'en')).toBe('$0.0042');
    expect(formatUsd(Number.NaN, 'en')).toBe('—');
  });

  it('tokens, durations, bytes and names', () => {
    expect(formatTokens({ inputTokens: 900, outputTokens: 50, cacheReadTokens: 0, cacheWriteTokens: 0 })).toBe('950');
    expect(formatTokens({ inputTokens: 12_400, outputTokens: 0, cacheReadTokens: 0, cacheWriteTokens: 0 })).toBe('12k');
    expect(formatDuration(42_000)).toBe('42 s');
    expect(formatDuration(125_000)).toBe('2 min 5 s');
    expect(formatBytes(2048)).toBe('2.0 KB');
    expect(baseName('C:\\Users\\a\\proyecto')).toBe('proyecto');
    expect(baseName('/home/a/x/')).toBe('x');
  });
});
