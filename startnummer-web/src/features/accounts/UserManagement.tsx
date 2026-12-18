import { useEffect, useRef, useState } from 'react';
import type { Schema } from '../../api/types';
import { api, message, unwrap } from '../../api/client';
import UserPasswordReset from './UserPasswordReset';
import UserSecondFactorReset from './UserSecondFactorReset';

const cleanupWarning =
  ' The worker could not confirm cleanup. When it is back, revoke sessions again.';

export default function UserManagement({ onDirty }: { onDirty: (dirty: boolean) => void }) {
  const [data, setData] = useState<Schema['AccountAdministration'] | null>(null);
  const [enabled, setEnabled] = useState(false);
  const [required, setRequired] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [link, setLink] = useState('');
  const [busy, setBusy] = useState(false);
  const [resetUser, setResetUser] = useState<Schema['UserInfo'] | null>(null);
  const [resetFactorsUser, setResetFactorsUser] = useState<Schema['UserInfo'] | null>(null);
  const alive = useRef(true);
  const dirty = useRef(false);
  const policyDirty = useRef(false);
  function markDirty() {
    onDirty(dirty.current || policyDirty.current);
  }
  async function load() {
    const result = unwrap(await api.GET('/api/admin/accounts'));
    if (!alive.current) return;
    // Registration and two-factor settings share a revision; keep it while either has a draft.
    setData((current) =>
      (dirty.current || policyDirty.current) && current
        ? {
            ...result,
            revision: current.revision,
            registration_enabled: current.registration_enabled,
            second_factor_required: current.second_factor_required,
          }
        : result,
    );
    if (!dirty.current) setEnabled(result.registration_enabled);
    if (!policyDirty.current) setRequired(Boolean(result.second_factor_required));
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
  return (
    <section className="user-management" aria-labelledby="accounts-title">
      <div className="title-row">
        <h2 id="accounts-title">Accounts and invitations</h2>
        <button disabled={busy} onClick={() => void run(load)}>
          Refresh accounts
        </button>
      </div>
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
      {!data && !error && <p role="status">Loading accounts…</p>}
      {data && (
        <>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              void run(async () => {
                const saved = unwrap(
                  await api.PUT('/api/admin/registration', {
                    body: { revision: data.revision, registration_enabled: enabled },
                  }),
                );
                if (!alive.current) return;
                dirty.current = false;
                markDirty();
                setData({ ...data, ...saved });
                setNotice('Registration settings saved.');
              });
            }}
          >
            <label className="check-row">
              <input
                type="checkbox"
                checked={enabled}
                disabled={busy}
                onChange={(event) => {
                  setEnabled(event.target.checked);
                  dirty.current = true;
                  markDirty();
                }}
              />
              Allow public registration
            </label>
            <p className="muted">
              Registration is closed by default. Invitations work while it is closed. New accounts
              are ordinary users with private batches; gallery access stays with the administrator.
            </p>
            <button disabled={busy || !dirty.current}>Save registration</button>
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                if (dirty.current && !window.confirm('Discard unsaved registration settings?'))
                  return;
                dirty.current = false;
                markDirty();
                void run(load);
              }}
            >
              Reload registration
            </button>
          </form>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              if (
                required &&
                !window.confirm(
                  'Require two-factor authentication? Accounts without an authenticator app or passkey, including yours, must add one before they can continue.',
                )
              )
                return;
              void run(async () => {
                const saved = unwrap(
                  await api.PUT('/api/admin/second-factor-policy', {
                    body: { revision: data.revision, second_factor_required: required },
                  }),
                );
                if (!alive.current) return;
                policyDirty.current = false;
                markDirty();
                setData({ ...data, ...saved });
                setNotice('Two-factor settings saved.');
                // Show the setup screen at once if this account now needs a method.
                window.dispatchEvent(new Event('startnummer:session-check'));
              });
            }}
          >
            <label className="check-row">
              <input
                type="checkbox"
                checked={required}
                disabled={busy}
                onChange={(event) => {
                  setRequired(event.target.checked);
                  policyDirty.current = true;
                  markDirty();
                }}
              />
              Require two-factor authentication
            </label>
            <p className="muted">
              Everyone must add an authenticator app or passkey. Until they do, new and existing
              accounts can only add one after signing in, then continue to their workspace.
            </p>
            <button disabled={busy || !policyDirty.current}>Save two-factor settings</button>
          </form>
          <h3>Create invitation</h3>
          <form
            className="invitation-form"
            onSubmit={(event) => {
              event.preventDefault();
              const form = event.currentTarget;
              const values = new FormData(form);
              void run(async () => {
                const created = unwrap(
                  await api.POST('/api/admin/invitations', {
                    body: {
                      label: String(values.get('label')),
                      hours: Number(values.get('hours')),
                    },
                  }),
                );
                if (!alive.current) return;
                setLink(
                  `${window.location.origin}${window.location.pathname}#invite/${created.token}`,
                );
                form.reset();
                await load();
              });
            }}
          >
            <fieldset disabled={busy}>
              <label>
                Invitation label
                <input name="label" maxLength={120} placeholder="Who is this for?" />
              </label>
              <label>
                Expires after (hours)
                <input name="hours" type="number" min={1} max={168} defaultValue={48} required />
              </label>
              <button>Create invitation link</button>
            </fieldset>
          </form>
          {link && (
            <div className="invitation-link">
              <label>
                Invitation link
                <input value={link} readOnly onFocus={(event) => event.currentTarget.select()} />
              </label>
              <button
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    await navigator.clipboard.writeText(link);
                    if (alive.current) setNotice('Invitation link copied.');
                  })
                }
              >
                Copy link
              </button>
              <p className="muted">
                Copy this link now. It is shown only here and can be used once.
              </p>
            </div>
          )}
          <h3>Invitations</h3>
          {data.invitations.length ? (
            <ul className="account-list">
              {data.invitations.map((invitation) => (
                <li key={invitation.id}>
                  <div>
                    <strong>{invitation.label || 'Invitation'}</strong>
                    <span>
                      {invitation.state} · expires{' '}
                      {new Date(invitation.expires_at).toLocaleString()}
                    </span>
                  </div>
                  {invitation.state === 'available' && (
                    <button
                      disabled={busy}
                      onClick={() =>
                        void run(async () => {
                          unwrap(
                            await api.DELETE('/api/admin/invitations/{invitation_id}', {
                              params: { path: { invitation_id: invitation.id } },
                            }),
                          );
                          setLink('');
                          await load();
                        })
                      }
                    >
                      Revoke invitation
                    </button>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted">No invitations yet.</p>
          )}
          <h3>Users</h3>
          <ul className="account-list">
            {data.users.map((user) => (
              <li key={user.id}>
                <div>
                  <strong>{user.username}</strong>
                  <span>
                    {user.is_admin ? 'Administrator' : user.disabled ? 'Disabled' : 'Active'} ·{' '}
                    {user.second_factor ? 'Two-factor on' : 'No two-factor'}
                  </span>
                </div>
                <div className="actions">
                  {!user.is_admin && (
                    <>
                      <button
                        type="button"
                        disabled={busy}
                        aria-label={`Reset password for ${user.username}`}
                        onClick={() => setResetUser(user)}
                      >
                        Reset password…
                      </button>
                      {user.second_factor && (
                        <button
                          type="button"
                          disabled={busy}
                          aria-label={`Reset two-factor for ${user.username}`}
                          onClick={() => setResetFactorsUser(user)}
                        >
                          Reset two-factor…
                        </button>
                      )}
                      <button
                        type="button"
                        disabled={busy}
                        aria-label={`${user.disabled ? 'Enable' : 'Disable'} ${user.username}`}
                        onClick={() => {
                          const disabled = !user.disabled;
                          if (
                            disabled &&
                            !window.confirm(
                              `Disable ${user.username}? This signs out all sessions and cancels active analysis.`,
                            )
                          )
                            return;
                          void run(async () => {
                            const result = unwrap(
                              await api.PUT('/api/admin/users/{user_id}/access', {
                                params: { path: { user_id: user.id } },
                                body: { disabled },
                              }),
                            );
                            if (!alive.current) return;
                            setData(
                              (current) =>
                                current && {
                                  ...current,
                                  users: current.users.map((entry) =>
                                    entry.id === user.id
                                      ? { ...entry, disabled: result.disabled }
                                      : entry,
                                  ),
                                },
                            );
                            setNotice(
                              `${user.username} ${result.disabled ? 'disabled' : 'enabled'}.${result.review_cleared ? '' : cleanupWarning}`,
                            );
                          });
                        }}
                      >
                        {user.disabled ? 'Enable' : 'Disable…'}
                      </button>
                    </>
                  )}
                  <button
                    disabled={busy}
                    onClick={() => {
                      if (
                        !window.confirm(
                          `Sign out all sessions for ${user.username}? Active analysis will be cancelled and temporary face data cleared.`,
                        )
                      )
                        return;
                      void run(async () => {
                        unwrap(
                          await api.DELETE('/api/admin/users/{user_id}/sessions', {
                            params: { path: { user_id: user.id } },
                          }),
                        );
                        if (alive.current) setNotice(`Sessions revoked for ${user.username}.`);
                      });
                    }}
                  >
                    Revoke sessions for {user.username}
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}
      {resetFactorsUser && (
        <UserSecondFactorReset
          user={resetFactorsUser}
          onClose={() => setResetFactorsUser(null)}
          onSaved={(reviewCleared) => {
            const { id, username } = resetFactorsUser;
            setResetFactorsUser(null);
            setError('');
            setData(
              (current) =>
                current && {
                  ...current,
                  users: current.users.map((entry) =>
                    entry.id === id ? { ...entry, second_factor: false } : entry,
                  ),
                },
            );
            setNotice(`Two-factor reset for ${username}.${reviewCleared ? '' : cleanupWarning}`);
          }}
        />
      )}
      {resetUser && (
        <UserPasswordReset
          user={resetUser}
          onClose={() => setResetUser(null)}
          onSaved={(reviewCleared) => {
            setResetUser(null);
            setError('');
            setNotice(
              `Password reset for ${resetUser.username}.${reviewCleared ? '' : cleanupWarning}`,
            );
          }}
        />
      )}
    </section>
  );
}
