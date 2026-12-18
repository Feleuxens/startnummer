import { useEffect, useRef, useState } from 'react';
import { api, message, unwrap } from '../../api/client';
import type { Schema } from '../../api/types';
import { createPasskey, passkeysSupported } from './passkeys';

type Overview = Schema['SecondFactorOverview'];
type Method = Schema['SecondFactorInfo'];
type Adding =
  { kind: 'totp'; setup?: Schema['AuthenticatorSetup']; label: string } | { kind: 'passkey' };

function used(method: Method) {
  const added = `Added ${new Date(method.created_at).toLocaleDateString()}`;
  return method.last_used_at
    ? `${added} · last used ${new Date(method.last_used_at).toLocaleString()}`
    : `${added} · not used yet`;
}

export default function SecondFactors({ onChange }: { onChange?: (overview: Overview) => void }) {
  const [overview, setOverview] = useState<Overview | null>(null);
  const [adding, setAdding] = useState<Adding | null>(null);
  const [removing, setRemoving] = useState<Method | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [canUsePasskeys] = useState(passkeysSupported);
  const alive = useRef(true);

  function update(next: Overview) {
    if (!alive.current) return;
    setOverview(next);
    onChange?.(next);
  }
  async function load() {
    update(unwrap(await api.GET('/api/account/second-factors')));
  }
  async function run(work: () => Promise<void>) {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await work();
    } catch (failure) {
      if (alive.current) setError(message(failure));
    } finally {
      if (alive.current) setBusy(false);
    }
  }
  useEffect(() => {
    alive.current = true;
    void run(load);
    return () => {
      alive.current = false;
    };
  }, []);

  const count = overview ? overview.authenticators.length + overview.passkeys.length : 0;
  const lastRequired = Boolean(overview?.required) && count <= 1;

  function list(methods: Method[], empty: string) {
    if (!methods.length) return <p className="muted">{empty}</p>;
    return (
      <ul className="account-list">
        {methods.map((method) => (
          <li key={method.id}>
            <div>
              <strong>{method.label}</strong>
              <span>{used(method)}</span>
            </div>
            <button
              type="button"
              disabled={busy || lastRequired}
              title={lastRequired ? 'Add another method before removing this one.' : undefined}
              aria-label={`Remove ${method.label}`}
              onClick={() => {
                setAdding(null);
                setError('');
                setRemoving(method);
              }}
            >
              Remove…
            </button>
          </li>
        ))}
      </ul>
    );
  }

  const removal = removing && (
    <form
      className="second-factor-form"
      onSubmit={(event) => {
        event.preventDefault();
        const password = String(new FormData(event.currentTarget).get('password'));
        const method = removing;
        void run(async () => {
          const path =
            method.kind === 'totp'
              ? ('/api/account/authenticators/{factor_id}' as const)
              : ('/api/account/passkeys/{factor_id}' as const);
          update(
            unwrap(
              await api.DELETE(path, {
                params: { path: { factor_id: method.id } },
                body: { password },
              }),
            ),
          );
          if (!alive.current) return;
          setRemoving(null);
          setNotice(`${method.label} removed.`);
        });
      }}
    >
      <h3>Remove {removing.label}</h3>
      <p>
        {removing.kind === 'totp'
          ? 'Codes from this authenticator app will stop working.'
          : 'This passkey will no longer sign you in. You can also delete it from your device or password manager.'}
      </p>
      <fieldset disabled={busy}>
        <label>
          Current password
          <input name="password" type="password" autoComplete="current-password" required />
        </label>
        <div className="actions">
          <button type="button" onClick={() => setRemoving(null)}>
            Cancel
          </button>
          <button className="primary">Remove {removing.kind === 'totp' ? 'app' : 'passkey'}</button>
        </div>
      </fieldset>
    </form>
  );

  const addition = adding && (
    <form
      className="second-factor-form"
      onSubmit={(event) => {
        event.preventDefault();
        const form = event.currentTarget;
        const data = new FormData(form);
        void run(async () => {
          if (adding.kind === 'totp' && adding.setup) {
            const added = unwrap(
              await api.POST('/api/account/authenticators', {
                body: {
                  ticket: adding.setup.ticket,
                  label: adding.label,
                  code: String(data.get('code')),
                },
              }),
            );
            if (!alive.current) return;
            setAdding(null);
            await load();
            setNotice(`${added.label} added. Use it the next time you sign in.`);
          } else if (adding.kind === 'totp') {
            const setup = unwrap(
              await api.POST('/api/account/authenticators/setup', {
                body: { password: String(data.get('password')) },
              }),
            );
            if (alive.current)
              setAdding({ kind: 'totp', setup, label: String(data.get('label') ?? '') });
          } else {
            const { ticket, options } = unwrap(
              await api.POST('/api/account/passkeys/setup', {
                body: { password: String(data.get('password')) },
              }),
            );
            const credential = await createPasskey(options);
            const added = unwrap(
              await api.POST('/api/account/passkeys', {
                body: { ticket, label: String(data.get('label') ?? ''), credential },
              }),
            );
            if (!alive.current) return;
            setAdding(null);
            await load();
            setNotice(`${added.label} added. You can now sign in with it.`);
          }
        });
      }}
    >
      <h3>{adding.kind === 'totp' ? 'Add authenticator app' : 'Add passkey'}</h3>
      {adding.kind === 'totp' && adding.setup ? (
        <>
          <p>
            Scan this QR code with an authenticator app such as Ente Auth, then enter the 6-digit
            code it shows.
          </p>
          <img
            className="totp-qr"
            src={adding.setup.qr_code}
            alt="QR code for your authenticator app"
            width={220}
            height={220}
          />
          <p className="muted">
            Can’t scan it? Enter this key manually: <code>{adding.setup.secret}</code>
          </p>
        </>
      ) : (
        <p>
          {adding.kind === 'totp'
            ? 'Confirm your password to show a QR code for your authenticator app.'
            : 'Confirm your password, then follow your browser’s prompt to save a passkey on this device, a phone, or a security key.'}
        </p>
      )}
      <fieldset disabled={busy}>
        {adding.kind === 'totp' && adding.setup ? (
          <label>
            Code from the app
            <input
              name="code"
              autoComplete="one-time-code"
              inputMode="numeric"
              pattern="[0-9 ]{6,7}"
              maxLength={7}
              required
              autoFocus
              spellCheck={false}
            />
          </label>
        ) : (
          <>
            <label>
              Name
              <input
                name="label"
                aria-label="Name"
                maxLength={120}
                placeholder={adding.kind === 'totp' ? 'Phone' : 'Laptop'}
              />
              <small>Helps you tell your methods apart.</small>
            </label>
            <label>
              Current password
              <input name="password" type="password" autoComplete="current-password" required />
            </label>
          </>
        )}
        <div className="actions">
          <button type="button" onClick={() => setAdding(null)}>
            Cancel
          </button>
          <button className="primary">
            {adding.kind === 'passkey'
              ? 'Create passkey'
              : adding.setup
                ? 'Add authenticator app'
                : 'Continue'}
          </button>
        </div>
      </fieldset>
    </form>
  );

  return (
    <section className="second-factors" aria-labelledby="second-factors-title">
      <h2 id="second-factors-title">Two-factor authentication</h2>
      <p>
        After your password, Startnummer asks for a code from an authenticator app or for a passkey.
        A passkey can also replace your password when signing in. Add more than one method so you
        can still sign in if you lose a device.
      </p>
      {overview?.required && count > 0 && (
        <p className="muted">
          Your administrator requires two-factor authentication, so your last method can’t be
          removed.
        </p>
      )}
      {error && (
        <p className="message error" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="message" role="status">
          {notice}
        </p>
      )}
      {!overview && !error && <p role="status">Loading sign-in methods…</p>}
      {overview && (
        <>
          <h3>Authenticator apps</h3>
          {list(overview.authenticators, 'No authenticator apps yet.')}
          <h3>Passkeys</h3>
          {list(overview.passkeys, 'No passkeys yet.')}
          {!canUsePasskeys && (
            <p className="muted">
              This browser can’t create passkeys here. Passkeys need a supported browser and HTTPS,
              or localhost during development.
            </p>
          )}
          {removal}
          {addition}
          {!adding && !removing && (
            <div className="actions">
              <button
                type="button"
                disabled={busy}
                onClick={() => {
                  setError('');
                  setNotice('');
                  setAdding({ kind: 'totp', label: '' });
                }}
              >
                Add authenticator app
              </button>
              {canUsePasskeys && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => {
                    setError('');
                    setNotice('');
                    setAdding({ kind: 'passkey' });
                  }}
                >
                  Add passkey
                </button>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
