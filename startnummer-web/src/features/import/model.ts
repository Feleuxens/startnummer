import type { Schema } from '../../api/types';

export const nameOrders: Record<Schema['NameOrder'], string> = {
  auto: 'Auto',
  surname_first: 'Surname first',
  given_first: 'Given name first',
  as_written: 'Keep source order',
};

export const sportNames: Record<Schema['Sport'], string> = {
  athletics: 'Track and field',
  running: 'Running',
  handball: 'Handball',
};

export const sportHelp: Record<Schema['Sport'], string> = {
  athletics: 'Uses the fixed list of track and field disciplines.',
  running: 'Races come from the roster. You can rename them or add more in the album settings.',
  handball: 'One match per album. Shirt numbers can appear in both teams.',
};

export function linkSource(url: string, sources: Schema['RosterSourceInfo'][]) {
  try {
    const { hostname } = new URL(url.trim());
    return sources.find((source) => source.host === hostname);
  } catch {
    return undefined;
  }
}

export const isRaceresult = (url: string | null | undefined) =>
  /^\s*https?:\/\/my\.raceresult\.com\//i.test(url ?? '');
