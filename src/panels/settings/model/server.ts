// Checks on the MAD server address, mirrored from Rust (`mad/remote.rs::base_url`).

export type ServerUrlProblem = 'invalid' | 'insecure';

function isLoopback(host: string): boolean {
  const h = host.replace(/^\[|\]$/g, '').toLowerCase();
  return h === 'localhost' || h === '::1' || /^127\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(h);
}

/** `null` when the URL can be used: https, or plain http only on this machine. */
export function serverUrlProblem(raw: string): ServerUrlProblem | null {
  let url: URL;
  try {
    url = new URL(raw.trim());
  } catch {
    return 'invalid';
  }
  if (url.username || url.password || url.search || url.hash || !url.hostname) return 'invalid';
  if (url.protocol === 'https:') return null;
  if (url.protocol === 'http:') return isLoopback(url.hostname) ? null : 'insecure';
  return 'invalid';
}
