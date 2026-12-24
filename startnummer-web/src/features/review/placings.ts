import type { Photo, Schema } from '../../api/types';

export type RankingKind = Schema['RankingKind'];
export const rankingLabels: Record<RankingKind, string> = {
  gender: 'Gender ranking',
  overall: 'Overall ranking',
  age_group: 'Age group ranking',
};
const kinds = Object.keys(rankingLabels) as RankingKind[];

export type PersonPlacing = { name: string; placing: Schema['Placing'] };

/** Published placings of the people a photo's caption names, for one race. */
export function photoPlacings(photo: Photo, race: string, results: Schema['Placing'][]) {
  const people: PersonPlacing[] = [];
  for (const subject of photo.analysis?.record.subjects ?? []) {
    const athlete = subject.athlete?.value;
    if (!athlete?.bib || subject.excluded_from_caption) continue;
    for (const placing of results)
      if (placing.race === race && placing.bib === athlete.bib)
        people.push({ name: athlete.name, placing });
  }
  return people;
}

export const availableKinds = (people: PersonPlacing[]) =>
  kinds.filter((kind) => people.some(({ placing }) => placing.kind === kind));

export const placingLabel = ({ name, placing }: PersonPlacing) =>
  `${name}: place ${placing.rank}${placing.category ? `, ${placing.category}` : ''}`;
