import { useState } from 'react';
import type { SubmitEvent } from 'react';
import type { Schema } from '../../api/types';
import { galleryKey, galleryNames, makesAlbums } from './galleries';

type AlbumMode = 'keep' | 'new' | 'existing';

export default function TargetPicker({
  target,
  galleries,
  albumName,
  busy,
  onSave,
  onCancel,
}: {
  target: Schema['PublishTarget'] | null;
  galleries: Schema['GalleryInfo'][];
  albumName: string;
  busy: boolean;
  onSave: (choice: Schema['TargetChoice']) => void;
  onCancel?: () => void;
}) {
  const current = target ? galleryKey(target.gallery, target.instance) : null;
  const hasAlbum = Boolean(target?.album_id || target?.album_title || target?.album_url);
  const first = galleries.find((g) => g.creates) ?? galleries[0];
  const [key, setKey] = useState(current ?? (first ? galleryKey(first.kind, first.url) : ''));
  const gallery = galleries.find((g) => galleryKey(g.kind, g.url) === key);
  // On the current gallery, the album already chosen there can stay.
  const keepable = key === current && hasAlbum;
  // Chevereto albums can't be created from here: choose an existing one.
  const fallback = (kind?: Schema['GalleryInfo']['kind']): AlbumMode =>
    kind && !makesAlbums(kind) ? 'existing' : 'new';
  const [mode, setMode] = useState<AlbumMode>(keepable ? 'keep' : fallback(gallery?.kind));
  const albumMode =
    (mode === 'keep' && !keepable) || (mode === 'new' && gallery && !makesAlbums(gallery.kind))
      ? fallback(gallery?.kind)
      : mode;
  const [title, setTitle] = useState(albumName);
  const [url, setUrl] = useState('');
  const complete =
    gallery &&
    (!gallery.creates || albumMode === 'keep' || (albumMode === 'new' ? title.trim() : url.trim()));

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!gallery || !complete) return;
    const creating = gallery.creates;
    onSave({
      expected: current,
      gallery: gallery.kind,
      instance: gallery.url,
      album_title: creating && albumMode === 'new' ? title.trim() : null,
      album_url: creating && albumMode === 'existing' ? url.trim() : null,
    });
  }

  return (
    <form className="target-picker" onSubmit={submit}>
      <fieldset disabled={busy}>
        <legend>Publish to</legend>
        {galleries.map((g) => {
          const id = galleryKey(g.kind, g.url);
          return (
            <label className="check-row" key={id}>
              <input
                type="radio"
                name="target-gallery"
                checked={key === id}
                onChange={() => {
                  setKey(id);
                  setMode(id === current && hasAlbum ? 'keep' : fallback(g.kind));
                }}
              />
              <span>
                {galleryNames[g.kind]} <small className="muted">{g.url}</small>
              </span>
            </label>
          );
        })}
        {gallery && !gallery.creates && (
          <p className="muted">
            Chevereto only updates descriptions of photos it already has. Photos that aren’t in it
            are left out. Add an API key to its connection in Administration to add them.
          </p>
        )}
        {gallery && gallery.creates && (
          <div className="target-album">
            <h3>Album for new photos</h3>
            {keepable && (
              <label className="check-row">
                <input
                  type="radio"
                  name="target-album"
                  checked={albumMode === 'keep'}
                  onChange={() => setMode('keep')}
                />
                Keep {target?.album_title ? `“${target.album_title}”` : 'the current album'}
              </label>
            )}
            {makesAlbums(gallery.kind) && (
              <label className="check-row">
                <input
                  type="radio"
                  name="target-album"
                  checked={albumMode === 'new'}
                  onChange={() => setMode('new')}
                />
                New album
              </label>
            )}
            {albumMode === 'new' && (
              <label>
                Album title
                <input
                  value={title}
                  maxLength={200}
                  onChange={(event) => setTitle(event.target.value)}
                />
                <small>Created privately on the first Apply that adds photos.</small>
              </label>
            )}
            <label className="check-row">
              <input
                type="radio"
                name="target-album"
                checked={albumMode === 'existing'}
                onChange={() => setMode('existing')}
              />
              Existing album
            </label>
            {albumMode === 'existing' && (
              <label>
                Album address
                <input
                  type="url"
                  value={url}
                  placeholder={`${gallery.url}/${makesAlbums(gallery.kind) ? 'a' : 'album'}/…`}
                  onChange={(event) => setUrl(event.target.value)}
                />
                <small>
                  {makesAlbums(gallery.kind)
                    ? 'The token’s account must be able to manage this album.'
                    : 'The API key’s user must own this album.'}
                </small>
              </label>
            )}
          </div>
        )}
        <div className="actions">
          {onCancel && (
            <button type="button" onClick={onCancel}>
              Cancel
            </button>
          )}
          <button className="primary" type="submit" disabled={!complete}>
            Use this gallery
          </button>
        </div>
      </fieldset>
    </form>
  );
}
