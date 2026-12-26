import { useCallback, useEffect, useState } from 'react';
import { ApiError, api, shortTime } from './api';

type OpsUser = { id: string; email: string; role: string; brand_ids: string[] };
type Session = { token: string; csrf: string; user: OpsUser };

type ConversationSummary = {
  id: string;
  awb: string;
  brand_id: string | null;
  brand: string | null;
  state: string;
  language: string;
  reason_code: string | null;
  customer_name: string;
  customer_phone: string;
  city: string | null;
  pincode: string;
  needs_attention: boolean;
  attention_reason: string | null;
  outcome_action: string | null;
  closed_reason: string | null;
  reminder_sent_at: string | null;
  last_activity_at: string | null;
  created_at: string | null;
  version: number;
};

type ChatMsg = { id: string; direction: string; sender: string; text: string; language: string | null; created_at: string | null };
type TimelineItem = { id: number; kind: string; actor: string | null; summary: string; data: unknown; created_at: string | null };
type WriteItem = { id: string; action: string; status: string; verified: boolean; reconciled: boolean; attempts: number; error_code: string | null; created_at: string | null; verified_at: string | null };

type ConversationDetail = ConversationSummary & {
  address_line1: string;
  landmark: string;
  payment_mode: string | null;
  cod_amount: number | null;
  outcome_payload: Record<string, string> | null;
  outcome_confirmed_at: string | null;
  messages: ChatMsg[];
  timeline: TimelineItem[];
  writes: WriteItem[];
};

type Metrics = {
  generated_at: string;
  totals: Record<string, number | null>;
  by_state: Record<string, number>;
  definitions: Record<string, string>;
};

type Brand = {
  id: string;
  name: string;
  tone: string;
  allowed_actions: string[];
  languages: string[];
  reminder_delay_minutes: number;
  is_active: boolean;
};

const SESSION_KEY = 'ops_session';
const STATES = [
  'NEW',
  'AWAITING_REPLY',
  'COLLECTING',
  'AWAITING_CONFIRMATION',
  'EXECUTING',
  'REMINDER_SENT',
  'HUMAN',
  'PENDING_OPS',
  'HANDED_TO_OPS',
  'RESOLVED',
  'RTO_CONFIRMED',
  'OPTED_OUT',
  'CLOSED_POLITELY',
];
const CLOSED = new Set(['RESOLVED', 'RTO_CONFIRMED', 'OPTED_OUT', 'CLOSED_POLITELY']);
const ACTIONS = ['reattempt', 'address_update', 'prepaid', 'rto', 'opt_out'];
const ACTION_LABEL: Record<string, string> = {
  reattempt: 'Schedule reattempt',
  address_update: 'Update address',
  prepaid: 'Switch to prepaid',
  rto: 'Confirm RTO',
  opt_out: 'Opt out customer',
};
const LANGS = ['en', 'hi', 'hinglish', 'ta'];

function loadSession(): Session | null {
  try {
    const raw = sessionStorage.getItem(SESSION_KEY);
    return raw ? (JSON.parse(raw) as Session) : null;
  } catch {
    return null;
  }
}

function StatusChip({ state }: { state: string }) {
  const closed = CLOSED.has(state);
  return (
    <span
      className={
        closed
          ? 'inline-flex items-center gap-1.5 rounded-full border border-line px-2.5 py-0.5 text-xs text-neutral-300'
          : state === 'HUMAN'
            ? 'inline-flex items-center gap-1.5 rounded-full bg-lime px-2.5 py-0.5 text-xs font-semibold text-black'
            : 'inline-flex items-center gap-1.5 rounded-full border border-neutral-500 px-2.5 py-0.5 text-xs text-white'
      }
    >
      <span aria-hidden="true">{closed ? '\u2713' : state === 'HUMAN' ? '\u25CF' : '\u25CB'}</span>
      {state.replaceAll('_', ' ').toLowerCase()}
    </span>
  );
}

function errText(e: unknown): string {
  if (e instanceof ApiError) return `${e.message} (${e.code})`;
  return 'Request failed.';
}

// --- Login -----------------------------------------------------------------

function LoginForm({ onLogin }: { onLogin: (s: Session) => void }) {
  const [mode, setMode] = useState<'login' | 'reset'>('login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [resetKey, setResetKey] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const inputCls =
    'mt-1 w-full rounded-lg border border-line bg-midnight px-3 py-2 text-sm text-white focus:border-lime focus:outline-none';

  function switchMode(next: 'login' | 'reset') {
    setMode(next);
    setError(null);
    setNotice(null);
    setPassword('');
    setResetKey('');
    setNewPassword('');
    setConfirmPassword('');
  }

  async function submitLogin() {
    setBusy(true);
    setError(null);
    try {
      const res = await api<Session>('/api/auth/login', { method: 'POST', body: { email, password } });
      sessionStorage.setItem(SESSION_KEY, JSON.stringify(res));
      onLogin(res);
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  }

  async function submitReset() {
    setError(null);
    setNotice(null);
    if (newPassword.length < 8) {
      setError('The new password must have at least 8 characters.');
      return;
    }
    if (newPassword !== confirmPassword) {
      setError('The new password and the confirmation do not match.');
      return;
    }
    setBusy(true);
    try {
      await api('/api/auth/reset-password', {
        method: 'POST',
        body: { email, reset_key: resetKey, new_password: newPassword },
      });
      setMode('login');
      setPassword('');
      setResetKey('');
      setNewPassword('');
      setConfirmPassword('');
      setNotice('Password reset. Sign in with the new password.');
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-midnight p-6">
      <section className="w-full max-w-sm rounded-xl border border-line bg-surface p-8">
        <p className="text-xs font-medium tracking-wide text-neutral-400">DELLIVERY NDR AGENT</p>
        <h1 className="mt-1 text-2xl font-semibold text-white">
          {mode === 'login' ? 'Ops console sign in' : 'Reset password'}
        </h1>
        {mode === 'reset' && (
          <p className="mt-2 text-sm text-neutral-400">
            Enter the recovery key from the server settings (OPS_RESET_KEY) and choose a new password.
          </p>
        )}
        <form
          className="mt-6 space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (mode === 'login') void submitLogin();
            else void submitReset();
          }}
        >
          <div>
            <label htmlFor="ops-email" className="text-sm text-neutral-200">
              Email
            </label>
            <input
              id="ops-email"
              type="email"
              autoComplete="username"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
              className={inputCls}
            />
          </div>
          {mode === 'login' ? (
            <div>
              <label htmlFor="ops-password" className="text-sm text-neutral-200">
                Password
              </label>
              <input
                id="ops-password"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                className={inputCls}
              />
            </div>
          ) : (
            <>
              <div>
                <label htmlFor="ops-reset-key" className="text-sm text-neutral-200">
                  Recovery key
                </label>
                <input
                  id="ops-reset-key"
                  type="password"
                  autoComplete="off"
                  value={resetKey}
                  onChange={(e) => setResetKey(e.target.value)}
                  required
                  className={inputCls}
                />
              </div>
              <div>
                <label htmlFor="ops-new-password" className="text-sm text-neutral-200">
                  New password (8+ characters)
                </label>
                <input
                  id="ops-new-password"
                  type="password"
                  autoComplete="new-password"
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  required
                  className={inputCls}
                />
              </div>
              <div>
                <label htmlFor="ops-confirm-password" className="text-sm text-neutral-200">
                  Confirm new password
                </label>
                <input
                  id="ops-confirm-password"
                  type="password"
                  autoComplete="new-password"
                  value={confirmPassword}
                  onChange={(e) => setConfirmPassword(e.target.value)}
                  required
                  className={inputCls}
                />
              </div>
            </>
          )}
          {error && (
            <p role="alert" className="text-sm text-red-400">
              {error}
            </p>
          )}
          {notice && (
            <p role="status" className="text-sm text-lime">
              {notice}
            </p>
          )}
          <button
            type="submit"
            disabled={busy}
            className="w-full rounded-lg bg-lime px-4 py-2 text-sm font-semibold text-black disabled:opacity-50"
          >
            {mode === 'login'
              ? busy
                ? 'Signing in'
                : 'Sign in'
              : busy
                ? 'Resetting'
                : 'Reset password'}
          </button>
        </form>
        <div className="mt-4 text-center text-sm">
          {mode === 'login' ? (
            <button type="button" onClick={() => switchMode('reset')} className="text-neutral-300 underline hover:text-white">
              Forgot password?
            </button>
          ) : (
            <button type="button" onClick={() => switchMode('login')} className="text-neutral-300 underline hover:text-white">
              Back to sign in
            </button>
          )}
        </div>
      </section>
    </main>
  );
}

// --- Detail ----------------------------------------------------------------

function ActionForm({
  session,
  conv,
  onDone,
}: {
  session: Session;
  conv: ConversationDetail;
  onDone: () => void;
}) {
  const [action, setAction] = useState('reattempt');
  const [date, setDate] = useState('');
  const [slot, setSlot] = useState('morning');
  const [line1, setLine1] = useState('');
  const [landmark, setLandmark] = useState('');
  const [city, setCity] = useState('');
  const [pincode, setPincode] = useState('');
  const [reason, setReason] = useState('Customer confirmed via ops');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const allowed = ACTIONS;

  function buildPayload(): Record<string, string> {
    if (action === 'reattempt') return { date, slot };
    if (action === 'address_update') return { line1, landmark, city, pincode };
    if (action === 'prepaid') return { mode: 'prepaid' };
    if (action === 'rto') return { reason };
    return {};
  }

  async function run() {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const res = await api<{ status: string; verified: boolean; error_code: string | null }>(
        `/api/ops/conversations/${conv.id}/actions`,
        { method: 'POST', body: { action, payload: buildPayload() }, token: session.token, csrf: session.csrf },
      );
      setResult(
        res.verified
          ? `Verified in TMS (${res.status}).`
          : `Not verified (${res.status}${res.error_code ? `: ${res.error_code}` : ''}). Sent to the attention queue.`,
      );
      onDone();
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="rounded-lg border border-line bg-midnight p-4">
      <h3 className="text-sm font-semibold text-white">Run an action</h3>
      <p className="mt-1 text-xs text-neutral-400">
        The action is validated and written to the TMS. A closed text is not sent to the customer.
      </p>
      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        <div className="sm:col-span-2">
          <label htmlFor="action-kind" className="text-xs text-neutral-300">
            Action
          </label>
          <select
            id="action-kind"
            value={action}
            onChange={(e) => setAction(e.target.value)}
            className="mt-1 w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-white"
          >
            {allowed.map((a) => (
              <option key={a} value={a}>
                {ACTION_LABEL[a] ?? a}
              </option>
            ))}
          </select>
        </div>
        {action === 'reattempt' && (
          <>
            <div>
              <label htmlFor="action-date" className="text-xs text-neutral-300">
                Date
              </label>
              <input
                id="action-date"
                type="date"
                value={date}
                onChange={(e) => setDate(e.target.value)}
                className="mt-1 w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-white"
              />
            </div>
            <div>
              <label htmlFor="action-slot" className="text-xs text-neutral-300">
                Slot
              </label>
              <select
                id="action-slot"
                value={slot}
                onChange={(e) => setSlot(e.target.value)}
                className="mt-1 w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-white"
              >
                <option value="morning">morning</option>
                <option value="afternoon">afternoon</option>
                <option value="evening">evening</option>
              </select>
            </div>
          </>
        )}
        {action === 'address_update' && (
          <>
            <div className="sm:col-span-2">
              <label htmlFor="action-line1" className="text-xs text-neutral-300">
                Address line
              </label>
              <input
                id="action-line1"
                value={line1}
                onChange={(e) => setLine1(e.target.value)}
                className="mt-1 w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-white"
              />
            </div>
            <div>
              <label htmlFor="action-landmark" className="text-xs text-neutral-300">
                Landmark
              </label>
              <input
                id="action-landmark"
                value={landmark}
                onChange={(e) => setLandmark(e.target.value)}
                className="mt-1 w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-white"
              />
            </div>
            <div>
              <label htmlFor="action-city" className="text-xs text-neutral-300">
                City
              </label>
              <input
                id="action-city"
                value={city}
                onChange={(e) => setCity(e.target.value)}
                className="mt-1 w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-white"
              />
            </div>
            <div>
              <label htmlFor="action-pin" className="text-xs text-neutral-300">
                Pincode
              </label>
              <input
                id="action-pin"
                value={pincode}
                onChange={(e) => setPincode(e.target.value)}
                inputMode="numeric"
                maxLength={6}
                className="mt-1 w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-white"
              />
            </div>
          </>
        )}
        {action === 'rto' && (
          <div className="sm:col-span-2">
            <label htmlFor="action-reason" className="text-xs text-neutral-300">
              Reason
            </label>
            <input
              id="action-reason"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              className="mt-1 w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-white"
            />
          </div>
        )}
        {action === 'opt_out' && (
          <p className="text-xs text-neutral-300 sm:col-span-2">
            This opts the customer out in the TMS and closes the conversation.
          </p>
        )}
      </div>
      {error && (
        <p role="alert" className="mt-3 text-sm text-red-400">
          {error}
        </p>
      )}
      {result && (
        <p role="status" className="mt-3 text-sm text-neutral-100">
          {result}
        </p>
      )}
      <button
        type="button"
        disabled={busy}
        onClick={() => void run()}
        className="mt-3 rounded-lg bg-lime px-4 py-2 text-sm font-semibold text-black disabled:opacity-50"
      >
        {busy ? 'Running' : 'Run action'}
      </button>
    </div>
  );
}

function ConversationView({
  session,
  id,
  onChanged,
}: {
  session: Session;
  id: string;
  onChanged: () => void;
}) {
  const [conv, setConv] = useState<ConversationDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reply, setReply] = useState('');
  const [replyBusy, setReplyBusy] = useState(false);
  const [replyError, setReplyError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const data = await api<ConversationDetail>(`/api/ops/conversations/${id}`, { token: session.token });
      setConv(data);
      setError(null);
    } catch (e) {
      setError(errText(e));
    }
  }, [id, session.token]);

  useEffect(() => {
    void load();
  }, [load]);

  async function takeover() {
    if (!conv) return;
    setActionError(null);
    try {
      await api(`/api/ops/conversations/${conv.id}/takeover`, {
        method: 'POST',
        body: { version: conv.version },
        token: session.token,
        csrf: session.csrf,
      });
      await load();
      onChanged();
    } catch (e) {
      setActionError(errText(e));
    }
  }

  async function handback() {
    if (!conv) return;
    setActionError(null);
    try {
      await api(`/api/ops/conversations/${conv.id}/handback`, {
        method: 'POST',
        body: {},
        token: session.token,
        csrf: session.csrf,
      });
      await load();
      onChanged();
    } catch (e) {
      setActionError(errText(e));
    }
  }

  async function sendReply() {
    if (!conv) return;
    const text = reply.trim();
    if (!text) return;
    setReplyBusy(true);
    setReplyError(null);
    try {
      await api(`/api/ops/conversations/${conv.id}/reply`, {
        method: 'POST',
        body: { text },
        token: session.token,
        csrf: session.csrf,
      });
      setReply('');
      await load();
      onChanged();
    } catch (e) {
      setReplyError(errText(e));
    } finally {
      setReplyBusy(false);
    }
  }

  if (error) return <p className="text-sm text-red-400">{error}</p>;
  if (!conv) return <p className="text-sm text-neutral-400">Loading conversation...</p>;

  const isHuman = conv.state === 'HUMAN';
  const isClosed = CLOSED.has(conv.state);

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-line bg-surface p-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold text-white">Order {conv.awb}</h2>
            <p className="text-sm text-neutral-300">
              {conv.brand ?? 'Unknown brand'} - {conv.reason_code ?? 'no reason code'} - {conv.language}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <StatusChip state={conv.state} />
            {!isHuman && !isClosed && (
              <button
                type="button"
                onClick={() => void takeover()}
                className="rounded-lg bg-lime px-3 py-1.5 text-sm font-semibold text-black"
              >
                Take over
              </button>
            )}
            {isHuman && (
              <button
                type="button"
                onClick={() => void handback()}
                className="rounded-lg border border-line px-3 py-1.5 text-sm text-white"
              >
                Hand back to agent
              </button>
            )}
          </div>
        </div>
        {conv.needs_attention && (
          <p className="mt-3 rounded-lg border border-red-500 px-3 py-2 text-sm text-red-300">
            Needs attention: {conv.attention_reason ?? 'review required'}
          </p>
        )}
        {actionError && (
          <p role="alert" className="mt-3 text-sm text-red-400">
            {actionError}
          </p>
        )}
        <dl className="mt-4 grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
          <div>
            <dt className="text-neutral-400">Customer</dt>
            <dd className="text-white">
              {conv.customer_name} - {conv.customer_phone}
            </dd>
          </div>
          <div>
            <dt className="text-neutral-400">Address</dt>
            <dd className="text-white">
              {conv.address_line1}, {conv.landmark}, {conv.city ?? ''} - {conv.pincode}
            </dd>
          </div>
          <div>
            <dt className="text-neutral-400">Payment</dt>
            <dd className="text-white">
              {conv.payment_mode ?? '-'}
              {conv.cod_amount != null ? ` - COD ${conv.cod_amount}` : ''}
            </dd>
          </div>
          <div>
            <dt className="text-neutral-400">Outcome</dt>
            <dd className="text-white">
              {conv.outcome_action ?? '-'}
              {conv.outcome_payload?.slot ? ` (${conv.outcome_payload.slot})` : ''}
              {conv.outcome_confirmed_at ? ` - confirmed ${shortTime(conv.outcome_confirmed_at)}` : ''}
            </dd>
          </div>
        </dl>
      </div>

      {isHuman && (
        <div className="rounded-xl border border-line bg-surface p-4">
          <h3 className="text-sm font-semibold text-white">Reply as operator</h3>
          <p className="mt-1 text-xs text-neutral-400">
            Your message passes the same promise check as agent messages.
          </p>
          <form
            className="mt-3"
            onSubmit={(e) => {
              e.preventDefault();
              void sendReply();
            }}
          >
            <label htmlFor="ops-reply" className="sr-only">
              Reply text
            </label>
            <textarea
              id="ops-reply"
              value={reply}
              onChange={(e) => setReply(e.target.value)}
              rows={3}
              maxLength={4000}
              className="w-full rounded-lg border border-line bg-midnight px-3 py-2 text-sm text-white focus:border-lime focus:outline-none"
            />
            {replyError && (
              <p role="alert" className="mt-2 text-sm text-red-400">
                {replyError}
              </p>
            )}
            <button
              type="submit"
              disabled={replyBusy || !reply.trim()}
              className="mt-2 rounded-lg bg-lime px-4 py-2 text-sm font-semibold text-black disabled:opacity-50"
            >
              {replyBusy ? 'Sending' : 'Send reply'}
            </button>
          </form>
          <div className="mt-4">
            <ActionForm session={session} conv={conv} onDone={() => void load().then(onChanged)} />
          </div>
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        <div className="rounded-xl border border-line bg-surface p-4">
          <h3 className="text-sm font-semibold text-white">Messages (PII masked)</h3>
          <ul className="mt-3 space-y-2">
            {conv.messages.map((m) => (
              <li
                key={m.id}
                className={`rounded-lg px-3 py-2 text-sm ${
                  m.direction === 'out'
                    ? 'border border-line bg-midnight text-white'
                    : 'border border-neutral-500 bg-midnight text-white'
                }`}
              >
                <p className="text-[11px] text-neutral-400">
                  {m.direction === 'in' ? 'Customer' : m.sender === 'operator' ? 'Operator' : 'Agent'} -{' '}
                  {shortTime(m.created_at)}
                </p>
                <p className="mt-0.5 whitespace-pre-wrap break-words">{m.text}</p>
              </li>
            ))}
            {conv.messages.length === 0 && <li className="text-sm text-neutral-400">No messages yet.</li>}
          </ul>
        </div>

        <div className="space-y-4">
          <div className="rounded-xl border border-line bg-surface p-4">
            <h3 className="text-sm font-semibold text-white">Writes to TMS</h3>
            <ul className="mt-3 space-y-2">
              {conv.writes.map((w) => (
                <li key={w.id} className="rounded-lg border border-line bg-midnight px-3 py-2 text-sm">
                  <p className="text-white">
                    {w.action} - {w.status}
                    {w.verified ? ' - verified' : ''}
                    {w.reconciled ? ' - reconciled' : ''}
                  </p>
                  <p className="text-[11px] text-neutral-400">
                    Attempts: {w.attempts}
                    {w.error_code ? ` - error ${w.error_code}` : ''} - {shortTime(w.created_at)}
                  </p>
                </li>
              ))}
              {conv.writes.length === 0 && <li className="text-sm text-neutral-400">No TMS writes yet.</li>}
            </ul>
          </div>

          <div className="rounded-xl border border-line bg-surface p-4">
            <h3 className="text-sm font-semibold text-white">Timeline</h3>
            <ol className="mt-3 space-y-2">
              {conv.timeline.map((t) => (
                <li key={t.id} className="border-l-2 border-line pl-3 text-sm">
                  <p className="text-white">{t.summary}</p>
                  <p className="text-[11px] text-neutral-400">
                    {t.kind} - {t.actor ?? 'system'} - {shortTime(t.created_at)}
                  </p>
                </li>
              ))}
              {conv.timeline.length === 0 && <li className="text-sm text-neutral-400">No events yet.</li>}
            </ol>
          </div>
        </div>
      </div>
    </div>
  );
}

// --- Conversations tab -----------------------------------------------------

function ConversationsTab({ session, attentionOnly }: { session: Session; attentionOnly: boolean }) {
  const [items, setItems] = useState<ConversationSummary[]>([]);
  const [brands, setBrands] = useState<Brand[]>([]);
  const [state, setState] = useState('');
  const [brandId, setBrandId] = useState('');
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const params = new URLSearchParams();
      if (state) params.set('state', state);
      if (brandId) params.set('brand_id', brandId);
      if (query.trim()) params.set('q', query.trim());
      const path = attentionOnly
        ? '/api/ops/attention'
        : `/api/ops/conversations${params.toString() ? `?${params.toString()}` : ''}`;
      const res = await api<{ items: ConversationSummary[] }>(path, { token: session.token });
      setItems(res.items);
      setError(null);
    } catch (e) {
      setError(errText(e));
    }
  }, [attentionOnly, brandId, query, session.token, state]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    api<{ items: Brand[] }>('/api/ops/brands', { token: session.token })
      .then((r) => setBrands(r.items))
      .catch(() => setBrands([]));
  }, [session.token]);

  return (
    <div className="grid gap-4 lg:grid-cols-[380px_1fr]">
      <div className="space-y-3">
        {!attentionOnly && (
          <div className="rounded-xl border border-line bg-surface p-3">
            <div className="grid gap-2 sm:grid-cols-3">
              <div>
                <label htmlFor="filter-state" className="text-[11px] text-neutral-400">
                  State
                </label>
                <select
                  id="filter-state"
                  value={state}
                  onChange={(e) => setState(e.target.value)}
                  className="mt-0.5 w-full rounded-lg border border-line bg-midnight px-2 py-1.5 text-xs text-white"
                >
                  <option value="">All</option>
                  {STATES.map((s) => (
                    <option key={s} value={s}>
                      {s.replaceAll('_', ' ').toLowerCase()}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label htmlFor="filter-brand" className="text-[11px] text-neutral-400">
                  Brand
                </label>
                <select
                  id="filter-brand"
                  value={brandId}
                  onChange={(e) => setBrandId(e.target.value)}
                  className="mt-0.5 w-full rounded-lg border border-line bg-midnight px-2 py-1.5 text-xs text-white"
                >
                  <option value="">All</option>
                  {brands.map((b) => (
                    <option key={b.id} value={b.id}>
                      {b.name}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label htmlFor="filter-q" className="text-[11px] text-neutral-400">
                  AWB
                </label>
                <input
                  id="filter-q"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Search"
                  className="mt-0.5 w-full rounded-lg border border-line bg-midnight px-2 py-1.5 text-xs text-white"
                />
              </div>
            </div>
          </div>
        )}
        {error && (
          <p role="alert" className="text-sm text-red-400">
            {error}
          </p>
        )}
        <ul className="space-y-2">
          {items.map((c) => (
            <li key={c.id}>
              <button
                type="button"
                onClick={() => setSelected(c.id)}
                className={`w-full rounded-xl border p-3 text-left ${
                  selected === c.id ? 'border-lime bg-surface' : 'border-line bg-surface hover:border-neutral-500'
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-sm font-semibold text-white">{c.awb}</span>
                  <StatusChip state={c.state} />
                </div>
                <p className="mt-1 text-xs text-neutral-300">
                  {c.brand ?? 'Unknown brand'} - {c.customer_name} - {c.customer_phone}
                </p>
                <p className="mt-0.5 text-[11px] text-neutral-400">
                  {c.reason_code ?? 'no reason'} - {shortTime(c.last_activity_at)}
                </p>
                {c.needs_attention && (
                  <p className="mt-1 text-[11px] text-red-300">
                    &#9888; Needs attention: {c.attention_reason ?? 'review required'}
                  </p>
                )}
              </button>
            </li>
          ))}
          {items.length === 0 && !error && (
            <li className="rounded-xl border border-line bg-surface p-4 text-sm text-neutral-400">
              {attentionOnly ? 'Nothing needs attention.' : 'No conversations match the filters.'}
            </li>
          )}
        </ul>
      </div>
      <div>
        {selected ? (
          <ConversationView
            key={selected}
            session={session}
            id={selected}
            onChanged={() => void load()}
          />
        ) : (
          <div className="rounded-xl border border-line bg-surface p-6 text-sm text-neutral-400">
            Select a conversation to see messages, timeline and TMS writes.
          </div>
        )}
      </div>
    </div>
  );
}

// --- Metrics tab -----------------------------------------------------------

const METRIC_CARDS: { key: string; label: string; pct?: boolean }[] = [
  { key: 'ndrs_worked', label: 'NDRs worked' },
  { key: 'messaged', label: 'Customers messaged' },
  { key: 'replied', label: 'Customers who replied' },
  { key: 'contact_rate', label: 'Contact rate', pct: true },
  { key: 'rescued', label: 'Rescued (verified write)' },
  { key: 'rescued_rate', label: 'Rescued rate', pct: true },
  { key: 'reattempts_scheduled', label: 'Reattempts scheduled' },
  { key: 'addresses_updated', label: 'Addresses updated' },
  { key: 'prepaid_switches', label: 'Prepaid switches' },
  { key: 'rto_confirmed', label: 'RTO confirmed' },
  { key: 'opt_outs', label: 'Opt-outs' },
  { key: 'closed_politely', label: 'Closed politely' },
  { key: 'needs_attention', label: 'Needs attention' },
  { key: 'llm_calls', label: 'LLM calls' },
  { key: 'median_time_to_resolve_seconds', label: 'Median time to resolve (seconds)' },
];

function MetricsTab({ session }: { session: Session }) {
  const [data, setData] = useState<Metrics | null>(null);
  const [brands, setBrands] = useState<Brand[]>([]);
  const [brandId, setBrandId] = useState('');
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const q = brandId ? `?brand_id=${encodeURIComponent(brandId)}` : '';
      setData(await api<Metrics>(`/api/ops/metrics${q}`, { token: session.token }));
      setError(null);
    } catch (e) {
      setError(errText(e));
    }
  }, [brandId, session.token]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    api<{ items: Brand[] }>('/api/ops/brands', { token: session.token })
      .then((r) => setBrands(r.items))
      .catch(() => setBrands([]));
  }, [session.token]);

  function fmt(v: number | null | undefined, pct?: boolean): string {
    if (v == null) return '-';
    if (pct) return `${Math.round(v * 1000) / 10}%`;
    return String(v);
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-white">Metrics</h2>
          <p className="text-xs text-neutral-400">Calculated from conversations and messages.</p>
        </div>
        <div className="flex items-end gap-2">
          <div>
            <label htmlFor="metrics-brand" className="text-[11px] text-neutral-400">
              Brand
            </label>
            <select
              id="metrics-brand"
              value={brandId}
              onChange={(e) => setBrandId(e.target.value)}
              className="mt-0.5 block rounded-lg border border-line bg-midnight px-2 py-1.5 text-xs text-white"
            >
              <option value="">All brands</option>
              {brands.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name}
                </option>
              ))}
            </select>
          </div>
          <button
            type="button"
            onClick={() => void load()}
            className="rounded-lg border border-line px-3 py-1.5 text-sm text-white"
          >
            Refresh
          </button>
        </div>
      </div>
      {error && (
        <p role="alert" className="text-sm text-red-400">
          {error}
        </p>
      )}
      {data && (
        <>
          <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-5">
            {METRIC_CARDS.map((c) => (
              <div key={c.key} className="rounded-xl border border-line bg-surface p-4">
                <p className="text-xs text-neutral-400">{c.label}</p>
                <p className="mt-1 text-2xl font-semibold text-white">{fmt(data.totals[c.key], c.pct)}</p>
              </div>
            ))}
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <div className="rounded-xl border border-line bg-surface p-4">
              <h3 className="text-sm font-semibold text-white">Conversations by state</h3>
              <ul className="mt-3 space-y-1 text-sm">
                {Object.entries(data.by_state).map(([state, count]) => (
                  <li key={state} className="flex items-center justify-between gap-4">
                    <span className="text-neutral-200">{state.replaceAll('_', ' ').toLowerCase()}</span>
                    <span className="font-semibold text-white">{count}</span>
                  </li>
                ))}
                {Object.keys(data.by_state).length === 0 && <li className="text-neutral-400">No data yet.</li>}
              </ul>
            </div>
            <div className="rounded-xl border border-line bg-surface p-4">
              <h3 className="text-sm font-semibold text-white">How each metric is defined</h3>
              <dl className="mt-3 space-y-2 text-sm">
                {Object.entries(data.definitions).map(([key, text]) => (
                  <div key={key}>
                    <dt className="text-neutral-200">{key}</dt>
                    <dd className="text-neutral-400">{text}</dd>
                  </div>
                ))}
              </dl>
            </div>
          </div>
        </>
      )}
    </div>
  );
}

// --- Brands tab ------------------------------------------------------------

function BrandsTab({ session }: { session: Session }) {
  const [brands, setBrands] = useState<Brand[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const isAdmin = session.user.role === 'admin';

  useEffect(() => {
    api<{ items: Brand[] }>('/api/ops/brands', { token: session.token })
      .then((r) => setBrands(r.items))
      .catch((e) => setError(errText(e)));
  }, [session.token]);

  function update(id: string, patch: Partial<Brand>) {
    setBrands((prev) => prev.map((b) => (b.id === id ? { ...b, ...patch } : b)));
  }

  function toggle(list: string[], value: string): string[] {
    return list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
  }

  async function save(b: Brand) {
    setError(null);
    setSaved(null);
    try {
      const updated = await api<Brand>(`/api/ops/brands/${b.id}`, {
        method: 'PUT',
        body: {
          tone: b.tone,
          allowed_actions: b.allowed_actions,
          languages: b.languages,
          reminder_delay_minutes: b.reminder_delay_minutes,
          is_active: b.is_active,
        },
        token: session.token,
        csrf: session.csrf,
      });
      update(b.id, updated);
      setSaved(b.name);
    } catch (e) {
      setError(errText(e));
    }
  }

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-lg font-semibold text-white">Brand settings</h2>
        <p className="text-xs text-neutral-400">
          {isAdmin ? 'You can edit settings for every brand.' : 'You can view settings. Only an admin can change them.'}
        </p>
      </div>
      {error && (
        <p role="alert" className="text-sm text-red-400">
          {error}
        </p>
      )}
      {saved && (
        <p role="status" className="text-sm text-neutral-100">
          Saved {saved}.
        </p>
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        {brands.map((b) => (
          <div key={b.id} className="rounded-xl border border-line bg-surface p-4">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-base font-semibold text-white">{b.name}</h3>
              <span className="text-[11px] text-neutral-400">{b.id}</span>
            </div>
            <div className="mt-3 space-y-3 text-sm">
              <div>
                <label htmlFor={`tone-${b.id}`} className="text-xs text-neutral-300">
                  Tone
                </label>
                <input
                  id={`tone-${b.id}`}
                  value={b.tone}
                  disabled={!isAdmin}
                  onChange={(e) => update(b.id, { tone: e.target.value })}
                  className="mt-1 w-full rounded-lg border border-line bg-midnight px-3 py-1.5 text-sm text-white disabled:opacity-60"
                />
              </div>
              <div>
                <label htmlFor={`delay-${b.id}`} className="text-xs text-neutral-300">
                  Reminder delay (minutes)
                </label>
                <input
                  id={`delay-${b.id}`}
                  type="number"
                  min={1}
                  max={10080}
                  value={b.reminder_delay_minutes}
                  disabled={!isAdmin}
                  onChange={(e) => update(b.id, { reminder_delay_minutes: Number(e.target.value) })}
                  className="mt-1 w-full rounded-lg border border-line bg-midnight px-3 py-1.5 text-sm text-white disabled:opacity-60"
                />
              </div>
              <fieldset>
                <legend className="text-xs text-neutral-300">Allowed actions</legend>
                <div className="mt-1 flex flex-wrap gap-3">
                  {['reattempt', 'address', 'payment_mode', 'rto', 'opt_out'].map((a) => (
                    <label key={a} className="flex items-center gap-1.5 text-xs text-neutral-200">
                      <input
                        type="checkbox"
                        checked={b.allowed_actions.includes(a)}
                        disabled={!isAdmin}
                        onChange={() => update(b.id, { allowed_actions: toggle(b.allowed_actions, a) })}
                      />
                      {a}
                    </label>
                  ))}
                </div>
              </fieldset>
              <fieldset>
                <legend className="text-xs text-neutral-300">Languages</legend>
                <div className="mt-1 flex flex-wrap gap-3">
                  {LANGS.map((l) => (
                    <label key={l} className="flex items-center gap-1.5 text-xs text-neutral-200">
                      <input
                        type="checkbox"
                        checked={b.languages.includes(l)}
                        disabled={!isAdmin}
                        onChange={() => update(b.id, { languages: toggle(b.languages, l) })}
                      />
                      {l}
                    </label>
                  ))}
                </div>
              </fieldset>
              <label className="flex items-center gap-2 text-xs text-neutral-200">
                <input
                  type="checkbox"
                  checked={b.is_active}
                  disabled={!isAdmin}
                  onChange={(e) => update(b.id, { is_active: e.target.checked })}
                />
                Active
              </label>
              {isAdmin && (
                <button
                  type="button"
                  onClick={() => void save(b)}
                  className="rounded-lg bg-lime px-4 py-2 text-sm font-semibold text-black"
                >
                  Save {b.name}
                </button>
              )}
            </div>
          </div>
        ))}
        {brands.length === 0 && !error && (
          <p className="rounded-xl border border-line bg-surface p-4 text-sm text-neutral-400">No brands yet.</p>
        )}
      </div>
    </div>
  );
}

// --- Change password -------------------------------------------------------

function ChangePasswordDialog({ session, onClose }: { session: Session; onClose: () => void }) {
  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit() {
    setError(null);
    setDone(null);
    if (next.length < 8) {
      setError('The new password must have at least 8 characters.');
      return;
    }
    if (next !== confirm) {
      setError('The new password and the confirmation do not match.');
      return;
    }
    if (next === current) {
      setError('The new password must be different from the current password.');
      return;
    }
    setBusy(true);
    try {
      await api('/api/auth/change-password', {
        method: 'POST',
        body: { current_password: current, new_password: next },
        token: session.token,
        csrf: session.csrf,
      });
      setCurrent('');
      setNext('');
      setConfirm('');
      setDone('Password changed. Use the new password at the next sign in.');
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" role="dialog" aria-modal="true" aria-label="Change password">
      <section className="w-full max-w-sm rounded-xl border border-line bg-surface p-6">
        <h2 className="text-lg font-semibold text-white">Change password</h2>
        <form
          className="mt-4 space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <div>
            <label htmlFor="cur-pw" className="text-sm text-neutral-200">
              Current password
            </label>
            <input
              id="cur-pw"
              type="password"
              autoComplete="current-password"
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
              required
              className="mt-1 w-full rounded-lg border border-line bg-midnight px-3 py-2 text-sm text-white focus:border-lime focus:outline-none"
            />
          </div>
          <div>
            <label htmlFor="new-pw" className="text-sm text-neutral-200">
              New password (8+ characters)
            </label>
            <input
              id="new-pw"
              type="password"
              autoComplete="new-password"
              value={next}
              onChange={(e) => setNext(e.target.value)}
              required
              className="mt-1 w-full rounded-lg border border-line bg-midnight px-3 py-2 text-sm text-white focus:border-lime focus:outline-none"
            />
          </div>
          <div>
            <label htmlFor="confirm-pw" className="text-sm text-neutral-200">
              Confirm new password
            </label>
            <input
              id="confirm-pw"
              type="password"
              autoComplete="new-password"
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              required
              className="mt-1 w-full rounded-lg border border-line bg-midnight px-3 py-2 text-sm text-white focus:border-lime focus:outline-none"
            />
          </div>
          {error && (
            <p role="alert" className="text-sm text-red-400">
              {error}
            </p>
          )}
          {done && (
            <p role="status" className="text-sm text-lime">
              {done}
            </p>
          )}
          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-line px-4 py-2 text-sm text-white"
            >
              Close
            </button>
            <button
              type="submit"
              disabled={busy}
              className="rounded-lg bg-lime px-4 py-2 text-sm font-semibold text-black disabled:opacity-50"
            >
              {busy ? 'Saving' : 'Change password'}
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}

// --- Shell -----------------------------------------------------------------

type Tab = 'conversations' | 'attention' | 'metrics' | 'brands';

export default function OpsConsole() {
  const [session, setSession] = useState<Session | null>(() => loadSession());
  const [tab, setTab] = useState<Tab>('conversations');
  const [showChangePw, setShowChangePw] = useState(false);

  useEffect(() => {
    if (!session) return;
    api<OpsUser>('/api/auth/me', { token: session.token }).catch(() => {
      sessionStorage.removeItem(SESSION_KEY);
      setSession(null);
    });
  }, [session]);

  if (!session) return <LoginForm onLogin={setSession} />;

  const tabs: { id: Tab; label: string }[] = [
    { id: 'conversations', label: 'Conversations' },
    { id: 'attention', label: 'Needs attention' },
    { id: 'metrics', label: 'Metrics' },
    { id: 'brands', label: 'Brands' },
  ];

  return (
    <div className="min-h-screen bg-midnight">
      <header className="border-b border-line bg-surface">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3">
          <div>
            <p className="text-[11px] font-medium tracking-wide text-neutral-400">DELLIVERY NDR AGENT</p>
            <h1 className="text-lg font-semibold text-white">Ops console</h1>
          </div>
          <div className="flex items-center gap-3 text-sm">
            <span className="text-neutral-300">
              {session.user.email} ({session.user.role})
            </span>
            <button
              type="button"
              onClick={() => setShowChangePw(true)}
              className="rounded-lg border border-line px-3 py-1.5 text-white"
            >
              Change password
            </button>
            <button
              type="button"
              onClick={() => {
                sessionStorage.removeItem(SESSION_KEY);
                setSession(null);
              }}
              className="rounded-lg border border-line px-3 py-1.5 text-white"
            >
              Sign out
            </button>
          </div>
        </div>
        <nav className="mx-auto flex max-w-7xl gap-1 px-4" aria-label="Console sections">
          {tabs.map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => setTab(t.id)}
              aria-current={tab === t.id ? 'page' : undefined}
              className={
                tab === t.id
                  ? 'rounded-t-lg border-b-2 border-lime px-4 py-2 text-sm font-semibold text-white'
                  : 'rounded-t-lg border-b-2 border-transparent px-4 py-2 text-sm text-neutral-400 hover:text-white'
              }
            >
              {t.label}
            </button>
          ))}
        </nav>
      </header>
      {showChangePw && <ChangePasswordDialog session={session} onClose={() => setShowChangePw(false)} />}
      <main className="mx-auto max-w-7xl px-4 py-5">
        {tab === 'conversations' && <ConversationsTab session={session} attentionOnly={false} />}
        {tab === 'attention' && <ConversationsTab session={session} attentionOnly />}
        {tab === 'metrics' && <MetricsTab session={session} />}
        {tab === 'brands' && <BrandsTab session={session} />}
      </main>
    </div>
  );
}
