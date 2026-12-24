import { useEffect, useRef, useState } from 'react';
import type { Schema } from '../api/types';
import { message } from '../api/client';
import * as workspaceApi from '../api/workspace';
import { getBatch } from '../features/review/api';
import { useAction } from '../hooks/useAction';
import { useUnsavedChanges } from '../hooks/useUnsavedChanges';
import Login from './Login';
import { getPasskey } from '../features/accounts/passkeys';
import SecondFactorSetup from '../features/accounts/SecondFactorSetup';
import AccountSettings from '../features/accounts/AccountSettings';
import ImportBatch from './ImportBatch';
import SavedAlbums from './SavedAlbums';
import AppShell from './AppShell';
import type { Screen } from './AppShell';
import Administration from './Administration';
import ModelTests from '../features/models/ModelTests';
import BatchReview from '../features/review/BatchReview';
import type { ReviewInput, ReviewStatus } from '../features/review/BatchReview';

export default function Workspace() {
  const [session, setSession] = useState<Schema['SessionInfo'] | null>(null);
  const [authStatus, setAuthStatus] = useState<Schema['AuthStatus'] | null>(null);
  const [challenge, setChallenge] = useState<Schema['SecondFactorPrompt'] | null>(null);
  const authGeneration = useRef(0);
  const authenticated = useRef(false);
  const [checking, setChecking] = useState(true);
  const [screen, setScreen] = useState<Screen>('albums');
  const [albums, setAlbums] = useState<Schema['BatchSummary'][]>([]);
  const [disciplines, setDisciplines] = useState<Schema['DisciplineOption'][]>([]);
  const [review, setReview] = useState<ReviewInput | null>(null);
  const [reviewStatus, setReviewStatus] = useState<ReviewStatus>({ name: '', running: false });
  const generation = useRef(0);
  const { error, notice, busy, action, setError, setNotice } = useAction();
  const changes = useUnsavedChanges();

  async function listAlbums() {
    const generation = authGeneration.current;
    const result = await workspaceApi.listAlbums();
    if (generation === authGeneration.current) setAlbums(result);
  }
  function clearSession() {
    authenticated.current = false;
    ++authGeneration.current;
    changes.setDirty(false);
    setSession(null);
    setReview(null);
    setAlbums([]);
    setDisciplines([]);
    setReviewStatus({ name: '', running: false });
    setScreen('albums');
    window.location.hash = '';
  }
  async function loadDisciplines() {
    const generation = authGeneration.current;
    const result = await workspaceApi.listDisciplines();
    if (generation === authGeneration.current) setDisciplines(result);
  }
  async function openBatch(id: string) {
    if (!changes.confirmLeave('Leave this photo without saving its changes?')) return;
    const auth = authGeneration.current;
    const view = await getBatch(id);
    if (auth !== authGeneration.current) return;
    changes.setDirty(false);
    setReview({ view, generation: ++generation.current });
    setReviewStatus({
      name: view.batch.album.name,
      running: view.jobs.some((job) => ['queued', 'running'].includes(job.state ?? '')),
    });
    setScreen('review');
    window.location.hash = `batch/${id}`;
  }
  async function signedIn(result: Schema['SessionInfo']) {
    ++authGeneration.current;
    authenticated.current = true;
    setChallenge(null);
    setSession(result);
    window.location.hash = '';
    setScreen('albums');
    if (result.second_factor_setup_required) return;
    await listAlbums();
    await loadDisciplines();
    setAuthStatus(await workspaceApi.authStatus());
  }
  async function initialize() {
    try {
      setAuthStatus(await workspaceApi.authStatus());
      const session = await workspaceApi.currentSession();
      if (!session) return;
      authenticated.current = true;
      setSession(session);
      if (session.second_factor_setup_required) return;
      await listAlbums();
      await loadDisciplines();
      const id = window.location.hash.match(/^#batch\/([a-f0-9-]+)$/)?.[1];
      if (id) await openBatch(id);
    } catch (failure) {
      setError(message(failure));
    } finally {
      setChecking(false);
    }
  }
  useEffect(() => {
    void initialize();
    const expired = () => {
      if (!authenticated.current) return;
      clearSession();
      setError('Your session ended. Sign in again.');
    };
    window.addEventListener('startnummer:session-expired', expired);
    return () => window.removeEventListener('startnummer:session-expired', expired);
  }, []);
  useEffect(() => {
    if (!session) return;
    const check = () => {
      void workspaceApi
        .currentSession()
        .then((current) => {
          // An administrator can require a second factor while this workspace is open.
          if (current?.second_factor_setup_required) setSession(current);
        })
        .catch(() => {});
    };
    const timer = window.setInterval(check, 30000);
    window.addEventListener('focus', check);
    window.addEventListener('startnummer:session-check', check);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('focus', check);
      window.removeEventListener('startnummer:session-check', check);
    };
  }, [Boolean(session)]);
  if (checking)
    return (
      <main className="login">
        <h1>Startnummer</h1>
        <p>Opening your workspace…</p>
      </main>
    );
  if (!session)
    return authStatus ? (
      <Login
        status={authStatus}
        onSubmit={async (mode, credentials) => {
          await action(async () => {
            if (mode === 'login') {
              const result = await workspaceApi.signIn(credentials.username, credentials.password);
              if (result.second_factor) setChallenge(result.second_factor);
              else if (result.session) await signedIn(result.session);
              return;
            }
            await signedIn(
              mode === 'setup'
                ? await workspaceApi.setup({ ...credentials, code: credentials.code ?? '' })
                : await workspaceApi.register(credentials),
            );
          });
        }}
        challenge={challenge}
        onSecondFactor={async (input) => {
          if (!challenge) return;
          await action(async () => {
            const passkey =
              'passkey' in input && challenge.passkey_options
                ? await getPasskey(challenge.passkey_options)
                : undefined;
            await signedIn(
              await workspaceApi.completeSignIn({
                ticket: challenge.ticket,
                ...('code' in input ? { code: input.code } : { passkey }),
              }),
            );
          });
        }}
        onPasskey={async () => {
          await action(async () => {
            const { ticket, options } = await workspaceApi.passkeySignInOptions();
            await signedIn(await workspaceApi.passkeySignIn(ticket, await getPasskey(options)));
          });
        }}
        onCancelChallenge={() => {
          setChallenge(null);
          setError('');
        }}
        error={error}
        busy={busy}
      />
    ) : (
      <main className="login">
        <h1>Startnummer</h1>
        <p role="alert">{error || 'Could not load account settings.'}</p>
        <button onClick={() => void initialize()}>Try again</button>
      </main>
    );

  if (session.second_factor_setup_required)
    return (
      <SecondFactorSetup
        username={session.username}
        busy={busy}
        error={error}
        onReady={() =>
          void action(async () => {
            const current = await workspaceApi.currentSession();
            if (current && !current.second_factor_setup_required) await signedIn(current);
          })
        }
        onSignOut={() =>
          void action(async () => {
            await workspaceApi.signOut();
            clearSession();
          })
        }
      />
    );

  const messages = (
    <>
      {error && (
        <div className="message error" role="alert">
          {error}
          <button onClick={() => setError('')}>Dismiss</button>
        </div>
      )}
      {notice && (
        <div className="message" role="status">
          {notice}
          <button onClick={() => setNotice('')}>Dismiss</button>
        </div>
      )}
    </>
  );

  return (
    <AppShell
      session={session}
      screen={screen}
      albumCount={albums.length}
      albumName={reviewStatus.name}
      running={reviewStatus.running}
      onHome={() => {
        if (!changes.confirmLeave('Leave without saving caption changes?')) return;
        changes.setDirty(false);
        setScreen('albums');
      }}
      onAlbums={() =>
        void action(async () => {
          if (!changes.confirmLeave('Leave without saving caption changes?')) return;
          changes.setDirty(false);
          await listAlbums();
          setScreen('albums');
          window.location.hash = '';
        })
      }
      onNew={() => {
        if (!changes.confirmLeave('Leave without saving caption changes?')) return;
        changes.setDirty(false);
        setScreen('new');
        setError('');
      }}
      onAccount={() => {
        if (!changes.confirmLeave('Leave without saving changes?')) return;
        changes.setDirty(false);
        setScreen('account');
        setError('');
        setNotice('');
        window.location.hash = '';
      }}
      onAdmin={() => {
        if (!changes.confirmLeave('Leave without saving caption changes?')) return;
        changes.setDirty(false);
        setScreen('admin');
        setError('');
        setNotice('');
        window.location.hash = '';
      }}
      onTests={() =>
        void action(async () => {
          if (!changes.confirmLeave('Leave without saving changes?')) return;
          changes.setDirty(false);
          await listAlbums();
          setScreen('tests');
          window.location.hash = '';
        })
      }
      onSignOut={() =>
        void action(async () => {
          if (!changes.confirmLeave('Sign out without saving caption changes?')) return;
          if (
            reviewStatus.running &&
            !window.confirm(
              'Sign out and cancel analysis? Saved captions will be kept and temporary face data discarded.',
            )
          )
            return;
          await workspaceApi.signOut();
          changes.setDirty(false);
          clearSession();
        })
      }
    >
      {screen !== 'review' && (
        <div className="content">
          {messages}
          {screen === 'albums' && (
            <SavedAlbums
              albums={albums}
              onNew={() => setScreen('new')}
              onOpen={(id) => void action(() => openBatch(id))}
            />
          )}

          {screen === 'account' && (
            <AccountSettings
              onDirty={changes.setDirty}
              onSignedOut={clearSession}
              onSessionsCleared={() => {
                ++authGeneration.current;
                setReview(null);
                setReviewStatus({ name: '', running: false });
              }}
            />
          )}
          {screen === 'admin' && session.is_admin && (
            <Administration
              onIntegrationChange={() =>
                void action(async () => {
                  setSession(await workspaceApi.currentSession());
                })
              }
              onDirty={(value) => {
                changes.setDirty(value);
              }}
            />
          )}
          {screen === 'tests' && session.is_admin && <ModelTests albums={albums} />}
          {screen === 'new' && (
            <ImportBatch
              busy={busy}
              action={action}
              canUseGallery={Boolean(session.is_admin)}
              galleries={session.galleries ?? []}
              onImported={async (id) => {
                try {
                  await listAlbums();
                  await openBatch(id);
                } catch {
                  throw new Error(
                    'Batch saved. Open it from Saved albums or choose Import and preview again.',
                  );
                }
                setNotice(
                  'Inputs saved. Check the roster and photo count before starting analysis.',
                );
              }}
            />
          )}
        </div>
      )}
      {review && (
        <BatchReview
          key={review.generation}
          initial={review}
          canPublish={Boolean(session.is_admin)}
          galleries={session.galleries ?? []}
          messages={messages}
          active={screen === 'review'}
          disciplines={disciplines}
          changes={changes}
          busy={busy}
          error={error}
          action={action}
          setError={setError}
          setNotice={setNotice}
          onStatus={setReviewStatus}
          onAlbumSaved={listAlbums}
          onDelete={async () => {
            setReview(null);
            setReviewStatus({ name: '', running: false });
            await listAlbums();
            setScreen('albums');
            window.location.hash = '';
          }}
        />
      )}
    </AppShell>
  );
}
