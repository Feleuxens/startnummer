import { thresholdFields } from './model';
import type { Options, Thresholds } from './model';

/** One slider and number box per threshold, limited to the values the server accepts. */
export default function ThresholdFields({
  options,
  thresholds,
  onChange,
}: {
  options: Options;
  thresholds: Thresholds;
  onChange: (thresholds: Thresholds) => void;
}) {
  return (
    <div className="threshold-fields">
      {thresholdFields.map(({ name, label, help }) => {
        const range = options.ranges[name]!;
        const shared = {
          min: range.minimum,
          max: range.maximum,
          step: name === 'face_height' ? 1 : 0.01,
          value: thresholds[name],
          onChange: (event: { target: HTMLInputElement }) => {
            const value = event.target.valueAsNumber;
            if (!Number.isNaN(value)) onChange({ ...thresholds, [name]: value });
          },
        };
        return (
          <div className="threshold-field" key={name}>
            <label>
              {label}
              <input type="number" required aria-describedby={`help-${name}`} {...shared} />
            </label>
            <input type="range" aria-label={`${label} slider`} {...shared} />
            <small id={`help-${name}`} className="muted">
              {help}
            </small>
          </div>
        );
      })}
    </div>
  );
}
