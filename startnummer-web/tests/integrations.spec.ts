import { expect, test } from '@playwright/test';

test('configure, test, save, reload, and use an encrypted gallery connection', async ({ page }) => {
  await page.goto('/');
  await page.getByLabel('Username', { exact: true }).fill('photographer');
  await page.getByLabel('Password', { exact: true }).fill('browser-test-only');
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await page.getByRole('button', { name: 'Administration', exact: true }).click();
  const integration = page
    .getByRole('region', { name: 'Configured integrations', exact: true })
    .locator('details', { has: page.locator('.integration-name', { hasText: 'Chevereto' }) });
  const disclosure = integration.locator('summary');
  await expect(disclosure).toContainText('Not configured · Managed in Administration');
  await expect(integration.getByLabel('Gallery URL', { exact: true })).toBeHidden();
  await disclosure.focus();
  await page.keyboard.press('Enter');
  await integration.getByLabel('Gallery URL', { exact: true }).fill('http://gallery.test');
  await integration.getByLabel('Database host', { exact: true }).fill('db.test');
  await integration.getByLabel('Database name', { exact: true }).fill('gallery');
  await integration.getByLabel('Database username', { exact: true }).fill('synthetic-user');
  await integration.getByLabel('Database password', { exact: true }).fill('synthetic-secret');
  await disclosure.click();
  await expect(integration.getByLabel('Database host', { exact: true })).toBeHidden();
  await expect(disclosure).toContainText('Unsaved changes');
  await disclosure.focus();
  await page.keyboard.press('Space');
  await expect(integration.getByLabel('Database host', { exact: true })).toHaveValue('db.test');
  await expect(integration.getByLabel('Database password', { exact: true })).toHaveValue(
    'synthetic-secret',
  );
  await integration.getByRole('button', { name: 'Test connection', exact: true }).click();
  await expect(integration.getByRole('status')).toContainText('No descriptions were written');
  expect(
    (await (await page.request.get('/api/admin/integrations/chevereto')).json()).configured,
  ).toBe(false);
  page.once('dialog', (dialog) => dialog.dismiss());
  await page
    .getByRole('navigation', { name: 'Workspace', exact: true })
    .getByRole('button', { name: /^New batch/ })
    .click();
  await expect(page.getByRole('heading', { name: 'Administration', exact: true })).toBeVisible();

  const lifetime = page.getByLabel('Face-session lifetime (minutes)', { exact: true });
  await lifetime.fill('30');
  await integration.getByRole('button', { name: 'Save connection', exact: true }).click();
  await expect(integration.getByRole('status')).toContainText('Connection saved');
  await expect(integration.getByLabel('Database password', { exact: true })).toHaveValue('');
  page.once('dialog', (dialog) => dialog.dismiss());
  await page
    .getByRole('navigation', { name: 'Workspace', exact: true })
    .getByRole('button', { name: /^New batch/ })
    .click();
  await expect(lifetime).toHaveValue('30');
  await page.getByRole('button', { name: 'Save settings', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Settings saved.' })).toBeVisible();

  await page
    .getByRole('navigation', { name: 'Workspace', exact: true })
    .getByRole('button', { name: /^New batch/ })
    .click();
  await expect(page.getByLabel('Album URL', { exact: true })).toBeEnabled();
  await page.getByLabel('Album URL', { exact: true }).fill('http://gallery.test/album/a');
  await page.getByLabel('Roster HTML').setInputFiles({
    name: 'roster.html',
    mimeType: 'text/html',
    buffer: Buffer.from(
      '<html><div class="entryline"><div></div><div>12</div><div></div><div>Example Alex</div><div>Example Club</div><div></div><div></div><div>2000</div><div><a>100</a></div></div></html>',
    ),
  });
  await page.getByRole('button', { name: 'Import and preview', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Ready to analyze', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Administration', exact: true }).click();
  await expect(disclosure).toContainText('Configured · Managed in Administration');
  await disclosure.click();
  await expect(integration.getByLabel('Database host', { exact: true })).toHaveValue('db.test');
  await expect(integration.getByLabel('Database password', { exact: true })).toHaveValue('');
  const headers = { 'X-Requested-With': 'Startnummer' };
  const status = await (await page.request.get('/api/admin/integrations/chevereto')).json();
  expect(JSON.stringify(status)).not.toContain('synthetic-secret');
  const changed = await page.request.put('/api/admin/integrations/chevereto', {
    headers,
    data: {
      revision: status.revision,
      url: status.url,
      host: status.host,
      port: 3307,
      database: status.database,
      username: status.username,
      password: null,
    },
  });
  expect(changed.ok()).toBe(true);
  await integration.getByLabel('Database port', { exact: true }).fill('3310');
  await integration.getByRole('button', { name: 'Save connection', exact: true }).click();
  await expect(integration.getByRole('alert')).toContainText('changed');
  page.once('dialog', (dialog) => dialog.accept());
  await integration.getByRole('button', { name: 'Reload connection', exact: true }).click();
  await expect(integration.getByLabel('Database port', { exact: true })).toHaveValue('3307');
  await integration.getByLabel('Database host', { exact: true }).fill('unreachable.test');
  await integration.getByRole('button', { name: 'Test connection', exact: true }).click();
  await expect(integration.getByRole('alert')).toContainText('Could not read');
  await disclosure.click();
  await expect(disclosure).toContainText('Needs attention');
  await disclosure.click();
  expect((await (await page.request.get('/api/admin/integrations/chevereto')).json()).host).toBe(
    'db.test',
  );
  page.once('dialog', (dialog) => dialog.accept());
  await integration.getByRole('button', { name: 'Reload connection', exact: true }).click();
  await expect(integration.getByLabel('Database host', { exact: true })).toHaveValue('db.test');
  await integration.screenshot({ path: test.info().outputPath('connection-desktop.png') });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await integration.screenshot({ path: test.info().outputPath('connection-mobile.png') });
  await disclosure.click();
  await expect(integration.getByLabel('Database host', { exact: true })).toBeHidden();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await integration.screenshot({ path: test.info().outputPath('connection-collapsed-mobile.png') });
});

test('configure and test a Leafshutter connection without showing its token', async ({ page }) => {
  await page.goto('/');
  await page.getByLabel('Username', { exact: true }).fill('photographer');
  await page.getByLabel('Password', { exact: true }).fill('browser-test-only');
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await page.getByRole('button', { name: 'Administration', exact: true }).click();
  const integration = page
    .getByRole('region', { name: 'Configured integrations', exact: true })
    .locator('details', { has: page.locator('.integration-name', { hasText: 'Leafshutter' }) });
  const disclosure = integration.locator('summary');
  await expect(disclosure).toContainText('Not configured · Managed in Administration');
  await disclosure.click();
  await integration.getByLabel('Gallery URL', { exact: true }).fill('https://photos.example.test');
  await integration.getByLabel('API token', { exact: true }).fill('lsh_synthetic-token');
  await integration.getByRole('button', { name: 'Test connection', exact: true }).click();
  await expect(integration.getByRole('status')).toContainText('No descriptions were written');
  await integration.getByRole('button', { name: 'Save connection', exact: true }).click();
  await expect(integration.getByRole('status')).toContainText('Connection saved');
  await expect(disclosure).toContainText('Configured · Managed in Administration');
  await expect(integration.getByLabel('API token', { exact: true })).toHaveValue('');
  await expect(integration.getByLabel('API token', { exact: true })).toHaveAttribute(
    'placeholder',
    'Leave blank to keep the saved token',
  );
  const status = await page.request.get('/api/admin/integrations/leafshutter');
  expect(await status.text()).not.toContain('lsh_synthetic-token');
  const session = await (await page.request.get('/api/session')).json();
  expect(session.galleries).toContainEqual({
    kind: 'leafshutter',
    url: 'https://photos.example.test',
    creates: true,
  });
});

// A plain 32×24 JPEG; uploads are checked as images.
const photo = Buffer.from(
  '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAAYACADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwCnRRRXhnnhRRRQAUUUUAFFFFAH/9k=',
  'base64',
);

test('publish uploaded photos by creating them in a new Leafshutter album', async ({ page }) => {
  await page.goto('/');
  await page.getByLabel('Username', { exact: true }).fill('photographer');
  await page.getByLabel('Password', { exact: true }).fill('browser-test-only');
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await page.getByRole('button', { name: 'Administration', exact: true }).click();
  const integration = page
    .getByRole('region', { name: 'Configured integrations', exact: true })
    .locator('details', { has: page.locator('.integration-name', { hasText: 'Leafshutter' }) });
  await integration.locator('summary').click();
  await integration.getByLabel('Gallery URL', { exact: true }).fill('https://photos.example.test');
  await integration.getByLabel('API token', { exact: true }).fill('lsh_synthetic-token');
  await integration.getByRole('button', { name: 'Save connection', exact: true }).click();
  await expect(integration.getByRole('status')).toContainText('Connection saved');

  await page
    .getByRole('navigation', { name: 'Workspace', exact: true })
    .getByRole('button', { name: /^New batch/ })
    .click();
  await page.getByLabel('Upload images', { exact: true }).check();
  await page.getByLabel('Image files').setInputFiles([
    { name: 'first.jpg', mimeType: 'image/jpeg', buffer: photo },
    { name: 'second.jpg', mimeType: 'image/jpeg', buffer: photo },
  ]);
  await page.getByLabel('No roster', { exact: true }).check();
  await page.getByLabel('Album name', { exact: true }).fill('Club night');
  await page.getByRole('button', { name: 'Import and preview' }).click();
  await expect(page.getByRole('heading', { name: 'Ready to analyze' })).toBeVisible();

  // Nothing is approved, but Leafshutter can still receive the photos.
  await page.getByRole('button', { name: 'Preview Apply', exact: true }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByRole('group', { name: 'Publish to' })).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Apply to gallery' })).toBeDisabled();
  await dialog.getByLabel('Leafshutter').check();
  await expect(dialog.getByRole('textbox', { name: /^Album title/ })).toHaveValue('Club night');
  await dialog.screenshot({ path: test.info().outputPath('apply-target-picker.png') });
  await dialog.getByRole('button', { name: 'Use this gallery', exact: true }).click();
  await expect(dialog).toContainText('Leafshutter · album “Club night”, created on Apply');
  await expect(dialog).toContainText('0 description changes · 2 new photos');
  await expect(dialog.getByText('Not in Leafshutter yet')).toHaveCount(2);
  await dialog.screenshot({ path: test.info().outputPath('apply-new-photos.png') });
  await dialog.getByRole('button', { name: 'Apply to Leafshutter', exact: true }).click();
  await expect(
    page.getByText('2 photos applied or unchanged; 0 conflicts or failures.'),
  ).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.getByText('Current description in Leafshutter')).toBeVisible();
  await page
    .locator('.caption-compare')
    .screenshot({ path: test.info().outputPath('photo-places.png') });
  await expect(page.getByRole('link', { name: 'Leafshutter', exact: true })).toHaveAttribute(
    'href',
    /^https:\/\/photos\.example\.test\/a\/stadtlauf-2026\/New\d{7}$/,
  );

  // Choosing the same gallery again keeps the album the photos went to.
  await page.getByRole('button', { name: 'Preview Apply', exact: true }).click();
  await dialog.getByRole('button', { name: 'Change gallery', exact: true }).click();
  await expect(dialog.getByLabel('Keep “Club night”')).toBeChecked();
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(dialog).toContainText(
    'Every photo is in Leafshutter. Approve captions to update their descriptions.',
  );
});

test('add a Chevereto API key without showing it again', async ({ page }) => {
  const key = `chv_synthetic_${'r'.repeat(64)}_${'a'.repeat(64)}`;
  await page.goto('/');
  await page.getByLabel('Username', { exact: true }).fill('photographer');
  await page.getByLabel('Password', { exact: true }).fill('browser-test-only');
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await page.getByRole('button', { name: 'Administration', exact: true }).click();
  const integration = page
    .getByRole('region', { name: 'Configured integrations', exact: true })
    .locator('details', { has: page.locator('.integration-name', { hasText: 'Chevereto' }) });
  await integration.locator('summary').click();
  const field = integration.getByLabel(/^API key/);
  await expect(field).toHaveAttribute('placeholder', 'chv_…');
  await field.fill(key);
  await integration.getByRole('button', { name: 'Test connection', exact: true }).click();
  await expect(integration.getByRole('status')).toContainText('API key verified');
  await integration.getByRole('button', { name: 'Save connection', exact: true }).click();
  await expect(field).toHaveAttribute('placeholder', 'Leave blank to keep the saved key');
  await expect(field).toHaveValue('');
  const status = await page.request.get('/api/admin/integrations/chevereto');
  expect(await status.text()).not.toContain(key);
  expect((await status.json()).api_key_set).toBe(true);
  const session = await (await page.request.get('/api/session')).json();
  expect(session.galleries).toContainEqual({
    kind: 'chevereto',
    url: 'http://gallery.test',
    creates: true,
  });
});
