import { useEffect, useRef, useState } from 'react';
import type { SubmitEvent } from 'react';
import { message } from '../../api/client';
import ThresholdFields from './ThresholdFields';
import { applyPreset, getOptions, matchesPreset, saveSetup, selectModels } from './model';
import type { Choice, Options, Setup } from './model';

const choices: { field: keyof Choice; task: string; label: string }[] = [
  { field: 'person_model', task: 'people', label: 'Finding people' },
  { field: 'face_model', task: 'faces', label: 'Recognizing faces' },
  { field: 'number_model', task: 'numbers', label: 'Reading numbers' },
];

export default function AnalysisSettings({ onDirty }: { onDirty: (dirty: boolean) => void }) {
  const [options, setOptions] = useState<Options | null>(null);
  const [setup, setSetup] = useState<Setup | null>(null);
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const alive = useRef(true);

  function show(result: Options) {
    if (!alive.current) return;
    setOptions(result);
    setSetup(result.setup);
    setDirty(false);
    onDirty(false);
  }
  async function run(work: () => Promise<Options>, done = '') {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      show(await work());
      setNotice(done);
    } catch (failure) {
      setError(message(failure));
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    alive.current = true;
    void run(getOptions);
    return () => {
      alive.current = false;
    };
  }, []);
  function edit(next: Setup) {
    setSetup(next);
    setDirty(true);
    setNotice('');
    onDirty(true);
  }

  return (
    <section aria-labelledby="models-title">
      <h2 id="models-title">Models and thresholds</h2>
      <p className="muted">
        Changes apply to albums you analyze from now on. Compare them on one of your albums under{' '}
        <strong>Model tests</strong> first.
      </p>
      {error && (
        <p className="message error" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="message" role="status">
          {notice}
        </p>
      )}
      {options && setup && (
        <form
          onSubmit={(event: SubmitEvent<HTMLFormElement>) => {
            event.preventDefault();
            void run(() => saveSetup(options.revision, setup), 'Models and thresholds saved.');
          }}
        >
          <fieldset disabled={busy}>
            <label>
              Preset
              <select
                value={options.presets.find((preset) => matchesPreset(setup, preset))?.id ?? ''}
                aria-describedby="help-preset"
                onChange={(event) => {
                  const preset = options.presets.find((entry) => entry.id === event.target.value);
                  if (preset) edit(applyPreset(options, setup, preset));
                }}
              >
                <option value="" disabled>
                  Own combination
                </option>
                {options.presets.map((preset) => (
                  <option key={preset.id} value={preset.id}>
                    {preset.label}
                  </option>
                ))}
              </select>
              <small id="help-preset">
                Fills in tuned models, photo sizes, and thresholds. Change anything below to make
                your own combination.
              </small>
            </label>
            {choices.map(({ field, task, label }) => {
              const model = options.models.find((entry) => entry.id === setup[field]);
              return (
                <label key={field}>
                  {label}
                  <select
                    value={setup[field]}
                    aria-describedby={`license-${field}`}
                    onChange={(event) =>
                      edit(selectModels(options, setup, { [field]: event.target.value }))
                    }
                  >
                    {options.models
                      .filter((entry) => entry.task === task)
                      .map((entry) => (
                        <option key={entry.id} value={entry.id}>
                          {entry.label}
                        </option>
                      ))}
                  </select>
                  <small id={`license-${field}`}>
                    License: {model?.license}. {model?.note}
                  </small>
                </label>
              );
            })}
            <p className="muted">
              A license covers the model file. It doesn’t prove the rights to the photos the model
              was trained on.
            </p>
            <h3>Speed</h3>
            <label>
              Photo size for finding faces (pixels)
              <select
                value={setup.face_image_size}
                onChange={(event) =>
                  edit({
                    ...setup,
                    face_image_size: Number(event.target.value) as Setup['face_image_size'],
                  })
                }
              >
                {[640, 960, 1280].map((size) => (
                  <option key={size}>{size}</option>
                ))}
              </select>
              <small>Smaller is faster and misses more distant faces.</small>
            </label>
            <label>
              Photo size for reading numbers (pixels)
              <input
                type="number"
                min="640"
                max="6000"
                step="1"
                required
                value={setup.number_image_size}
                onChange={(event) => {
                  const value = event.target.valueAsNumber;
                  if (!Number.isNaN(value)) edit({ ...setup, number_image_size: value });
                }}
              />
              <small>Smaller is faster and misses more small numbers.</small>
            </label>
            <h3>Thresholds</h3>
            <ThresholdFields
              options={options}
              thresholds={setup.thresholds}
              onChange={(thresholds) => edit({ ...setup, thresholds })}
            />
            <div className="actions">
              <button className="primary" type="submit" disabled={!dirty}>
                {busy ? 'Saving…' : 'Save models and thresholds'}
              </button>
              <button
                type="button"
                onClick={() => {
                  if (!dirty || window.confirm('Discard unsaved models and thresholds?'))
                    void run(getOptions);
                }}
              >
                Reload models and thresholds
              </button>
            </div>
          </fieldset>
        </form>
      )}
    </section>
  );
}
