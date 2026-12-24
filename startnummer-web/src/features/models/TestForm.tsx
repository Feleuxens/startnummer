import { useState } from 'react';
import type { SubmitEvent } from 'react';
import type { Schema } from '../../api/types';
import { deviceNames } from './model';
import type { Device, Options, Setup } from './model';

const MAX_SETUPS = 36;

function Choices<T extends string>({
  legend,
  entries,
  chosen,
  onChange,
}: {
  legend: string;
  entries: { id: T; label: string; detail?: string }[];
  chosen: T[];
  onChange: (chosen: T[]) => void;
}) {
  return (
    <fieldset className="test-choices">
      <legend>{legend}</legend>
      {entries.map(({ id, label, detail }) => (
        <label key={id}>
          <input
            type="checkbox"
            checked={chosen.includes(id)}
            onChange={(event) =>
              onChange(
                entries
                  .map((entry) => entry.id)
                  .filter((entry) =>
                    entry === id ? event.target.checked : chosen.includes(entry),
                  ),
              )
            }
          />
          <span>
            {label}
            {detail && <small>{detail}</small>}
          </span>
        </label>
      ))}
    </fieldset>
  );
}

export default function TestForm({
  albums,
  options,
  devices,
  busy,
  onStart,
}: {
  albums: Schema['BatchSummary'][];
  options: Options;
  devices: Device[];
  busy: boolean;
  onStart: (request: Schema['ModelTestRequest']) => void;
}) {
  const [album, setAlbum] = useState(albums[0]?.id ?? '');
  const [people, setPeople] = useState([options.setup.person_model]);
  const [faces, setFaces] = useState([options.setup.face_model]);
  const [numbers, setNumbers] = useState([options.setup.number_model]);
  const [chosen, setDevices] = useState<Device[]>(devices.slice(-1));
  const [faceSize, setFaceSize] = useState(options.setup.face_image_size);
  const [numberSize, setNumberSize] = useState(String(options.setup.number_image_size));
  const [minutes, setMinutes] = useState('30');
  const used = chosen.filter((device) => devices.includes(device));
  const setups = people.length * faces.length * numbers.length * used.length;
  const runs = (people.length + faces.length + numbers.length) * used.length;
  const models = <T extends string>(task: string) =>
    options.models
      .filter((model) => model.task === task)
      .map((model) => ({
        id: model.id as T,
        label: model.label,
        detail: model.commercial_use
          ? model.license
          : `${model.license}; not free for commercial use`,
      }));

  return (
    <form
      aria-label="New model test"
      onSubmit={(event: SubmitEvent<HTMLFormElement>) => {
        event.preventDefault();
        onStart({
          batch_id: album,
          person_models: people,
          face_models: faces,
          number_models: numbers,
          devices: used,
          face_image_size: faceSize,
          number_image_size: Number(numberSize),
          keep_minutes: Number(minutes),
        });
      }}
    >
      <label className="test-album">
        Album
        <select value={album} onChange={(event) => setAlbum(event.target.value)}>
          {albums.map((entry) => (
            <option key={entry.id} value={entry.id}>
              {entry.name} ({entry.photo_count} photos)
            </option>
          ))}
        </select>
        <small>Approved photos are the reference for correct, wrong, and missed people.</small>
      </label>
      <div className="test-options">
        <Choices
          legend="Finding people"
          entries={models<Setup['person_model']>('people')}
          chosen={people}
          onChange={setPeople}
        />
        <Choices
          legend="Recognizing faces"
          entries={models<Setup['face_model']>('faces')}
          chosen={faces}
          onChange={setFaces}
        />
        <Choices
          legend="Reading numbers"
          entries={models<Setup['number_model']>('numbers')}
          chosen={numbers}
          onChange={setNumbers}
        />
        <Choices
          legend="Device"
          entries={devices.map((id) => ({ id, label: deviceNames[id] ?? id }))}
          chosen={used}
          onChange={setDevices}
        />
      </div>
      <div className="test-options">
        <label>
          Photo size for finding faces
          <select
            value={faceSize}
            onChange={(event) =>
              setFaceSize(Number(event.target.value) as Setup['face_image_size'])
            }
          >
            {[640, 960, 1280].map((size) => (
              <option key={size}>{size}</option>
            ))}
          </select>
        </label>
        <label>
          Photo size for reading numbers
          <input
            type="number"
            min="640"
            max="6000"
            required
            value={numberSize}
            onChange={(event) => setNumberSize(event.target.value)}
          />
        </label>
        <label>
          Keep open afterwards (minutes)
          <input
            type="number"
            min="5"
            max="240"
            required
            value={minutes}
            onChange={(event) => setMinutes(event.target.value)}
          />
          <small>Starts when the models finish. Then the face data is deleted.</small>
        </label>
      </div>
      <div className="actions">
        <button
          className="primary"
          type="submit"
          disabled={busy || !album || !setups || setups > MAX_SETUPS}
        >
          Start test
        </button>
        <span className="muted">
          {setups > MAX_SETUPS
            ? `${setups} combinations; choose at most ${MAX_SETUPS}.`
            : setups
              ? `${setups} ${setups === 1 ? 'combination' : 'combinations'} from ${runs} model runs. Other albums may have to wait.`
              : 'Choose at least one option in each group.'}
        </span>
      </div>
    </form>
  );
}
