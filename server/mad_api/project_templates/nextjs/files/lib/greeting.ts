/** Business logic lives in lib/: pure where possible, tested next to it. */
export function greeting(name: string): string {
  const who = name.trim() || 'mundo';
  return `Hola, ${who}`;
}
