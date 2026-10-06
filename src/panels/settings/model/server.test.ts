import { describe, expect, it } from 'vitest';
import { serverUrlProblem } from './server';

describe('serverUrlProblem', () => {
  it('accepts https and loopback http', () => {
    expect(serverUrlProblem('https://mad.example.com')).toBeNull();
    expect(serverUrlProblem(' https://mad.example.com/api/ ')).toBeNull();
    expect(serverUrlProblem('http://127.0.0.1:8080')).toBeNull();
    expect(serverUrlProblem('http://localhost:8080')).toBeNull();
    expect(serverUrlProblem('http://[::1]:8080')).toBeNull();
  });

  it('refuses plain http on the network and odd URLs', () => {
    expect(serverUrlProblem('http://10.0.0.5:8080')).toBe('insecure');
    expect(serverUrlProblem('https://user:pw@mad.example.com')).toBe('invalid');
    expect(serverUrlProblem('https://mad.example.com/?x=1')).toBe('invalid');
    expect(serverUrlProblem('ftp://mad.example.com')).toBe('invalid');
    expect(serverUrlProblem('mad.example.com')).toBe('invalid');
  });
});
