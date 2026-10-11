import { greeting } from '@/lib/greeting';

export default function Home() {
  return (
    <main>
      <h1>{greeting('{{name}}')}</h1>
    </main>
  );
}
