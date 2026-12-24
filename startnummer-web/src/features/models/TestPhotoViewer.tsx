import { useEffect } from 'react';
import { photoUrl } from '../review/model';
import PhotoResult from './PhotoResult';
import type { Outcome } from './model';

export default function TestPhotoViewer({
  photoIds,
  shown,
  index,
  name,
  caption,
  columns,
  onNavigate,
  onClose,
}: {
  photoIds: string[];
  /** Positions of the photos the current filter shows. */
  shown: number[];
  index: number;
  name: string;
  /** The approved caption, when this photo has one. */
  caption?: string;
  columns: { title: string; note: string; outcome?: Outcome }[];
  onNavigate: (index: number) => void;
  onClose: () => void;
}) {
  const position = shown.indexOf(index);
  const previous = shown[position - 1];
  const next = shown[position + 1];

  useEffect(() => {
    const move = (event: KeyboardEvent) => {
      const target =
        event.key === 'ArrowLeft' ? previous : event.key === 'ArrowRight' ? next : undefined;
      if (target === undefined) return;
      event.preventDefault();
      onNavigate(target);
    };
    window.addEventListener('keydown', move);
    return () => window.removeEventListener('keydown', move);
  }, [previous, next, onNavigate]);
  useEffect(() => {
    if (next !== undefined) new Image().src = photoUrl(photoIds[next] ?? '');
  }, [next, photoIds]);

  return (
    <dialog
      className="test-viewer"
      aria-labelledby="test-viewer-title"
      ref={(node) => {
        if (node && !node.open) node.showModal();
      }}
      onCancel={onClose}
    >
      <div className="test-viewer-header">
        <h2 id="test-viewer-title">{name}</h2>
        <button type="button" autoFocus onClick={onClose}>
          Close photo
        </button>
      </div>
      <div className="test-viewer-body">
        <div className="test-viewer-photo">
          <img key={index} src={photoUrl(photoIds[index] ?? '')} alt={name} />
          <nav className="photo-navigation" aria-label="Photo navigation">
            <button
              type="button"
              disabled={previous === undefined}
              onClick={() => previous !== undefined && onNavigate(previous)}
            >
              Previous photo
            </button>
            <span>
              {position + 1} / {shown.length}
            </span>
            <button
              type="button"
              disabled={next === undefined}
              onClick={() => next !== undefined && onNavigate(next)}
            >
              Next photo
            </button>
          </nav>
        </div>
        <div className="test-viewer-results">
          {caption !== undefined && (
            <div className="photo-result reference">
              <h4>Approved caption</h4>
              <p>{caption || 'Empty'}</p>
            </div>
          )}
          {columns.map((column, key) => (
            <PhotoResult key={key} {...column} />
          ))}
        </div>
      </div>
    </dialog>
  );
}
