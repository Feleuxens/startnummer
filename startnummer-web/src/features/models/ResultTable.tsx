import { deviceNames, setupLabel } from './model';
import type { ModelTest, Options, TestedSetup } from './model';

type Score = NonNullable<TestedSetup['score']>;

function Count({ value, before, better }: { value: number; before?: number; better?: 1 | -1 }) {
  const change = before === undefined ? 0 : value - before;
  return (
    <td>
      {value}
      {change !== 0 && (
        <span className={!better ? 'muted' : change * better > 0 ? 'positive' : 'error-text'}>
          {' '}
          ({change > 0 ? '+' : '−'}
          {Math.abs(change)})
        </span>
      )}
    </td>
  );
}

/** Milliseconds per photo for the three models of a setup, one after another. */
function time(test: ModelTest, tested: TestedSetup) {
  const { person_model, face_model, number_model } = tested.setup;
  const times = [person_model, face_model, number_model].map(
    (model) =>
      test.runs.find((run) => run.model === model && run.device === tested.device)?.ms_per_photo,
  );
  if (times.some((value) => value == null)) return '–';
  return `${Math.round(times.reduce<number>((sum, value) => sum + (value ?? 0), 0))} ms`;
}

export default function ResultTable({
  test,
  options,
  caption,
  rows,
  baseline,
  selected,
  onSelect,
}: {
  test: ModelTest;
  options: Options;
  caption: string;
  rows: TestedSetup[];
  /** Counts with the saved thresholds, to show what a change does. */
  baseline?: (Score | null)[];
  selected?: number;
  onSelect?: (index: number) => void;
}) {
  const compared = test.reference_photos > 0;
  return (
    <div className="table-scroll">
      <table className="result-table">
        <caption>{caption}</caption>
        <thead>
          <tr>
            <th scope="col">Setup</th>
            <th scope="col">Device</th>
            {compared && (
              <>
                <th scope="col">Correct</th>
                <th scope="col">Wrong</th>
                <th scope="col">Missed</th>
              </>
            )}
            <th scope="col">People named</th>
            <th scope="col">Photos to review</th>
            <th scope="col">Failed</th>
            <th scope="col">Time per photo</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((tested, index) => {
            const label = setupLabel(options, tested.setup);
            const score = tested.score;
            const before = baseline?.[index] ?? undefined;
            return (
              <tr key={index} className={index === selected ? 'selected' : ''}>
                <th scope="row">
                  {onSelect && score ? (
                    <label>
                      <input
                        type="radio"
                        name="tuned-setup"
                        checked={index === selected}
                        onChange={() => onSelect(index)}
                      />
                      {label}
                    </label>
                  ) : (
                    label
                  )}
                </th>
                <td>{deviceNames[tested.device] ?? tested.device}</td>
                {score ? (
                  <>
                    {compared && (
                      <>
                        <Count value={score.correct} before={before?.correct} better={1} />
                        <Count value={score.wrong} before={before?.wrong} better={-1} />
                        <Count value={score.missed} before={before?.missed} better={-1} />
                      </>
                    )}
                    <Count value={score.people_named} before={before?.people_named} />
                    <Count value={score.needs_review} before={before?.needs_review} better={-1} />
                    <Count value={score.failed} />
                  </>
                ) : (
                  <td colSpan={compared ? 6 : 3}>No result; one of its models failed</td>
                )}
                <td>{time(test, tested)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
