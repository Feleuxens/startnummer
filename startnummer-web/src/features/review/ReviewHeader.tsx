import type { BatchView } from '../../api/types';
import type { UnsavedChanges } from '../../hooks/useUnsavedChanges';
import type { RunAction } from '../../hooks/useAction';
import * as reviewApi from './api';
import { deviceNames } from '../models/model';
import { approved } from './model';

export default function ReviewHeader({
  view,
  canPublish,
  canCreate,
  busy,
  running,
  changes,
  action,
  onRefresh,
  onFacesCleared,
  onPreview,
  onEditAlbum,
}: {
  view: BatchView;
  canPublish: boolean;
  // A gallery that can receive new photos needs no approved caption to publish.
  canCreate: boolean;
  busy: boolean;
  running: boolean;
  changes: UnsavedChanges;
  action: RunAction;
  onRefresh: () => Promise<BatchView>;
  onFacesCleared: () => void;
  onPreview: () => void;
  onEditAlbum: () => void;
}) {
  const batchId = view.batch.album.id;
  const photos = view.batch.photos;
  const analysis = view.batch.analyzed_with;
  const latestJob = view.jobs[0];
  const approvedCount = photos.filter(approved).length;
  return (
    <>
      <div className="title-row">
        <div>
          <h1>{view.batch.album.name}</h1>
          <p>
            {photos.length} photos · {view.batch.roster.athletes?.length ?? 0} roster entries ·{' '}
            {approvedCount} approved
          </p>
          {canPublish && analysis && (
            <p>
              <small>
                Analyzed with {analysis.setup.person_model}, {analysis.setup.face_model}, and{' '}
                {analysis.setup.number_model}
                {analysis.device && ` on ${deviceNames[analysis.device] ?? analysis.device}`}
              </small>
            </p>
          )}
        </div>
        <div className="actions">
          <button disabled={busy} onClick={onEditAlbum}>
            Edit album…
          </button>
          <button
            disabled={busy || running || changes.dirty.current}
            onClick={() =>
              void action(async () => {
                changes.requireSaved('Save current changes before analyzing again.');
                await reviewApi.analyzeBatch(batchId);
                await onRefresh();
              })
            }
          >
            {latestJob ? 'Analyze again' : 'Analyze batch'}
          </button>
          {running && (
            <button
              disabled={busy}
              onClick={() =>
                void action(async () => {
                  await reviewApi.cancelAnalysis(batchId);
                  onFacesCleared();
                  await onRefresh();
                }, 'Analysis cancelled. Saved review work was kept.')
              }
            >
              Cancel analysis
            </button>
          )}
          <button
            disabled={busy || running}
            onClick={() =>
              void action(async () => {
                changes.requireSaved('Save the current caption before finishing the face session.');
                await reviewApi.finishFaceSession(batchId);
                await onRefresh();
              }, 'Review saved. Extracted face data has been discarded.')
            }
          >
            Save review and finish face session
          </button>
          {canPublish && (
            <button
              className="primary"
              disabled={busy || running || !(approvedCount || canCreate)}
              onClick={onPreview}
            >
              Preview Apply
            </button>
          )}
        </div>
      </div>

      {!latestJob && (
        <section className="import-preview">
          <h2>Ready to analyze</h2>
          <p>Meet: {view.batch.album.meet_name || 'Not supplied'}</p>
          {view.batch.roster.athletes?.length ? (
            <p>
              Roster sample:{' '}
              {view.batch.roster.athletes
                .slice(0, 3)
                .map((a) => `${a.bib || '—'} · ${a.name}`)
                .join(' / ')}
            </p>
          ) : (
            <p>No roster supplied. Name detected people during review.</p>
          )}
        </section>
      )}
      {latestJob && (
        <div className="job-strip" role="status">
          <span className={`status ${latestJob.state}`}>{latestJob.state}</span>
          <span>
            {latestJob.phase} · {latestJob.completed} / {latestJob.total} photos
          </span>
          <progress
            value={latestJob.completed}
            max={latestJob.total || 1}
            aria-label="Analysis progress"
          />
          {latestJob.error && <span className="error-text">{latestJob.error}</span>}
        </div>
      )}
    </>
  );
}
