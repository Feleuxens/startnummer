import type { Schema } from '../../api/types';

export type GalleryKind = Schema['GalleryInfo']['kind'];

export const galleryNames: Record<GalleryKind, string> = {
  chevereto: 'Chevereto',
  leafshutter: 'Leafshutter',
};

// Matches the server's gallery key, so the client can name the current target.
export const galleryKey = (gallery: GalleryKind, instance: string) =>
  `${gallery}:${instance.replace(/\/+$/, '')}`;

// Whether Apply can add photos this gallery doesn't have yet: always for
// Leafshutter, and for Chevereto once its connection has an API key.
export const createsIn = (galleries: Schema['GalleryInfo'][], gallery: GalleryKind) =>
  galleries.some((g) => g.kind === gallery && g.creates);

// Only Leafshutter albums can be created from Startnummer.
export const makesAlbums = (gallery: GalleryKind) => gallery === 'leafshutter';
