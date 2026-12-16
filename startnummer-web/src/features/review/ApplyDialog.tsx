import { useState } from 'react';
import type { Preview, Schema } from '../../api/types';
import TargetPicker from './TargetPicker';
import { createsIn, galleryNames, makesAlbums } from './galleries';

export type ApplyProgress = { done: number; total: number };

function TargetSummary({ target, creates }: { target: Schema['PublishTarget']; creates: boolean }) {
  const name = galleryNames[target.gallery];
  if (!creates) return <strong>{name}</strong>;
  if (!makesAlbums(target.gallery) && !target.album_url)
    return (
      <>
        <strong>{name}</strong> · choose an album for new photos
      </>
    );
  const album = target.album_title ? `“${target.album_title}”` : 'a new album';
  return (
    <>
      <strong>{name}</strong> · album{' '}
      {target.album_url ? (
        <a className="text-link" href={target.album_url} target="_blank" rel="noreferrer">
          {album}
        </a>
      ) : (
        `${album}, created on Apply`
      )}
    </>
  );
}

export default function ApplyDialog({
  preview,
  target,
  galleries,
  albumName,
  busy,
  progress,
  error,
  onTarget,
  onClose,
  onConfirm,
}: {
  preview: Preview[];
  target: Schema['PublishTarget'] | null;
  galleries: Schema['GalleryInfo'][];
  albumName: string;
  busy: boolean;
  progress: ApplyProgress | null;
  error: string;
  onTarget: (choice: Schema['TargetChoice']) => Promise<boolean>;
  onClose: () => void;
  onConfirm: () => void;
}) {
  const [picking, setPicking] = useState(!target && galleries.length > 0);
  const creates = preview.filter((item) => item.kind === 'create').length;
  const updates = preview.length - creates;
  const name = target ? galleryNames[target.gallery] : 'gallery';
  const addsPhotos = target ? createsIn(galleries, target.gallery) : false;
  return (
    <dialog
      className="apply-dialog"
      aria-labelledby="apply-title"
      ref={(node) => {
        if (node && !node.open) node.showModal();
      }}
      onCancel={(event) => {
        if (busy) event.preventDefault();
        else onClose();
      }}
    >
      <h2 id="apply-title">Apply to gallery</h2>
      <section className="publish-target" aria-label="Publishing gallery">
        {picking ? (
          <TargetPicker
            target={target}
            galleries={galleries}
            albumName={albumName}
            busy={busy}
            onCancel={target ? () => setPicking(false) : undefined}
            onSave={(choice) => {
              void onTarget(choice).then((saved) => {
                if (saved) setPicking(false);
              });
            }}
          />
        ) : (
          <>
            <p>
              <span className="muted">Publish to</span>{' '}
              {target ? (
                <TargetSummary target={target} creates={addsPhotos} />
              ) : (
                'No gallery chosen yet'
              )}
            </p>
            {galleries.length > 0 && (
              <button disabled={busy || Boolean(progress)} onClick={() => setPicking(true)}>
                Change gallery
              </button>
            )}
          </>
        )}
      </section>
      {!picking && (
        <p>
          {updates} {updates === 1 ? 'description change' : 'description changes'}
          {creates > 0 && ` · ${creates} new ${creates === 1 ? 'photo' : 'photos'}`}
        </p>
      )}
      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
      {!picking && !preview.length && (
        <p>
          {!target
            ? 'Choose a gallery to publish to.'
            : addsPhotos
              ? `Every photo is in ${name}. Approve captions to update their descriptions.`
              : `No approved captions belong to photos in ${name}.`}
        </p>
      )}
      {!picking &&
        preview.map((item) => (
          <div className="change-preview" key={item.photo_id}>
            <h3>{item.display_name}</h3>
            <div>
              <span>Current</span>
              <p>{item.change ? (item.change.expected ?? '(empty)') : `Not in ${name} yet`}</p>
            </div>
            <div>
              <span>{item.change ? 'Approved' : 'New photo'}</span>
              <p>
                {item.change ? item.change.replacement : (item.description ?? '(no caption yet)')}
              </p>
            </div>
          </div>
        ))}
      <div className="actions">
        {progress && (
          <progress value={progress.done} max={progress.total || 1} aria-label="Apply progress" />
        )}
        <button disabled={busy} onClick={() => onClose()}>
          Back to review
        </button>
        <button
          className="primary"
          disabled={busy || picking || !preview.length}
          onClick={onConfirm}
        >
          {progress ? `Applying ${progress.done} of ${progress.total}…` : `Apply to ${name}`}
        </button>
      </div>
    </dialog>
  );
}
