import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, api, shortTime } from './api';

type ChatMessage = {
  sender: string;
  text: string;
  direction: string;
  created_at: string;
};

type ChatView = {
  conversation_id: string;
  awb: string;
  state: string;
  language: string;
  brand: string | null;
  messages: ChatMessage[];
  closed: boolean;
};

const STATE_LABEL: Record<string, string> = {
  NEW: 'Starting',
  AWAITING_REPLY: 'Open',
  COLLECTING: 'Open',
  AWAITING_CONFIRMATION: 'Waiting for your confirmation',
  EXECUTING: 'Updating your request',
  REMINDER_SENT: 'Open',
  HUMAN: 'An agent is replying',
  RESOLVED: 'Closed',
  RTO_CONFIRMED: 'Closed',
  OPTED_OUT: 'Closed',
  CLOSED_POLITELY: 'Closed',
  HANDED_TO_OPS: 'Closed',
  PENDING_OPS: 'Closed',
};

export default function ChatPage({ token }: { token: string }) {
  const [view, setView] = useState<ChatView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [text, setText] = useState('');
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const load = useCallback(async () => {
    try {
      const data = await api<ChatView>(`/api/chat/${encodeURIComponent(token)}`);
      setView(data);
      setError(null);
    } catch (e) {
      if (e instanceof ApiError) setError(e.message);
      else setError('Cannot load this chat.');
    }
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (view?.closed) return;
    const id = window.setInterval(() => void load(), 4000);
    return () => window.clearInterval(id);
  }, [load, view?.closed]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [view?.messages.length]);

  async function send() {
    const trimmed = text.trim();
    if (!trimmed || sending) return;
    setSending(true);
    setSendError(null);
    try {
      await api(`/api/chat/${encodeURIComponent(token)}/messages`, {
        method: 'POST',
        body: { text: trimmed },
      });
      setText('');
      await load();
    } catch (e) {
      setSendError(e instanceof ApiError ? e.message : 'Message not sent. Try again.');
    } finally {
      setSending(false);
    }
  }

  if (error) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-midnight p-6">
        <section className="w-full max-w-md rounded-xl border border-line bg-surface p-6 text-center">
          <h1 className="text-lg font-semibold text-white">Chat not available</h1>
          <p className="mt-2 text-sm text-neutral-300">{error}</p>
        </section>
      </main>
    );
  }

  if (!view) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-midnight p-6">
        <p className="text-sm text-neutral-300">Loading chat...</p>
      </main>
    );
  }

  return (
    <main className="flex min-h-screen justify-center bg-midnight">
      <section className="flex h-screen w-full max-w-xl flex-col border-x border-line bg-surface">
        <header className="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
          <div className="min-w-0">
            <h1 className="truncate text-base font-semibold text-white">{view.brand ?? 'Delivery support'}</h1>
            <p className="truncate text-xs text-neutral-400">Order {view.awb}</p>
          </div>
          <span className="shrink-0 rounded-full border border-line px-2.5 py-1 text-xs text-neutral-200">
            {STATE_LABEL[view.state] ?? view.state}
          </span>
        </header>

        <div className="flex-1 space-y-2 overflow-y-auto px-4 py-4">
          {view.messages.map((m, i) => {
            const out = m.direction === 'out';
            return (
              <div key={`${m.created_at}-${i}`} className={`flex ${out ? 'justify-end' : 'justify-start'}`}>
                <div
                  className={
                    out
                      ? 'max-w-[80%] rounded-2xl rounded-br-sm bg-lime px-3.5 py-2 text-sm text-black'
                      : 'max-w-[80%] rounded-2xl rounded-bl-sm border border-line bg-midnight px-3.5 py-2 text-sm text-white'
                  }
                >
                  <p className="whitespace-pre-wrap break-words">{m.text}</p>
                  <p className={`mt-1 text-[10px] ${out ? 'text-black/60' : 'text-neutral-400'}`}>
                    {m.sender === 'operator' ? 'Support - ' : ''}
                    {shortTime(m.created_at)}
                  </p>
                </div>
              </div>
            );
          })}
          <div ref={bottomRef} />
        </div>

        {view.closed ? (
          <footer className="border-t border-line px-4 py-4">
            <p className="text-center text-sm text-neutral-300">This chat is closed. You cannot send more messages.</p>
          </footer>
        ) : (
          <footer className="border-t border-line px-4 py-3">
            {sendError && (
              <p role="alert" className="mb-2 text-xs text-red-400">
                {sendError}
              </p>
            )}
            <form
              className="flex items-end gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                void send();
              }}
            >
              <label htmlFor="chat-input" className="sr-only">
                Your message
              </label>
              <textarea
                id="chat-input"
                value={text}
                onChange={(e) => setText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    void send();
                  }
                }}
                rows={1}
                maxLength={4000}
                placeholder="Type your message"
                className="min-h-10 flex-1 resize-none rounded-lg border border-line bg-midnight px-3 py-2 text-sm text-white placeholder:text-neutral-500 focus:border-lime focus:outline-none"
              />
              <button
                type="submit"
                disabled={sending || !text.trim()}
                className="rounded-lg bg-lime px-4 py-2 text-sm font-semibold text-black disabled:opacity-50"
              >
                {sending ? 'Sending' : 'Send'}
              </button>
            </form>
          </footer>
        )}
      </section>
    </main>
  );
}
