import { useState } from 'react';
import type { SubmitEvent } from 'react';
import type { Schema, Photo, Edit, FaceView } from '../../api/types';
import DisciplineSelect from '../../components/DisciplineSelect';
import type { Discipline } from '../../components/DisciplineSelect';
import AddPerson from './AddPerson';
import type { PersonToAdd } from './api';
import SubjectEditor from './SubjectEditor';
import type { SubjectDraft } from './SubjectEditor';
import { approved, canApprove, numberChoices, rosterPersonLabel } from './model';
import { availableKinds, photoPlacings, placingLabel, rankingLabels } from './placings';
import type { RankingKind } from './placings';
import { galleryNames } from './galleries';
import type { GalleryKind } from './galleries';

export default function PhotoEditor({
  photo,
  target,
  targetCreates,
  roster,
  disciplines,
  album,
  subject,
  setSubject,
  faces,
  busy,
  onDirty,
  onSave,
  onApprove,
  onUnapprove,
  onRefreshSuggestion,
  onFindMatches,
  onAddPerson,
  onRemovePerson,
  onOverrideCaptionName,
}: {
  photo: Photo;
  // The gallery the batch publishes to.
  target: GalleryKind | null;
  // Whether Apply adds photos the target doesn't have.
  targetCreates: boolean;
  roster: Schema['EntryList'];
  disciplines: Discipline[];
  album: Schema['Album'];
  subject: number | null;
  setSubject: (subject: number | null) => void;
  faces: FaceView;
  busy: boolean;
  onDirty: (dirty: boolean) => void;
  onSave: (patch: Edit) => Promise<void>;
  onApprove: () => Promise<void>;
  onUnapprove: () => Promise<void>;
  onRefreshSuggestion: () => Promise<void>;
  onFindMatches: (subject: number) => Promise<void>;
  onAddPerson: (person: PersonToAdd) => Promise<void>;
  onRemovePerson: (subject: number) => Promise<void>;
  onOverrideCaptionName: (name: string) => void;
}) {
  const [caption, setCaption] = useState(photo.caption ?? '');
  const [replace, setReplace] = useState(photo.replace_existing ?? false);
  const [patch, setPatch] = useState<Partial<Edit>>({});
  const [dirty, setDirty] = useState(false);
  const [subjectEdits, setSubjectEdits] = useState<Record<number, SubjectDraft>>({});
  const [useGenerated, setUseGenerated] = useState(false);
  const record = photo.analysis?.record;
  // Every gallery that has this photo, the publishing one first.
  const places = [
    ...(photo.destination ? [photo.destination] : []),
    ...(photo.placements ?? []).map((placement) => placement.destination),
  ];
  const subjects = record?.subjects ?? [];
  const mark = () => {
    setDirty(true);
    onDirty(true);
  };
  const update = (values: Partial<Edit>) => {
    setPatch((previous) => ({ ...previous, ...values }));
    mark();
  };
  const discipline = record?.event.discipline?.value ?? '';
  const running = album.sport === 'running';
  const hasDisciplines = album.sport !== 'handball';
  const chosenDiscipline = 'discipline' in patch ? (patch.discipline ?? '') : discipline;
  const savedPlacing = record?.event.sport === 'running' ? (record.event.placing ?? null) : null;
  const placing = 'placing' in patch ? (patch.placing ?? null) : savedPlacing;
  const placings = running ? photoPlacings(photo, chosenDiscipline, album.results ?? []) : [];
  const rankings = availableKinds(placings);

  const updateSubject = (index: number, draft: SubjectDraft) => {
    setSubjectEdits((previous) => ({ ...previous, [index]: draft }));
    mark();
  };

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const body: Edit = {
      revision: photo.revision ?? 0,
      replace_existing: replace,
      conflicts_resolved: photo.conflicts_resolved,
      use_generated_caption: useGenerated,
      ...patch,
      subjects: Object.entries(subjectEdits).map(([key, draft]) => {
        const index = Number(key);
        const identityChanged = ['athlete_name', 'roster_bib', 'roster_index', 'bib', 'club'].some(
          (key) => key in draft,
        );
        return {
          ...draft,
          subject: index,
          ...(identityChanged &&
          faces.available &&
          faces.session_id &&
          faces.photos[photo.id]?.some((face) => face.subject === index)
            ? { face_session_id: faces.session_id }
            : {}),
        };
      }),
    };
    if (!useGenerated && caption !== (photo.caption ?? '')) body.caption = caption;
    void onSave(body);
  }

  return (
    <form className="editor" onSubmit={submit}>
      <fieldset className="editor-fields" disabled={busy}>
        {record?.failure_reason && <p className="error-text">{record.failure_reason}</p>}
        <div className="caption-compare">
          <div>
            <h3>
              {photo.destination
                ? `Current description in ${galleryNames[photo.destination.gallery]}`
                : 'Current gallery description'}
            </h3>
            <p>
              {photo.destination
                ? photo.current_description || 'Empty'
                : target && targetCreates
                  ? `Not in ${galleryNames[target]} yet. Apply adds it.`
                  : 'No gallery destination'}
            </p>
            {places.length > 0 && (
              <p className="photo-places muted">
                In{' '}
                {places.map((destination, index) => (
                  <span key={destination.page_url}>
                    {index > 0 && ', '}
                    <a href={destination.page_url} target="_blank" rel="noreferrer">
                      {galleryNames[destination.gallery]}
                    </a>
                  </span>
                ))}
              </p>
            )}
          </div>
          <label>
            Reviewed caption
            <textarea
              value={caption}
              rows={4}
              onChange={(event) => {
                setCaption(event.target.value);
                setUseGenerated(false);
                mark();
              }}
            />
          </label>
        </div>
        {record && (
          <button
            type="button"
            className="refresh-caption"
            disabled={busy || dirty}
            onClick={() => void onRefreshSuggestion()}
          >
            Refresh caption suggestion
          </button>
        )}
        {record && ((photo.proposal ?? '') !== caption || photo.caption_edited) && (
          <details open={photo.caption_edited}>
            <summary>Analysis suggestion</summary>
            <p>{photo.proposal || 'No included person has a matched name.'}</p>
            <button
              type="button"
              onClick={() => {
                setCaption(photo.proposal ?? '');
                setUseGenerated(true);
                mark();
              }}
            >
              Use generated caption
            </button>
          </details>
        )}
        {photo.caption_edited &&
          !useGenerated &&
          subjects.some(
            (item, index) =>
              subjectEdits[index]?.excluded_from_caption ?? item.excluded_from_caption,
          ) && (
            <p className="muted">
              Your manually edited caption is kept. Save the changes to see the updated generated
              suggestion.
            </p>
          )}
        {photo.current_description && (
          <label className="check-row">
            <input
              type="checkbox"
              checked={replace}
              onChange={(event) => {
                setReplace(event.target.checked);
                mark();
              }}
            />
            Replace the existing gallery description
          </label>
        )}
        <section className="evidence">
          <h3>Subjects and evidence</h3>
          {!subjects.length && record && <p className="muted">No subjects detected.</p>}
          <AddPerson roster={roster} empty={!subjects.length} dirty={dirty} onAdd={onAddPerson} />
          {subjects.length > 1 && (
            <p className="muted">Edit any person, then save all corrections together.</p>
          )}
          {subjects.map((item, index) => {
            const draft = subjectEdits[index];
            const sourceName = item.athlete?.value.name;
            const excluded = draft?.excluded_from_caption ?? item.excluded_from_caption;
            const chosen =
              draft?.roster_index != null
                ? roster.athletes?.[draft.roster_index]
                : draft?.roster_bib
                  ? roster.athletes?.find((person) => person.bib === draft.roster_bib)
                  : undefined;
            const choices = numberChoices(roster, item);
            const name =
              draft?.athlete_name || chosen?.name || item.athlete?.value.name || 'Name not matched';
            return (
              <div className="subject-item" key={index}>
                <div className="subject-choice">
                  <button
                    type="button"
                    className={`subject-row ${subject === index ? 'selected' : ''}`}
                    aria-expanded={subject === index}
                    onClick={() => setSubject(subject === index ? null : index)}
                  >
                    <span>{index + 1}</span>
                    <div>
                      <strong>{name}</strong>
                      <small>
                        {item.bibs
                          ?.map(
                            (bib) =>
                              `${bib.value} · ${Math.round(bib.confidence * 100)}% · ${bib.source}`,
                          )
                          .join(' / ') ||
                          (item.added_manually && item.athlete?.value.bib
                            ? `Bib ${item.athlete.value.bib}`
                            : 'No bib read')}
                      </small>
                      {item.athlete && (
                        <small>
                          {Math.round(item.athlete.confidence * 100)}% · {item.athlete.source} ·{' '}
                          {item.athlete.note}
                        </small>
                      )}
                      {excluded && <small>Excluded from caption</small>}
                      {draft && <small>Unsaved changes</small>}
                    </div>
                  </button>
                  <button
                    type="button"
                    className="subject-exclusion"
                    aria-label={`${excluded ? 'Include' : 'Exclude'} person ${index + 1} ${excluded ? 'in' : 'from'} caption`}
                    onClick={() =>
                      updateSubject(index, { ...draft, excluded_from_caption: !excluded })
                    }
                  >
                    {excluded ? 'Include' : 'Exclude'}
                  </button>
                </div>
                {choices.length > 0 && (
                  <div
                    className="number-choices"
                    role="group"
                    aria-label={`Players for person ${index + 1}`}
                  >
                    {choices.map(({ person, index: rosterIndex }) => (
                      <button
                        type="button"
                        key={rosterIndex}
                        aria-pressed={draft?.roster_index === rosterIndex}
                        onClick={() =>
                          updateSubject(index, {
                            ...(draft?.excluded_from_caption != null && {
                              excluded_from_caption: draft.excluded_from_caption,
                            }),
                            roster_index: rosterIndex,
                          })
                        }
                      >
                        {rosterPersonLabel(person)}
                      </button>
                    ))}
                  </div>
                )}
                {subject === index && (
                  <SubjectEditor
                    subject={item}
                    roster={roster}
                    draft={subjectEdits[index] ?? {}}
                    onChange={(draft) => updateSubject(index, draft)}
                    canFindMatches={
                      !busy &&
                      !dirty &&
                      faces.available &&
                      faces.propagation_available &&
                      item.athlete?.source === 'manual' &&
                      !!faces.photos[photo.id]?.some((face) => face.subject === index)
                    }
                    onFindMatches={() => void onFindMatches(index)}
                    canRemove={!busy && !dirty}
                    onRemove={() => void onRemovePerson(index)}
                    onOverrideCaptionName={
                      sourceName ? () => onOverrideCaptionName(sourceName) : undefined
                    }
                  />
                )}
              </div>
            );
          })}
        </section>
        {record && hasDisciplines && (
          <label>
            {running ? 'Race' : 'Discipline'}
            <DisciplineSelect
              value={chosenDiscipline}
              allLabel={running ? 'All races' : undefined}
              options={disciplines}
              photos={[photo]}
              roster={roster}
              disabled={busy}
              onChange={(value) => update({ discipline: value })}
            />
            {record.event.discipline?.note && (
              <small>
                {record.event.discipline.source} · {record.event.discipline.note}
              </small>
            )}
            {running && !album.races?.length && (
              <small>This album has no races yet. Add them under Edit album….</small>
            )}
          </label>
        )}
        {(rankings.length > 0 || placing) && (
          <div className="placing-choice">
            <label className="check-row">
              <input
                type="checkbox"
                checked={!!placing}
                onChange={(event) =>
                  update({ placing: event.target.checked ? (rankings[0] ?? null) : null })
                }
              />
              Include placing in caption
            </label>
            {placing && rankings.length > 1 && (
              <select
                aria-label="Ranking"
                value={placing}
                onChange={(event) => update({ placing: event.target.value as RankingKind })}
              >
                {[...new Set([...rankings, placing])].map((kind) => (
                  <option key={kind} value={kind}>
                    {rankingLabels[kind]}
                  </option>
                ))}
              </select>
            )}
            <small>
              {placings
                .filter((item) => item.placing.kind === (placing ?? rankings[0]))
                .map(placingLabel)
                .join(' · ') || 'Nobody in this photo has a published placing in this race.'}
            </small>
          </div>
        )}
        <div className="editor-actions">
          <button type="submit" disabled={busy || !dirty}>
            {busy ? 'Working…' : 'Save caption and corrections'}
          </button>
          {approved(photo) ? (
            <button type="button" disabled={busy} onClick={() => void onUnapprove()}>
              Unapprove this photo
            </button>
          ) : (
            <button
              type="button"
              className="primary"
              disabled={busy || dirty || !canApprove(photo)}
              onClick={() => void onApprove()}
            >
              Approve this photo
            </button>
          )}
        </div>
      </fieldset>
    </form>
  );
}
