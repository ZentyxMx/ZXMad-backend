/** Business logic lives in src/lib/server: pure where possible, tested next to it. */
export function greeting(name: string): string {
  const who = name.trim() || 'mundo';
  return `Hola, ${who}`;
}
