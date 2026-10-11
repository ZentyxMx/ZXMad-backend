import { describe, expect, it } from 'vitest';
import { greeting } from './greeting.js';

describe('greeting', () => {
  it('greets by name, or the world', () => {
    expect(greeting('Ana')).toBe('Hola, Ana');
    expect(greeting('  ')).toBe('Hola, mundo');
  });
});
