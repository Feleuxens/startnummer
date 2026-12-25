import { api, unwrap } from '../../api/client';
import type { Schema } from '../../api/types';

export type Options = Schema['AnalysisOptions'];
export type Setup = Schema['AnalysisSetup-Output'];
export type Thresholds = Schema['Thresholds-Output'];
export type Preset = Schema['Preset'];
export type ModelTest = Schema['ModelTest'];
export type TestedSetup = Schema['TestedSetup'];
export type Evaluation = Schema['EvaluationResult'];
export type Outcome = Evaluation['photos'][number];
export type Device = Schema['Backend'];
export type ThresholdName = keyof Thresholds;
export type Choice = Pick<Setup, 'person_model' | 'face_model' | 'number_model'>;

export const deviceNames: Record<string, string> = {
  cpu: 'CPU',
  openvino: 'OpenVINO',
  cuda: 'NVIDIA (CUDA)',
  apple: 'Apple (CoreML)',
};

export const thresholdFields: { name: ThresholdName; label: string; help: string }[] = [
  {
    name: 'face_similarity',
    label: 'Face match similarity',
    help: 'Lower finds more photos of a person, and mixes up more people.',
  },
  {
    name: 'number_confidence',
    label: 'Number confidence for naming',
    help: 'How sure a number must be to name someone and the matching faces.',
  },
  {
    name: 'number_reading',
    label: 'Number reading confidence',
    help: 'Less certain numbers and names are ignored completely.',
  },
  {
    name: 'person_confidence',
    label: 'Person detection confidence',
    help: 'Lower finds more people who are partly hidden.',
  },
  {
    name: 'face_confidence',
    label: 'Face detection confidence',
    help: 'Lower finds more turned or blurred faces.',
  },
  {
    name: 'face_height',
    label: 'Smallest face height (pixels)',
    help: 'Leaves out small faces in the background.',
  },
  {
    name: 'shirt_similarity',
    label: 'Shirt colour similarity',
    help: 'Team matches only: how closely a shirt must match its team.',
  },
  {
    name: 'shirt_margin',
    label: 'Shirt colour margin',
    help: 'Team matches only: how much closer than the other team.',
  },
];

export const modelLabel = (options: Options, id: string) =>
  options.models.find((model) => model.id === id)?.label ?? id;

export const setupLabel = (options: Options, setup: Choice) =>
  [setup.person_model, setup.face_model, setup.number_model]
    .map((id) => modelLabel(options, id))
    .join(' · ');

/** Switch models. Each keeps its own detection and similarity values. */
export function selectModels(options: Options, setup: Setup, choice: Partial<Choice>): Setup {
  const next = { ...setup, ...choice };
  const { person_confidence, face_confidence, face_similarity } = setup.thresholds;
  const saved: Record<string, Record<string, number>> = {
    ...setup.saved,
    [setup.person_model]: { person_confidence },
    [setup.face_model]: { face_confidence, face_similarity },
  };
  const thresholds = {
    ...setup.thresholds,
    ...options.defaults[next.person_model],
    ...options.defaults[next.face_model],
    ...saved[next.person_model],
    ...saved[next.face_model],
  };
  delete saved[next.person_model];
  delete saved[next.face_model];
  return { ...next, thresholds, saved };
}

/** Fill in a preset. Values it doesn’t cover stay as they are. */
export function applyPreset(options: Options, setup: Setup, preset: Preset): Setup {
  const { person_model, face_model, number_model, face_image_size, number_image_size } = preset;
  const next = selectModels(options, setup, { person_model, face_model, number_model });
  return {
    ...next,
    face_image_size,
    number_image_size,
    thresholds: { ...next.thresholds, ...preset.thresholds },
  };
}

export const matchesPreset = (setup: Setup, preset: Preset) =>
  setup.person_model === preset.person_model &&
  setup.face_model === preset.face_model &&
  setup.number_model === preset.number_model &&
  setup.face_image_size === preset.face_image_size &&
  setup.number_image_size === preset.number_image_size &&
  Object.entries(preset.thresholds).every(
    ([name, value]) => setup.thresholds[name as ThresholdName] === value,
  );

export const getOptions = async () => unwrap(await api.GET('/api/admin/analysis'));
export const saveSetup = async (revision: number, setup: Setup) =>
  unwrap(await api.PUT('/api/admin/analysis', { body: { revision, setup } }));

export const getTests = async () => unwrap(await api.GET('/api/admin/model-tests'));
export const startTest = async (body: Schema['ModelTestRequest']) =>
  unwrap(await api.POST('/api/admin/model-tests', { body }));
const path = (test_id: string) => ({ params: { path: { test_id } } });
export const evaluate = async (
  id: string,
  setup: number,
  thresholds: Thresholds,
  signal: AbortSignal,
) =>
  unwrap(
    await api.POST('/api/admin/model-tests/{test_id}/evaluate', {
      ...path(id),
      body: { setup, thresholds },
      signal,
    }),
  );
export const keepResult = async (id: string, setup: number, thresholds: Thresholds) =>
  unwrap(
    await api.POST('/api/admin/model-tests/{test_id}/keep', {
      ...path(id),
      body: { setup, thresholds },
    }),
  );
export const closeTest = async (id: string) =>
  unwrap(await api.POST('/api/admin/model-tests/{test_id}/close', path(id)));
export const deleteTest = async (id: string) =>
  unwrap(await api.DELETE('/api/admin/model-tests/{test_id}', path(id)));
