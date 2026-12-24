import { useEffect, useRef, useState } from 'react';
import type { SubmitEvent } from 'react';
import { message } from '../../api/client';
import type { Schema } from '../../api/types';
import CaptionNameRows, {
  captionNameKey,
  captionNameOverrides,
  captionNameRow,
  captionNameRows,
  hasDuplicateCaptionNames,
} from '../../components/CaptionNameRows';
import { useUnsavedChanges } from '../../hooks/useUnsavedChanges';
import { isRaceresult } from '../import/model';
import { getBatch, refreshResults, saveAlbumSettings } from './api';

type RaceRow = { key: string; id: string | null; source: string; name: string };
const raceRow = (race?: Schema['Race']): RaceRow => ({
  key: race?.id ?? crypto.randomUUID(),
  id: race?.id ?? null,
  source: race?.source_name ?? '',
  name: race?.name ?? '',
});

function draftFrom(album: Schema['Album'], source?: string) {
  const rows = captionNameRows(album.caption_name_overrides);
  let focusKey: string | undefined;
  if (source) {
    let row = rows.find((rule) => captionNameKey(rule.source_name) === captionNameKey(source));
    if (!row && rows.length < 1000) {
      row = captionNameRow(source);
      rows.push(row);
    }
    focusKey = row?.key;
  }
  return {
    revision: album.settings_revision ?? 0,
    name: album.name,
    meet: album.meet_name ?? '',
    rows,
    focusKey,
    races: (album.races ?? []).map(raceRow),
    language: album.caption_language,
    results: album.results?.length ?? 0,
    resultsDate: album.results_updated_at,
  };
}

export default function AlbumSettingsDialog({
  album,
  sourceName,
  onClose,
  onSaved,
}: {
  album: Schema['Album'];
  sourceName?: string;
  onClose: () => void;
  onSaved: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const changes = useUnsavedChanges();
  const [draft, setDraft] = useState(() => draftFrom(album, sourceName));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [dirty, setDirty] = useState(false);
  const [refreshed, setRefreshed] = useState(false);
  const running = album.sport === 'running';

  useEffect(() => {
    const node = dialog.current;
    if (!node) return;
    node.showModal();
    const replacement = node.querySelector<HTMLInputElement>('[data-caption-focus]');
    replacement?.focus();
    replacement?.select();
    return () => node.close();
  }, []);

  function edit(patch: Partial<typeof draft>) {
    setDraft((current) => ({ ...current, ...patch }));
    changes.setDirty(true);
    setDirty(true);
  }

  function close() {
    if (busy || !changes.confirmLeave('Discard unsaved album settings?')) return;
    // Refreshed results are already saved and may have changed captions.
    if (refreshed) onSaved();
    else onClose();
  }

  async function reload() {
    if (!changes.confirmLeave('Discard unsaved album settings and reload?')) return;
    setBusy(true);
    setError('');
    try {
      setDraft(draftFrom((await getBatch(album.id)).batch.album));
      changes.setDirty(false);
      setDirty(false);
    } catch (failure) {
      setError(message(failure));
    } finally {
      setBusy(false);
    }
  }

  async function loadResults() {
    setBusy(true);
    setError('');
    try {
      setDraft(draftFrom(await refreshResults(album.id, draft.revision)));
      setRefreshed(true);
    } catch (failure) {
      setError(message(failure));
    } finally {
      setBusy(false);
    }
  }

  async function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!draft.name.trim()) {
      setError('Enter an album name.');
      return;
    }
    if (hasDuplicateCaptionNames(draft.rows)) {
      setError('Each full source name can have only one override.');
      return;
    }
    setBusy(true);
    setError('');
    try {
      await saveAlbumSettings(album.id, {
        revision: draft.revision,
        name: draft.name,
        meet_name: draft.meet,
        overrides: captionNameOverrides(draft.rows),
        ...(running && {
          races: draft.races.map(({ id, name }) => ({ id, name })),
          caption_language: draft.language,
        }),
      });
      changes.setDirty(false);
      onSaved();
    } catch (failure) {
      setError(message(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <dialog
      ref={dialog}
      className="apply-dialog album-settings-dialog"
      aria-labelledby="album-settings-title"
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
    >
      <h2 id="album-settings-title">Album settings</h2>
      <form onSubmit={(event) => void submit(event)}>
        <fieldset disabled={busy}>
          <label>
            Album name
            <input
              required
              value={draft.name}
              onChange={(event) => edit({ name: event.target.value })}
            />
          </label>
          <label>
            Meet name
            <input value={draft.meet} onChange={(event) => edit({ meet: event.target.value })} />
            <small>Optional. Use the meet name you want to include in captions.</small>
          </label>
          {running && (
            <>
              <section aria-labelledby="album-races-title">
                <h3 id="album-races-title">Races</h3>
                <p className="muted">
                  Names appear in captions. Leave an imported race blank to use its published name.
                </p>
                <ol className="caption-name-rules race-names">
                  {draft.races.map((race, index) => (
                    <li key={race.key}>
                      <label>
                        {race.source || 'Added race'}
                        <input
                          aria-label={`Race name ${index + 1}`}
                          value={race.name}
                          placeholder={race.source}
                          required={!race.source}
                          maxLength={200}
                          onChange={(event) =>
                            edit({
                              races: draft.races.map((current) =>
                                current.key === race.key
                                  ? { ...current, name: event.target.value }
                                  : current,
                              ),
                            })
                          }
                        />
                      </label>
                      <button
                        type="button"
                        aria-label={`Remove race ${index + 1}`}
                        onClick={() =>
                          edit({
                            races: draft.races.filter((current) => current.key !== race.key),
                          })
                        }
                      >
                        Remove
                      </button>
                    </li>
                  ))}
                </ol>
                <button
                  type="button"
                  disabled={draft.races.length >= 200}
                  onClick={() => edit({ races: [...draft.races, raceRow()] })}
                >
                  Add race
                </button>
              </section>
              <label>
                Placing language
                <select
                  value={draft.language}
                  onChange={(event) => edit({ language: event.target.value as Schema['Lang'] })}
                >
                  <option value="de">German (1. Platz Männer)</option>
                  <option value="en">English (1st place men)</option>
                </select>
                <small>
                  Used when a caption includes a placing. Race and age group names stay as
                  published.
                </small>
              </label>
              {isRaceresult(album.roster_source) && (
                <section aria-labelledby="album-results-title">
                  <h3 id="album-results-title">Results</h3>
                  <p className="muted">
                    {draft.resultsDate
                      ? `${draft.results} placings, read ${new Date(draft.resultsDate).toLocaleString()}.`
                      : 'No placings saved yet.'}{' '}
                    Refreshing saves right away.
                  </p>
                  <button type="button" disabled={dirty} onClick={() => void loadResults()}>
                    Refresh results
                  </button>
                  {dirty && (
                    <p className="muted">Save the album settings before refreshing results.</p>
                  )}
                </section>
              )}
            </>
          )}
          <section aria-labelledby="album-caption-names-title">
            <h3 id="album-caption-names-title">Caption name overrides</h3>
            <p className="muted">
              Match the full source name. Rules here take priority over account rules for this
              album.
            </p>
            <CaptionNameRows
              rows={draft.rows}
              focusKey={draft.focusKey}
              onChange={(rows) => edit({ rows })}
            />
            <button
              type="button"
              disabled={draft.rows.length >= 1000}
              onClick={() => edit({ rows: [...draft.rows, captionNameRow()] })}
            >
              Add name override
            </button>
          </section>
          <p className="muted">Photos with changed suggestions need approval again.</p>
          {error && (
            <div>
              <p className="error-text" role="alert">
                {error}
              </p>
              <button type="button" onClick={() => void reload()}>
                Reload settings
              </button>
            </div>
          )}
          <div className="actions album-settings-actions">
            <button type="button" onClick={close}>
              Cancel
            </button>
            <button className="primary">{busy ? 'Working…' : 'Save album settings'}</button>
          </div>
        </fieldset>
      </form>
    </dialog>
  );
}
