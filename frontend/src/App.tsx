import ChatPage from './ChatPage';
import OpsConsole from './OpsConsole';

export default function App() {
  const path = window.location.pathname;

  if (path.startsWith('/chat/')) {
    const token = decodeURIComponent(path.slice('/chat/'.length).replace(/\/+$/, ''));
    return <ChatPage token={token} />;
  }
  if (path === '/ops' || path.startsWith('/ops/')) {
    return <OpsConsole />;
  }
  return (
    <main className="flex min-h-screen items-center justify-center bg-midnight p-6">
      <section className="w-full max-w-xl rounded-xl border border-line bg-surface p-8">
        <p className="text-sm font-medium tracking-wide text-neutral-400">DELLIVERY NDR AGENT</p>
        <h1 className="mt-2 text-3xl font-semibold text-white">Failed COD delivery rescue</h1>
        <p className="mt-3 text-neutral-300">
          Customer chat lives at <code className="text-white">/chat/&lt;token&gt;</code>. The operations console lives
          at <code className="text-white">/ops</code>.
        </p>
        <a
          href="/ops"
          className="mt-6 inline-flex items-center gap-2 rounded-md bg-lime px-3 py-1.5 text-sm font-semibold text-black"
        >
          Open ops console
        </a>
      </section>
    </main>
  );
}
