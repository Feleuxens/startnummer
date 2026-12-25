import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';

const headers = { 'X-Requested-With': 'Startnummer' };

async function signIn(page: Page) {
  await page.goto('/');
  await page.getByLabel('Username', { exact: true }).fill('photographer');
  await page.getByLabel('Password', { exact: true }).fill('browser-test-only');
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Saved albums', exact: true })).toBeVisible();
}

test('compare models on an approved album, tune thresholds, and use them as default', async ({
  page,
}) => {
  await signIn(page);
  // Approved photos of Alex Example; the fake models see bib 12 in every photo.
  const created = await page.request.post('/fixture/photo-order', { headers });
  const album = (await created.json()).album;
  await page.getByRole('button', { name: 'Model tests', exact: true }).click();
  const form = page.getByRole('form', { name: 'New model test' });
  await form.getByLabel('Album').selectOption(album.id);
  await form.getByLabel('RTMO-s').check();
  await form.getByLabel('PP-OCRv6 medium').check();
  await form.getByLabel('Apple (CoreML)').uncheck();
  await expect(form.getByRole('button', { name: 'Start test', exact: true })).toBeDisabled();
  await form.getByLabel('CPU', { exact: true }).check();
  await expect(form).toContainText('4 combinations from 5 model runs');
  await form.getByLabel(/^Keep open afterwards/).fill('20');
  await page.screenshot({ path: 'test-results/models-form.png', fullPage: true });
  await form.getByRole('button', { name: 'Start test', exact: true }).click();

  const table = page.getByRole('table', { name: 'Compared with 4 approved photos' });
  await expect(table).toBeVisible({ timeout: 30_000 });
  const first = table.getByRole('row', { name: /YOLO11n pose .* PP-OCRv6 small/ });
  await expect(first.getByRole('cell').nth(1)).toHaveText('0');
  await expect(first.getByRole('cell').nth(3)).toHaveText('4');
  await expect(page.getByText('Up to date.')).toBeVisible({ timeout: 15_000 });

  await page.getByRole('button', { name: 'Look through photos', exact: true }).click();
  const viewer = page.getByRole('dialog');
  await expect(viewer).toContainText('1 / 4');
  await expect(viewer).toContainText('Approved caption');
  await expect(viewer).toContainText('Caption for photo');
  // The approved caption, and all four setups beside the photo.
  await expect(viewer.getByRole('heading', { level: 4 })).toHaveCount(5);
  await expect(viewer.getByText('Missed: Alex Example (12)')).toHaveCount(2);
  await expect(viewer.getByText('✓ correct')).toHaveCount(2);
  await page.screenshot({ path: 'test-results/models-viewer.png' });
  const firstName = await viewer.getByRole('heading', { level: 2 }).textContent();
  await page.keyboard.press('ArrowRight');
  await expect(viewer).toContainText('2 / 4');
  await expect(viewer.getByRole('heading', { level: 2 })).not.toHaveText(firstName ?? '');
  await viewer.getByRole('button', { name: 'Next photo', exact: true }).click();
  await viewer.getByRole('button', { name: 'Next photo', exact: true }).click();
  await expect(viewer).toContainText('4 / 4');
  await expect(viewer.getByRole('button', { name: 'Next photo', exact: true })).toBeDisabled();
  await page.keyboard.press('ArrowLeft');
  await expect(viewer).toContainText('3 / 4');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({ path: 'test-results/models-viewer-mobile.png' });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.keyboard.press('Escape');
  await expect(viewer).toBeHidden();

  const confidence = page.getByLabel('Number confidence for naming', { exact: true });
  await confidence.fill('0.6');
  await expect(first.getByRole('cell').nth(1)).toHaveText('4 (+4)');
  await expect(first.getByRole('cell').nth(3)).toHaveText('0 (−4)');
  await page.getByLabel(/^Show/).selectOption('changed');
  const photos = page.getByRole('region', { name: 'Photos', exact: true });
  await expect(photos).toContainText('4 photos');
  await expect(photos.getByRole('listitem').first()).toContainText('Alex Example (12)');
  await expect(photos.getByRole('listitem').first()).toContainText('Nobody named');
  await photos
    .getByRole('button', { name: /^Compare results for/ })
    .first()
    .click();
  await expect(viewer).toContainText('Before the change');
  await viewer.getByRole('button', { name: 'Close photo', exact: true }).click();
  await page.screenshot({ path: 'test-results/models-open.png', fullPage: true });
  await page.getByRole('button', { name: 'Keep these counts', exact: true }).click();
  await expect(page.getByText('These counts stay after the test closes.')).toBeVisible();

  page.once('dialog', (dialog) => dialog.accept());
  await page.getByRole('button', { name: 'Use as default', exact: true }).click();
  await expect(page.getByText('Saved as the default for new analyses.')).toBeVisible();
  const saved = await (await page.request.get('/api/admin/analysis')).json();
  expect(saved.setup.thresholds.number_confidence).toBe(0.6);

  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({ path: 'test-results/models-mobile.png', fullPage: true });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.setViewportSize({ width: 1440, height: 1000 });

  page.once('dialog', (dialog) => dialog.accept());
  await page.getByRole('button', { name: 'Close test', exact: true }).click();
  const finished = page.getByRole('region', { name: 'Finished tests', exact: true });
  await finished.locator('summary').click();
  await expect(
    finished.getByRole('table', { name: 'Number confidence for naming 0.6' }),
  ).toContainText('YOLO11n pose');
  await expect(finished).not.toContainText('Alex Example');
  // The album itself is unchanged.
  const batch = (await (await page.request.get(`/api/batches/${album.id}`)).json()).batch;
  expect(batch.photos.map((photo: { caption: string }) => photo.caption)).toContain(
    'Caption for photo 1',
  );
  page.once('dialog', (dialog) => dialog.accept());
  await finished.getByRole('button', { name: 'Delete results', exact: true }).click();
  await expect(finished).toBeHidden();
});

test('models keep their own thresholds and show their license', async ({ page }) => {
  await signIn(page);
  await page.getByRole('button', { name: 'Administration', exact: true }).click();
  const section = page.getByRole('region', { name: 'Models and thresholds', exact: true });
  const similarity = section.getByLabel('Face match similarity', { exact: true });
  await similarity.fill('0.5');
  await expect(section).toContainText('Non-commercial research only');
  await section.getByLabel('Recognizing faces').selectOption('yunet-sface');
  await expect(similarity).toHaveValue('0.59');
  await expect(section).toContainText('License: MIT + Apache-2.0');
  await section.screenshot({ path: 'test-results/models-settings.png' });
  await section.getByRole('button', { name: 'Save models and thresholds', exact: true }).click();
  await expect(section.getByRole('status')).toContainText('Models and thresholds saved.');
  await page.reload();
  await page.getByRole('button', { name: 'Administration', exact: true }).click();
  await expect(section.getByLabel('Recognizing faces')).toHaveValue('yunet-sface');
  await section.getByLabel('Recognizing faces').selectOption('buffalo_l');
  await expect(similarity).toHaveValue('0.5');
  page.once('dialog', (dialog) => dialog.dismiss());
  await page.getByRole('button', { name: 'Model tests', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Administration', exact: true })).toBeVisible();
});

test('presets fill in tuned values that can still be changed', async ({ page }) => {
  await signIn(page);
  await page.getByRole('button', { name: 'Administration', exact: true }).click();
  const section = page.getByRole('region', { name: 'Models and thresholds', exact: true });
  const preset = section.getByLabel('Preset');
  const height = section.getByLabel('Smallest face height (pixels)', { exact: true });
  const shirts = section.getByLabel('Shirt colour similarity', { exact: true });
  await expect(preset.locator('option:checked')).toHaveText('Own combination');
  await shirts.fill('0.6');

  await preset.selectOption('Best result');
  await expect(section.getByLabel('Finding people')).toHaveValue('rtmo-m');
  await expect(height).toHaveValue('201');
  await preset.selectOption('Commercial use');
  await expect(section.getByLabel('Finding people')).toHaveValue('rtmo-s');
  await expect(section.getByLabel('Recognizing faces')).toHaveValue('yunet-sface');
  await expect(section).not.toContainText('Non-commercial');
  await expect(shirts).toHaveValue('0.6');
  await section.screenshot({ path: 'test-results/models-preset.png' });
  await section.getByRole('button', { name: 'Save models and thresholds', exact: true }).click();
  await expect(section.getByRole('status')).toContainText('Models and thresholds saved.');
  await expect(preset.locator('option:checked')).toHaveText('Commercial use');

  await height.fill('120');
  await expect(preset.locator('option:checked')).toHaveText('Own combination');
  await section.getByRole('button', { name: 'Save models and thresholds', exact: true }).click();
  await expect(section.getByRole('status')).toContainText('Models and thresholds saved.');
  await page.reload();
  await page.getByRole('button', { name: 'Administration', exact: true }).click();
  await expect(height).toHaveValue('120');
  await expect(section.getByLabel('Finding people')).toHaveValue('rtmo-s');
});
