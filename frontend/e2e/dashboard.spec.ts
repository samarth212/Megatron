import { test, expect } from '@playwright/test';
test.beforeEach(async ({ page }) => {
  await page.route('**/*', (route) =>
    new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort(),
  );
  await page.goto('/?token=offline-browser-fixture');
});
test('start, reconnect, follow stages, review, and reload the saved decision', async ({ page }) => {
  await expect(page.getByRole('heading', { name: 'New investigation' })).toBeVisible();
  await page.screenshot({ path: 'test-results/dashboard-start.png', fullPage: true });
  await page.getByRole('checkbox').check();
  await page.getByRole('button', { name: 'Start investigation' }).click();
  await expect(page.getByRole('heading', { name: 'Work is underway.' })).toBeVisible();
  const job = new URL(page.url()).searchParams.get('job');
  expect(job).toBeTruthy();
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Work is underway.' })).toBeVisible();
  for (const expected of [
    'Independently checking the evidence',
    'Writing the assessment',
    'Ready for your review',
  ]) {
    await page.request.post('/test/advance', { data: { job_id: job } });
    await expect(page.getByRole('heading', { name: expected })).toBeVisible({ timeout: 15000 });
  }
  await expect(page.getByRole('heading', { name: 'Your call.' })).toBeVisible();
  await page.getByRole('button', { name: 'Evidence & finding details' }).click();
  await page.getByRole('button', { name: 'controls.txt' }).click();
  await expect(
    page.getByText(
      'POS: 200 synthetic fixture. NEG: 401 synthetic fixture. No network requests performed.',
    ),
  ).toBeVisible();
  await page.getByRole('radio', { name: /Request changes/ }).check();
  await page.getByLabel(/Review notes/).fill('Need another look at the negative control.');
  await page.getByRole('button', { name: 'Save review decision' }).click();
  await expect(page.getByText('Changes requested', { exact: true }).first()).toBeVisible();
  await page.reload();
  await expect(
    page.getByText('Need another look at the negative control.', { exact: true }),
  ).toBeVisible();
  await page.screenshot({ path: 'test-results/dashboard-review.png', fullPage: true });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
test('mobile layout keeps controls usable and stops only the selected run', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('checkbox').check();
  await page.getByRole('button', { name: 'Start investigation' }).click();
  await expect(page.getByRole('button', { name: 'Stop investigation' })).toBeVisible();
  const first = new URL(page.url()).searchParams.get('job');
  await page.getByRole('button', { name: 'New investigation', exact: true }).click();
  await page.getByRole('checkbox').check();
  await page.getByRole('button', { name: 'Start investigation' }).click();
  await expect(page.getByRole('button', { name: 'Stop investigation' })).toBeVisible();
  const second = new URL(page.url()).searchParams.get('job');
  expect(second).not.toBe(first);
  await page.getByRole('button', { name: 'Stop investigation' }).click();
  await page.getByRole('button', { name: 'Confirm stop' }).click();
  await expect(page.getByText('Stopped', { exact: true }).first()).toBeVisible();
  const response = await page.request.get(`/api/dashboard/jobs/${first}`);
  expect((await response.json()).phase).toBe('waiting');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: 'test-results/dashboard-mobile.png', fullPage: true });
});

test('connection loss preserves the selected job and reconnects without relaunching', async ({
  page,
  context,
}) => {
  await page.getByRole('checkbox').check();
  await page.getByRole('button', { name: 'Start investigation' }).click();
  await expect(page.getByRole('heading', { name: 'Work is underway.' })).toBeVisible();
  const job = new URL(page.url()).searchParams.get('job');
  const before = await page.request.get('/api/dashboard/jobs');
  const count = (await before.json()).jobs.length;
  await context.setOffline(true);
  await expect(page.getByRole('alert')).toBeVisible({ timeout: 15000 });
  await expect(page.getByRole('heading', { name: 'Work is underway.' })).toBeVisible();
  await context.setOffline(false);
  await page.getByRole('button', { name: 'Reconnect' }).click();
  await expect(page.getByRole('alert')).not.toBeVisible();
  expect(new URL(page.url()).searchParams.get('job')).toBe(job);
  const after = await page.request.get('/api/dashboard/jobs');
  expect((await after.json()).jobs.length).toBe(count);
});

test('opening a never-started run is read-only and never offers stop', async ({ page }) => {
  const writes: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().includes('/api/dashboard/'))
      writes.push(request.url());
  });
  await page.getByRole('button', { name: 'View run job-never-started', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'This job has not run.' })).toBeVisible();
  await expect(page.locator('.run-panel .pill')).toHaveText('Not started');
  await expect(page.getByRole('button', { name: 'Stop investigation' })).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole('heading', { name: 'This job has not run.' })).toBeVisible();
  const result = await page.request.get('/api/dashboard/jobs/job-never-started');
  expect((await result.json()).phase).toBe('not_started');
  expect(writes).toEqual([]);
});

test('a delayed stop reply cannot change another selected run', async ({ page }) => {
  await page.getByRole('checkbox').check();
  await page.getByRole('button', { name: 'Start investigation' }).click();
  await expect(page.getByRole('button', { name: 'Stop investigation' })).toBeVisible();
  const active = new URL(page.url()).searchParams.get('job')!;
  let release!: () => void;
  const gate = new Promise<void>((done) => {
    release = done;
  });
  await page.route(`**/api/dashboard/jobs/${active}/stop`, async (route) => {
    const payload = route.request().postDataJSON();
    expect(payload.job_id).toBe(active);
    const result = await route.fetch();
    await gate;
    await route.fulfill({ response: result });
  });
  await page.getByRole('button', { name: 'Stop investigation' }).click();
  await page.getByRole('button', { name: 'Confirm stop' }).click();
  await page.getByRole('button', { name: 'View run job-never-started', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'This job has not run.' })).toBeVisible();
  const reply = page.waitForResponse((response) => response.url().endsWith(`/jobs/${active}/stop`));
  release();
  await reply;
  await expect(page.locator('.run-panel .pill')).toHaveText('Not started');
  await expect(page.getByRole('button', { name: 'Confirm stop' })).toHaveCount(0);
  const untouched = await page.request.get('/api/dashboard/jobs/job-never-started');
  expect((await untouched.json()).phase).toBe('not_started');
});

test('changing the selected run dismisses a stop confirmation without sending it', async ({
  page,
}) => {
  await page.getByRole('checkbox').check();
  await page.getByRole('button', { name: 'Start investigation' }).click();
  await expect(page.getByRole('button', { name: 'Stop investigation' })).toBeVisible();
  const active = new URL(page.url()).searchParams.get('job')!;
  const stops: string[] = [];
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().endsWith('/stop')) stops.push(request.url());
  });
  await page.getByRole('button', { name: 'Stop investigation' }).click();
  await page.getByRole('button', { name: 'View run job-never-started', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'This job has not run.' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Confirm stop' })).toHaveCount(0);
  expect(stops).toEqual([]);
  const unchanged = await page.request.get(`/api/dashboard/jobs/${active}`);
  expect((await unchanged.json()).phase).toBe('waiting');
});
