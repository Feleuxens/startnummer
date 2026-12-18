import SecondFactors from './SecondFactors';

// Shown instead of the workspace while the installation requires a second factor
// and the account has none yet.
export default function SecondFactorSetup({
  username,
  onReady,
  onSignOut,
  busy,
  error,
}: {
  username: string;
  onReady: () => void;
  onSignOut: () => void;
  busy: boolean;
  error: string;
}) {
  return (
    <main className="login second-factor-setup">
      <div className="brand">
        <span className="bib-mark" aria-hidden="true">
          #
        </span>
        Startnummer
      </div>
      <h1>Protect your account</h1>
      <p>
        Your administrator requires two-factor authentication. Add an authenticator app or a passkey
        for <strong>{username}</strong> to open your workspace.
      </p>
      <SecondFactors
        onChange={(overview) => {
          if (overview.authenticators.length + overview.passkeys.length) onReady();
        }}
      />
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
      <button className="auth-switch" disabled={busy} onClick={onSignOut}>
        Sign out
      </button>
    </main>
  );
}
