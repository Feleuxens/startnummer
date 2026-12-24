import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import type { UnsavedChanges } from '../../hooks/useUnsavedChanges';
import type { RunAction } from '../../hooks/useAction';
import { useBatch } from './useBatch';
import { useFaceSession } from './useFaceSession';
import type { Schema, Photo, BatchView, Preview } from '../../api/types';
import * as reviewApi from './api';
import FacePropagation from '../../components/FacePropagation';
import BulkDiscipline from '../../components/BulkDiscipline';
import { raceOptions } from '../../components/DisciplineSelect';
import PhotoEditor from './PhotoEditor';
import AlbumSettingsDialog from './AlbumSettingsDialog';
import ApprovalDialog from './ApprovalDialog';
import ApplyDialog from './ApplyDialog';
import type { ApplyProgress } from './ApplyDialog';
import ReviewHeader from './ReviewHeader';
import PublishingHistory from './PublishingHistory';
import PhotoViewer from './PhotoViewer';
import ReviewControls from './ReviewControls';
import PhotoQueue from './PhotoQueue';
import { usePhotoSelection } from './usePhotoSelection';
import { approved, eligible, selection, emptyFaces, sortPhotos } from './model';
import { createsIn } from './galleries';

function chunk<T>(items: T[], size: number) {
  const parts: T[][] = [];
  for (let i = 0; i < items.length; i += size) parts.push(items.slice(i, i + size));
  return parts;
}

export type ReviewInput = { view: BatchView; generation: number };
export type ReviewStatus = { name: string; running: boolean };

type Props = {
  initial: ReviewInput;
  canPublish: boolean;
  galleries: Schema['GalleryInfo'][];
  messages: ReactNode;
  active: boolean;
  disciplines: Schema['DisciplineOption'][];
  changes: UnsavedChanges;
  busy: boolean;
  error: string;
  action: RunAction;
  setError: (error: string) => void;
  setNotice: (notice: string) => void;
  onStatus: (status: ReviewStatus) => void;
  onAlbumSaved: () => Promise<void>;
  onDelete: () => Promise<void>;
};

export default function BatchReview({
  initial,
  canPublish,
  galleries,
  messages,
  active,
  disciplines,
  changes,
  busy,
  error,
  action,
  setError,
  setNotice,
  onStatus,
  onAlbumSaved,
  onDelete,
}: Props) {
  const { faces, setFaces, propagation, setPropagation } = useFaceSession(setNotice);
  const { view, running, refresh } = useBatch(initial.view, setFaces, setError);
  const [selectedId, setSelectedId] = useState<string | null>(
    sortPhotos(initial.view.batch.photos, 'name')[0]?.id ?? null,
  );
  const [subject, setSubject] = useState<number | null>(null);
  const [albumSettings, setAlbumSettings] = useState<{
    album: Schema['Album'];
    sourceName?: string;
  } | null>(null);
  const [disciplinePhotos, setDisciplinePhotos] = useState<Photo[] | null>(null);
  const [preview, setPreview] = useState<Preview[] | null>(null);
  const [progress, setProgress] = useState<ApplyProgress | null>(null);
  const [approvalPreview, setApprovalPreview] = useState<{
    batchId: string;
    albumName: string;
    photos: Photo[];
  } | null>(null);
  const [mobileDetail, setMobileDetail] = useState(false);
  const batchId = view.batch.album.id;
  const isRunning = view.batch.album.sport === 'running';
  const options = isRunning ? raceOptions(view.batch.album.races ?? []) : disciplines;

  useEffect(() => {
    onStatus({ name: view.batch.album.name, running });
  }, [view.batch.album.name, running, onStatus]);
  async function approvePhotos(photos: Photo[], targetBatchId = batchId) {
    if (!targetBatchId || !photos.length) return;
    await reviewApi.approvePhotos(targetBatchId, photos.map(selection));
    await refresh();
  }
  async function unapprovePhoto(photo: Photo) {
    if (!batchId) return;
    await reviewApi.unapprovePhoto(batchId, photo);
    await refresh();
  }
  async function approvePhoto(photo: Photo) {
    await reviewApi.approvePhoto(batchId, photo);
    await refresh();
  }
  function editAlbum(sourceName?: string) {
    if (changes.dirty.current) {
      setError('Save the current photo’s changes before editing album settings.');
      return;
    }
    setError('');
    setAlbumSettings({ album: view.batch.album, sourceName });
  }
  function selectPhoto(photo: Photo) {
    if (busy) return;
    if (photo.id === selectedId) {
      setMobileDetail(true);
      return;
    }
    if (!changes.confirmLeave('Leave this photo without saving changes?')) return;
    changes.setDirty(false);
    setSelectedId(photo.id);
    setSubject(null);
    setMobileDetail(true);
    setError('');
    setNotice('');
  }
  async function confirmBulkApproval() {
    if (!approvalPreview) return;
    await approvePhotos(approvalPreview.photos, approvalPreview.batchId);
    const count = approvalPreview.photos.length;
    setApprovalPreview(null);
    setNotice(`${count} ${count === 1 ? 'caption' : 'captions'} approved in this album.`);
  }
  async function showPreview() {
    if (!batchId) return;
    changes.requireSaved('Save the current photo before previewing gallery changes.');
    setPreview(await reviewApi.previewApply(batchId));
  }
  async function chooseTarget(choice: Schema['TargetChoice']) {
    let saved = false;
    await action(async () => {
      await reviewApi.setTarget(batchId, choice);
      await refresh();
      setPreview(await reviewApi.previewApply(batchId));
      saved = true;
    });
    return saved;
  }
  async function applyPreview() {
    if (!batchId || !preview) return;
    // Uploads carry whole photos, so they go a few at a time; each request
    // stays well inside reverse-proxy timeouts and the progress stays honest.
    const updates = preview.filter((p) => p.kind !== 'create');
    const creates = preview.filter((p) => p.kind === 'create');
    const chunks = [...chunk(updates, 50), ...chunk(creates, 3)];
    const result: Schema['Publication'][] = [];
    let failed = false;
    setProgress({ done: 0, total: preview.length });
    try {
      for (const part of chunks) {
        result.push(
          ...(await reviewApi.applyDescriptions(
            batchId,
            part.map((p) => ({ photo_id: p.photo_id, revision: p.revision })),
          )),
        );
        setProgress({ done: result.length, total: preview.length });
      }
    } catch (failure) {
      failed = true;
      throw failure;
    } finally {
      setProgress(null);
      // An interrupted Apply may already have published some photos. Load
      // their durable outcomes even when a request failed, and show what's left.
      await refresh();
      if (failed) setPreview(await reviewApi.previewApply(batchId));
    }
    setPreview(null);
    const conflicts = result.filter((p) =>
      ['conflict', 'failure'].includes(p.result?.state ?? ''),
    ).length;
    const done = result.length - conflicts;
    setNotice(
      `${done} ${done === 1 ? 'photo' : 'photos'} applied or unchanged; ${conflicts} conflicts or failures.`,
    );
  }

  async function findMatches(photo: Photo, subject: number) {
    if (!batchId || !faces.session_id) return;
    changes.requireSaved('Save the name before finding matching faces.');
    setPropagation(
      await reviewApi.previewPropagation(
        batchId,
        { ...selection(photo), subject },
        faces.session_id,
      ),
    );
  }

  async function propagateNames(targets: Schema['FaceTarget'][], acknowledgeWarnings: boolean) {
    if (!batchId || !propagation) return;
    await action(
      async () => {
        await reviewApi.propagateNames(batchId, propagation, targets, acknowledgeWarnings);
        setPropagation(null);
        await refresh();
      },
      `Name assigned to ${targets.length} selected ${targets.length === 1 ? 'photo' : 'photos'}. Review before approving.`,
    );
  }

  const photoSelection = usePhotoSelection(view);
  const { visible, selectedPhotos, orderedPhotos: photos } = photoSelection;
  const selected = photos.find((p) => p.id === selectedId);
  const selectedPosition = photos.findIndex((p) => p.id === selectedId);
  const visibleIds = new Set(visible.map((p) => p.id));
  const previousPhoto = photos
    .slice(0, selectedPosition)
    .reverse()
    .find((p) => visibleIds.has(p.id));
  const nextPhoto = photos.slice(selectedPosition + 1).find((p) => visibleIds.has(p.id));
  const eligibleUnapproved = photos.filter((p) => eligible(p) && !approved(p));
  return (
    <>
      <div
        hidden={!active}
        className={`content review-content ${mobileDetail ? 'detail-open' : ''}`}
      >
        {messages}
        <>
          <ReviewHeader
            canPublish={canPublish}
            canCreate={galleries.some((g) => g.creates)}
            view={view}
            busy={busy}
            running={running}
            changes={changes}
            action={action}
            onRefresh={refresh}
            onFacesCleared={() => setFaces(emptyFaces)}
            onPreview={() => void action(showPreview)}
            onEditAlbum={() => editAlbum()}
          />
          <ReviewControls
            photos={photos}
            faces={faces}
            selection={photoSelection}
            busy={busy}
            running={running}
            eligibleCount={eligibleUnapproved.length}
            onShowQueue={() => setMobileDetail(false)}
            onSort={(order) => {
              photoSelection.setSort(order);
              if (order === 'taken' && photos.some((photo) => !photo.date_taken_read)) {
                void action(async () => {
                  await reviewApi.readPhotoDates(batchId);
                  await refresh();
                });
              }
            }}
            onApproveAll={() => {
              setError('');
              if (changes.dirty.current) {
                setError('Save the current photo’s changes before approving captions in bulk.');
                return;
              }
              setApprovalPreview({
                batchId,
                albumName: view.batch.album.name,
                photos: eligibleUnapproved,
              });
            }}
            onUndo={() =>
              void action(async () => {
                changes.requireSaved('Save current edits before undoing a name assignment.');
                if (
                  !window.confirm(
                    `Undo the last name assignment in ${faces.undo_count} photos? Approvals will be removed. Photos edited afterward cannot be undone.`,
                  )
                )
                  return false;
                await reviewApi.undoPropagation(batchId, faces.session_id!, faces.undo_id!);
                await refresh();
              }, 'Last name assignment undone. Review the affected captions before approving.')
            }
            hasDisciplines={view.batch.album.sport !== 'handball'}
            onAssignDiscipline={() => {
              setError('');
              if (changes.dirty.current) {
                setError('Save the current photo’s changes before assigning a discipline.');
                return;
              }
              setDisciplinePhotos(selectedPhotos);
            }}
          />
          <div className={`review-grid ${mobileDetail ? 'show-detail' : ''}`}>
            <PhotoQueue
              selection={photoSelection}
              selectedId={selectedId}
              busy={busy}
              running={running}
              onSelectPhoto={selectPhoto}
            />

            {selected && (
              <section className="photo-detail" aria-label="Selected photo">
                <button className="mobile-back" onClick={() => setMobileDetail(false)}>
                  ← Back to photos
                </button>
                <div className="photo-heading">
                  <h2>{selected.display_name}</h2>
                </div>
                <PhotoViewer
                  selected={selected}
                  faces={faces}
                  subject={subject}
                  busy={busy}
                  running={running}
                  previousPhoto={previousPhoto}
                  nextPhoto={nextPhoto}
                  position={selectedPosition}
                  total={photos.length}
                  onNavigate={selectPhoto}
                  onSelectSubject={setSubject}
                />
                <PhotoEditor
                  key={`${selected.id}:${selected.revision}`}
                  photo={selected}
                  target={view.batch.target?.gallery ?? null}
                  targetCreates={
                    view.batch.target ? createsIn(galleries, view.batch.target.gallery) : false
                  }
                  roster={view.batch.roster}
                  disciplines={options}
                  album={view.batch.album}
                  subject={subject}
                  setSubject={setSubject}
                  faces={faces}
                  busy={busy || running}
                  onDirty={(value) => {
                    changes.setDirty(value);
                  }}
                  onSave={(patch) =>
                    action(async () => {
                      await reviewApi.savePhoto(batchId, selected.id, patch);
                      changes.setDirty(false);
                      await refresh();
                    }, `Changes saved for ${selected.display_name}.`)
                  }
                  onApprove={() =>
                    action(
                      () => approvePhoto(selected),
                      `Caption approved for ${selected.display_name}.`,
                    )
                  }
                  onUnapprove={() =>
                    action(
                      () => unapprovePhoto(selected),
                      `Approval removed for ${selected.display_name}.`,
                    )
                  }
                  onRefreshSuggestion={() =>
                    action(async () => {
                      changes.requireSaved(
                        'Save current edits before refreshing the caption suggestion.',
                      );
                      await reviewApi.refreshCaptionSuggestion(batchId, selected);
                      await refresh();
                    }, 'Caption suggestion refreshed. Manually edited captions were kept.')
                  }
                  onFindMatches={(index) => action(() => findMatches(selected, index))}
                  onOverrideCaptionName={editAlbum}
                  onAddPerson={(person) =>
                    action(async () => {
                      changes.requireSaved('Save current edits before adding a person.');
                      const photo = await reviewApi.addPerson(batchId, selected, person);
                      await refresh();
                      setSubject((photo.analysis?.record.subjects.length ?? 1) - 1);
                    }, 'Person added. Review the generated caption before approving.')
                  }
                  onRemovePerson={(index) =>
                    action(async () => {
                      changes.requireSaved('Save current edits before removing a person.');
                      if (
                        !window.confirm(
                          'Remove this added person from the photo and regenerate the caption suggestion?',
                        )
                      )
                        return false;
                      await reviewApi.removePerson(batchId, selected, index);
                      setSubject(null);
                      await refresh();
                    }, 'Added person removed. Review the caption before approving.')
                  }
                />
              </section>
            )}
          </div>
          {canPublish && (
            <PublishingHistory
              view={view}
              busy={busy}
              running={running}
              changes={changes}
              action={action}
              onRefresh={refresh}
              onSelectPhoto={selectPhoto}
              onNotice={setNotice}
            />
          )}

          <button
            className="danger-text"
            disabled={busy || running}
            onClick={() =>
              void action(async () => {
                if (
                  !window.confirm(
                    `Delete this saved batch and its ${photos.length} local photos? Gallery photos will remain.`,
                  )
                )
                  return;
                await reviewApi.deleteBatch(batchId);
                changes.setDirty(false);
                setFaces(emptyFaces);
                await onDelete();
              })
            }
          >
            Delete saved batch…
          </button>
        </>
      </div>
      {active && (
        <>
          {albumSettings && (
            <AlbumSettingsDialog
              {...albumSettings}
              onClose={() => setAlbumSettings(null)}
              onSaved={() => {
                setAlbumSettings(null);
                void action(async () => {
                  await Promise.all([refresh(), onAlbumSaved()]);
                }, 'Album settings saved.');
              }}
            />
          )}
          {disciplinePhotos && view && (
            <BulkDiscipline
              photos={disciplinePhotos}
              roster={view.batch.roster}
              disciplines={options}
              album={view.batch.album}
              onClose={() => setDisciplinePhotos(null)}
              onPreview={(request) => reviewApi.previewDiscipline(batchId, request)}
              onApply={async (request) => {
                const updated = await reviewApi.assignDiscipline(batchId, request);
                await refresh();
                setDisciplinePhotos(null);
                photoSelection.reset();
                const changed = updated.filter((photo) =>
                  request.photos.some(
                    (selection) =>
                      selection.photo_id === photo.id && selection.revision !== photo.revision,
                  ),
                ).length;
                setNotice(
                  `${isRunning ? 'Race' : 'Discipline'} assigned to ${changed} photos. Review changed captions before approving.`,
                );
              }}
            />
          )}
          {propagation && (
            <FacePropagation
              preview={propagation}
              photos={photos}
              busy={busy}
              error={error}
              onClose={() => setPropagation(null)}
              onApply={propagateNames}
              onReview={async (target) => {
                if (!batchId) return;
                await action(async () => {
                  const data = await refresh();
                  const photo = data.batch.photos.find((photo) => photo.id === target.photo_id);
                  if (!photo) throw new Error('This photo is no longer available.');
                  setPropagation(null);
                  setSelectedId(photo.id);
                  setSubject(photo.revision === target.revision ? target.subject : null);
                  setMobileDetail(true);
                });
              }}
            />
          )}
          {approvalPreview && (
            <ApprovalDialog
              approvalPreview={approvalPreview}
              busy={busy}
              error={error}
              onClose={() => setApprovalPreview(null)}
              onConfirm={() => void action(confirmBulkApproval)}
            />
          )}
          {preview && (
            <ApplyDialog
              preview={preview}
              target={view.batch.target}
              galleries={galleries}
              albumName={view.batch.album.name}
              busy={busy}
              progress={progress}
              error={error}
              onTarget={chooseTarget}
              onClose={() => setPreview(null)}
              onConfirm={() => void action(applyPreview)}
            />
          )}
        </>
      )}
    </>
  );
}
