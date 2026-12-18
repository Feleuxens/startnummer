import { useId, useState } from 'react';
import { api, message, unwrap } from '../../api/client';
import type { Schema } from '../../api/types';

export default function UserSecondFactorReset({
  user,
  onClose,
  onSaved,
}: {
  user: Schema['UserInfo'];
  onClose: () => void;
  onSaved: (reviewCleared: boolean) => void;
}) {
  const title = useId();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  return (
    <dialog
      className="apply-dialog password-reset-dialog"
      aria-labelledby={title}
      ref={(node) => {
        if (node && !node.open) node.showModal();
      }}
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onClose();
      }}
    >
      <h2 id={title}>Reset two-factor authentication for {user.username}</h2>
      <p>
        This removes all of their authenticator apps and passkeys, signs out all of their sessions,
        and cancels any active analysis. They can sign in with their password and add new methods.
      </p>
      <form
        onSubmit={async (event) => {
          event.preventDefault();
          const values = new FormData(event.currentTarget);
          setError('');
          setBusy(true);
          try {
            const result = unwrap(
              await api.DELETE('/api/admin/users/{user_id}/second-factors', {
                params: { path: { user_id: user.id } },
                body: { administrator_password: String(values.get('administrator')) },
              }),
            );
            onSaved(result.review_cleared);
          } catch (failure) {
            setError(message(failure));
            setBusy(false);
          }
        }}
      >
        <fieldset disabled={busy}>
          <label>
            Your administrator password
            <input
              name="administrator"
              type="password"
              autoComplete="current-password"
              maxLength={1024}
              required
            />
          </label>
          {error && (
            <p className="message error" role="alert">
              {error}
            </p>
          )}
          <div className="actions">
            <button type="button" onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="primary">
              {busy ? 'Resetting…' : 'Reset two-factor'}
            </button>
          </div>
        </fieldset>
      </form>
    </dialog>
  );
}
