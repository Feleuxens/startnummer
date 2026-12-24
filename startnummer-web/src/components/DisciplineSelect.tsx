import type { components } from '../api/schema';

type Schema = components['schemas'];
// Athletics disciplines, or the races of a running album.
export type Discipline = { value: string; de: string | null; en: string | null };

export const disciplineLabel = (option: Discipline) =>
  option.value === 'no_event'
    ? 'No event (explicit decision)'
    : option.value === 'other'
      ? 'Other / unspecified'
      : [option.de, option.en].filter(Boolean).join(' / ');

export const raceOptions = (races: Schema['Race'][]): Discipline[] => [
  ...races.map((race) => ({ value: race.id, de: race.name || race.source_name, en: null })),
  { value: 'no_event', de: null, en: null },
];

export default function DisciplineSelect({
  value,
  options,
  photos,
  roster,
  disabled = false,
  allLabel = 'All disciplines',
  onChange,
}: {
  value: string;
  options: Discipline[];
  photos: Schema['Photo'][];
  roster: Schema['EntryList'];
  disabled?: boolean;
  allLabel?: string;
  onChange: (value: Discipline['value'] | null) => void;
}) {
  const entered = photos.flatMap((photo) =>
    (photo.analysis?.record.subjects ?? []).flatMap((subject) =>
      subject.excluded_from_caption ? [] : (subject.athlete?.value.entered_events ?? []),
    ),
  );
  const suggestions = new Set(
    entered.length
      ? entered
      : (roster.athletes ?? []).flatMap((athlete) => athlete.entered_events ?? []),
  );
  const suggested = options.filter((option) => suggestions.has(option.value));
  return (
    <select
      value={value}
      disabled={disabled}
      onChange={(event) =>
        onChange(options.find((option) => option.value === event.target.value)?.value ?? null)
      }
    >
      <option value="">Undetermined</option>
      {suggested.length > 0 && (
        <optgroup label={entered.length ? 'Entered by people in these photos' : 'In the roster'}>
          {suggested.map((option) => (
            <option key={option.value} value={option.value}>
              {disciplineLabel(option)}
            </option>
          ))}
        </optgroup>
      )}
      <optgroup label={allLabel}>
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {disciplineLabel(option)}
          </option>
        ))}
      </optgroup>
    </select>
  );
}
