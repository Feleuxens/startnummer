import { useEffect, useRef, useState } from 'react';
import type { SubmitEvent } from 'react';
import type { Schema } from '../../api/types';
import { message } from '../../api/client';
import { getLeafshutter, saveLeafshutter, testLeafshutter } from './api';
import IntegrationPanel from './IntegrationPanel';

type Status = Schema['LeafshutterStatus'];
const editable = (status: Status) => ({
  revision: status.revision ?? 0,
  url: status.url ?? '',
  token: '',
});
const scopeNames = ['albums:read', 'albums:write', 'media:originals', 'media:upload'];

export default function LeafshutterIntegration({
  onDirty,
  onChanged,
}: {
  onDirty: (dirty: boolean) => void;
  onChanged: () => void;
}) {
  const [status, setStatus] = useState<Status | null>(null);
  const [form, setForm] = useState<ReturnType<typeof editable> | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const dirty = useRef(false);
  const alive = useRef(true);

  function load(result: Status) {
    setStatus(result);
    setForm(editable(result));
    dirty.current = false;
    onDirty(false);
  }
  async function refresh() {
    try {
      const result = await getLeafshutter();
      if (!alive.current) return;
      setStatus(result);
      if (!dirty.current || result.source === 'environment') load(result);
    } catch (failure) {
      if (alive.current) setError(message(failure));
    }
  }
  useEffect(() => {
    alive.current = true;
    void refresh();
    const timer = window.setInterval(() => void refresh(), 5000);
    return () => {
      alive.current = false;
      window.clearInterval(timer);
    };
  }, []);

  function request(): Schema['LeafshutterConnection'] {
    if (!form) throw new Error('Wait for the connection to load.');
    return { ...form, token: form.token === '' ? null : form.token };
  }
  async function run(operation: () => Promise<void>) {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await operation();
    } catch (failure) {
      if (alive.current) setError(message(failure));
    } finally {
      if (alive.current) setBusy(false);
    }
  }
  function save(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    void run(async () => {
      const result = await saveLeafshutter(request());
      if (!alive.current) return;
      load(result);
      setNotice('Connection saved. New gallery operations use this configuration.');
      onChanged();
    });
  }

  const environment = status?.source === 'environment';
  const state = busy
    ? 'Working…'
    : error || status?.error
      ? 'Needs attention'
      : dirty.current
        ? 'Unsaved changes'
        : status?.configured
          ? 'Configured'
          : 'Not configured';
  const description = status
    ? `${state} · ${environment ? 'Managed by environment' : 'Managed in Administration'}`
    : error
      ? 'Needs attention'
      : 'Loading connection…';
  return (
    <IntegrationPanel name="Leafshutter" description={description}>
      {!status && !error && <p role="status">Loading connection…</p>}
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
      {status && form && (
        <>
          {status.url && (
            <p>
              <a href={status.url}>{status.url}</a>
            </p>
          )}
          {status.error && (
            <p className="message error" role="alert">
              {status.error}
            </p>
          )}
          <p className="muted">
            Create the token in Leafshutter under Settings → Profile → API tokens, signed in as the
            owner of the albums. Choose the scopes albums:read, albums:write and media:originals.
          </p>
          <form onSubmit={save} autoComplete="off">
            <fieldset
              disabled={busy || !status.editable}
              onChange={() => {
                dirty.current = true;
                onDirty(true);
              }}
            >
              <label>
                Gallery URL
                <input
                  type="url"
                  required
                  maxLength={2048}
                  value={form.url}
                  onChange={(event) => setForm({ ...form, url: event.target.value })}
                />
              </label>
              <label>
                API token
                <input
                  type="password"
                  autoComplete="new-password"
                  required={!status.token_set}
                  maxLength={200}
                  value={form.token}
                  placeholder={
                    environment
                      ? 'Set by environment'
                      : status.token_set
                        ? 'Leave blank to keep the saved token'
                        : 'lsh_…'
                  }
                  onChange={(event) => setForm({ ...form, token: event.target.value })}
                />
              </label>
            </fieldset>
            <div className="actions integration-actions">
              <button
                type="button"
                disabled={busy || (environment ? !status.configured : !status.editable)}
                onClick={() =>
                  void run(async () => {
                    const result = await testLeafshutter(environment ? undefined : request());
                    if (!alive.current) return;
                    const missing = scopeNames.filter((scope) => !result.scopes[scope]);
                    setNotice(
                      missing.length
                        ? `${result.message} Missing optional scope: ${missing.join(', ')}.`
                        : (result.message ?? 'Connection verified.'),
                    );
                  })
                }
              >
                {busy ? 'Checking…' : 'Test connection'}
              </button>
              {!environment && (
                <>
                  <button type="submit" className="primary" disabled={busy || !status.editable}>
                    Save connection
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => {
                      if (
                        dirty.current &&
                        !window.confirm('Discard unsaved connection changes and reload?')
                      )
                        return;
                      dirty.current = false;
                      onDirty(false);
                      setError('');
                      setNotice('');
                      void refresh();
                    }}
                  >
                    Reload connection
                  </button>
                </>
              )}
            </div>
          </form>
        </>
      )}
    </IntegrationPanel>
  );
}
