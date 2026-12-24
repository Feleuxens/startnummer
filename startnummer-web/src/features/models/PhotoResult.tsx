import type { Outcome } from './model';

type Person = Outcome['people'][number];
const label = (person: Person) => `${person.name}${person.bib ? ` (${person.bib})` : ''}`;

/** What one setup makes of one photo, checked against the approved caption if there is one. */
export default function PhotoResult({
  title,
  note,
  outcome,
}: {
  title: string;
  note?: string;
  outcome?: Outcome;
}) {
  return (
    <div className="photo-result">
      <h4>
        {title}
        {note && <small>{note}</small>}
      </h4>
      {!outcome ? (
        <p className="muted">Loading…</p>
      ) : outcome.failed ? (
        <p className="error-text">Analysis failed</p>
      ) : (
        <>
          {outcome.people.length > 0 ? (
            <ul>
              {outcome.people.map((person, index) => (
                <li key={index}>
                  {label(person)}
                  {person.verdict && (
                    <span
                      className={`photo-verdict ${person.verdict === 'wrong' ? 'error-text' : 'positive'}`}
                    >
                      {' '}
                      {person.verdict === 'wrong' ? '✕ wrong' : '✓ correct'}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted">Nobody named</p>
          )}
          {outcome.missed_people.length > 0 && (
            <p className="error-text">Missed: {outcome.missed_people.map(label).join(', ')}</p>
          )}
          {outcome.numbers.length > 0 && (
            <p className="muted">Unmatched numbers: {outcome.numbers.join(', ')}</p>
          )}
          {outcome.needs_review && <p className="muted">Needs review</p>}
        </>
      )}
    </div>
  );
}
