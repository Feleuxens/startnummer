import { useEffect, useRef, useState } from 'react';
import type { Schema } from '../../api/types';
import { message } from '../../api/client';
import OpenTest from './OpenTest';
import ResultTable from './ResultTable';
import TestForm from './TestForm';
import {
  closeTest,
  deleteTest,
  deviceNames,
  getOptions,
  getTests,
  modelLabel,
  startTest,
  thresholdFields,
} from './model';
import type { ModelTest, Options, TestedSetup } from './model';

const active = (test: ModelTest) => ['queued', 'running', 'open'].includes(test.state);
const states: Record<ModelTest['state'], string> = {
  queued: 'Waiting',
  running: 'Running',
  open: 'Open',
  closed: 'Closed',
  failed: 'Failed',
};

function Runs({ test, options }: { test: ModelTest; options: Options }) {
  return (
    <ul className="test-runs">
      {test.runs.map((run) => (
        <li key={`${run.device}-${run.model}`}>
          <span>
            {modelLabel(options, run.model)} · {deviceNames[run.device] ?? run.device}
          </span>
          <span className={run.state === 'failed' ? 'error-text' : 'muted'}>
            {run.state === 'done'
              ? `${run.ms_per_photo == null ? '–' : Math.round(run.ms_per_photo)} ms per photo, loaded in ${(run.load_seconds ?? 0).toFixed(1)} s`
              : run.state === 'running'
                ? `${test.completed} of ${test.photos} photos`
                : run.state === 'failed'
                  ? run.error
                  : test.state === 'closed'
                    ? 'Not run'
                    : 'Waiting'}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** What changed from the thresholds the test started with. */
function changes(test: ModelTest, kept: TestedSetup) {
  const original = test.setups.find(
    ({ setup, device }) =>
      device === kept.device &&
      setup.person_model === kept.setup.person_model &&
      setup.face_model === kept.setup.face_model &&
      setup.number_model === kept.setup.number_model,
  );
  return (
    thresholdFields
      .filter(({ name }) => original?.setup.thresholds[name] !== kept.setup.thresholds[name])
      .map(({ name, label }) => `${label} ${kept.setup.thresholds[name]}`)
      .join(', ') || 'Starting thresholds'
  );
}

export default function ModelTests({ albums }: { albums: Schema['BatchSummary'][] }) {
  const [options, setOptions] = useState<Options | null>(null);
  const [overview, setOverview] = useState<Schema['ModelTestOverview'] | null>(null);
  const [error, setError] = useState('');
  const [loadError, setLoadError] = useState('');
  const [busy, setBusy] = useState(false);
  const alive = useRef(true);

  async function refresh() {
    try {
      const result = await getTests();
      if (!alive.current) return;
      setOverview(result);
      setLoadError('');
    } catch (failure) {
      if (alive.current) setLoadError(message(failure));
    }
  }
  async function run(work: () => Promise<unknown>) {
    setBusy(true);
    setError('');
    try {
      await work();
      await refresh();
    } catch (failure) {
      setError(message(failure));
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    alive.current = true;
    void run(async () => setOptions(await getOptions()));
    const timer = window.setInterval(() => void refresh(), 2000);
    return () => {
      alive.current = false;
      window.clearInterval(timer);
    };
  }, []);

  const current = overview?.tests.find(active);
  const finished = overview?.tests.filter((test) => !active(test)) ?? [];
  return (
    <div className="administration model-tests">
      <div className="title-row">
        <div>
          <h1>Model tests</h1>
          <p>
            Compare models and thresholds on one of your albums. Its captions, approvals, and face
            session stay as they are.
          </p>
        </div>
        {current && (
          <button
            disabled={busy}
            onClick={() => {
              if (
                current.state !== 'open' ||
                window.confirm('Close this test? Its settings, counts, and timings are kept.')
              )
                void run(() => closeTest(current.id));
            }}
          >
            {current.state === 'open' ? 'Close test' : 'Cancel test'}
          </button>
        )}
      </div>
      {(error || loadError) && (
        <p className="message error" role="alert">
          {error || loadError}
        </p>
      )}
      {(!options || !overview) && !error && !loadError && <p role="status">Loading model tests…</p>}
      {options && overview && (
        <>
          {current ? (
            <section aria-labelledby="current-title">
              <h2 id="current-title">
                {current.album_name} <span className="muted">· {states[current.state]}</span>
              </h2>
              {current.state === 'queued' && (
                <p className="muted">
                  {overview.worker_reachable
                    ? 'Starts when no album is waiting for analysis.'
                    : 'The analysis worker is unavailable. The test starts when it’s running again.'}
                </p>
              )}
              <Runs test={current} options={options} />
              {current.state === 'open' && (
                <OpenTest
                  key={current.id}
                  test={current}
                  options={options}
                  onChanged={() => void refresh()}
                />
              )}
            </section>
          ) : !overview.worker_reachable ? (
            <p>The analysis worker is unavailable. Start it to test models.</p>
          ) : !overview.devices.length ? (
            <p>This worker has no models installed. Install a device profile first.</p>
          ) : !albums.length ? (
            <p>Import an album first.</p>
          ) : (
            <TestForm
              albums={albums}
              options={options}
              devices={overview.devices}
              busy={busy}
              onStart={(request) => void run(() => startTest(request))}
            />
          )}
          {finished.length > 0 && (
            <section aria-labelledby="finished-title">
              <h2 id="finished-title">Finished tests</h2>
              {finished.map((test) => (
                <details key={test.id} className="integration-panel">
                  <summary>
                    <span className="integration-summary">
                      <span className="integration-name">{test.album_name}</span>
                      <span className="integration-state">
                        {new Date(test.created_at).toLocaleString()} · {test.photos} photos ·{' '}
                        {states[test.state]}
                      </span>
                    </span>
                  </summary>
                  <div className="integration-settings">
                    {test.error && <p className="error-text">{test.error}</p>}
                    <Runs test={test} options={options} />
                    {test.setups.some((tested) => tested.score) && (
                      <ResultTable
                        test={test}
                        options={options}
                        caption="With the starting thresholds"
                        rows={test.setups}
                      />
                    )}
                    {test.kept.map((kept, index) => (
                      <ResultTable
                        key={index}
                        test={test}
                        options={options}
                        caption={changes(test, kept)}
                        rows={[kept]}
                      />
                    ))}
                    <button
                      disabled={busy}
                      onClick={() => {
                        if (window.confirm('Delete these test results?'))
                          void run(() => deleteTest(test.id));
                      }}
                    >
                      Delete results
                    </button>
                  </div>
                </details>
              ))}
            </section>
          )}
        </>
      )}
    </div>
  );
}
