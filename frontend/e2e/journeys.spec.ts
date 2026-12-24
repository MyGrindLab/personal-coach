import { createHmac } from 'node:crypto';
import { expect, test, type Page } from '@playwright/test';

// Fixtures of the E2E stack (Makefile: E2E_BOT_TOKEN / E2E_TELEGRAM_ID). Not secrets.
const BOT_TOKEN = process.env.E2E_BOT_TOKEN ?? '1000000001:E2E-fake-token-not-a-real-bot';
const TELEGRAM_ID = Number(process.env.E2E_TELEGRAM_ID ?? '100000001');

/** Telegram-spec initData: HMAC_SHA256(key=HMAC_SHA256("WebAppData", bot_token), data_check_string). */
function signInitData(user: Record<string, unknown>, authDate = Math.floor(Date.now() / 1000)) {
  const fields: Record<string, string> = {
    auth_date: String(authDate),
    query_id: 'AAE-e2e',
    user: JSON.stringify(user),
  };
  const dcs = Object.keys(fields)
    .sort()
    .map((k) => `${k}=${fields[k]}`)
    .join('\n');
  const secret = createHmac('sha256', 'WebAppData').update(BOT_TOKEN).digest();
  const hash = createHmac('sha256', secret).update(dcs).digest('hex');
  return new URLSearchParams({ ...fields, hash }).toString();
}

/** Opens the app as the Telegram user: stubbed window.Telegram.WebApp, real signed initData. */
async function openApp(page: Page, hash = '/') {
  const initData = signInitData({ id: TELEGRAM_ID, first_name: 'E2E', language_code: 'en' });
  // Without this the real telegram-web-app.js would replace our stub.
  await page.route('**/telegram-web-app.js', (route) =>
    route.fulfill({ contentType: 'application/javascript', body: '' }),
  );
  await page.addInitScript((data) => {
    const noop = () => undefined;
    const button = {
      setText: noop,
      show: noop,
      hide: noop,
      enable: noop,
      disable: noop,
      showProgress: noop,
      hideProgress: noop,
      onClick: noop,
      offClick: noop,
    };
    (window as unknown as { Telegram: unknown }).Telegram = {
      WebApp: {
        initData: data,
        initDataUnsafe: { user: { id: 1, first_name: 'E2E', language_code: 'en' } },
        colorScheme: 'light',
        themeParams: {},
        MainButton: button,
        BackButton: button,
        ready: noop,
        expand: noop,
        openLink: noop,
      },
    };
  }, initData);
  await page.goto(`/#${hash}`);
}

const GPX = `<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="e2e" xmlns="http://www.topografix.com/GPX/1/1" xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">
  <trk><name>E2E run</name><trkseg>
${Array.from({ length: 12 }, (_, i) => {
  const t = new Date(Date.UTC(2026, 10, 28, 7, i, 0)).toISOString();
  return `    <trkpt lat="${(51.5 + i * 0.001).toFixed(4)}" lon="-0.12"><ele>10</ele><time>${t}</time><extensions><gpxtpx:TrackPointExtension><gpxtpx:hr>${140 + i}</gpxtpx:hr></gpxtpx:TrackPointExtension></extensions></trkpt>`;
}).join('\n')}
  </trkseg></trk>
</gpx>`;

test.describe.configure({ mode: 'serial' });

// The E2E database keeps state between runs, and the server-saved language wins over Telegram's.
// The journeys assert English text, so start from English whatever a past (failed) run left.
test.beforeAll(async ({ request }) => {
  const initData = signInitData({ id: TELEGRAM_ID, first_name: 'E2E', language_code: 'en' });
  const res = await request.patch('/api/v1/me/settings', {
    headers: { Authorization: `tma ${initData}` },
    data: { language: 'en' },
  });
  expect(res.ok(), `reset language: ${res.status()} ${await res.text()}`).toBe(true);
});

test('outside Telegram the app asks to open it from the bot', async ({ page }) => {
  await page.route('**/telegram-web-app.js', (route) =>
    route.fulfill({ contentType: 'application/javascript', body: '' }),
  );
  await page.goto('/');
  await expect(page.getByText(/open .* (from|in) .*bot/i)).toBeVisible();
});

test('a tampered initData is refused by the API', async ({ request }) => {
  const good = signInitData({ id: TELEGRAM_ID, first_name: 'E2E' });
  const bad = good.replace(/hash=[0-9a-f]{4}/, 'hash=0000');
  const ok = await request.get('/api/v1/me', { headers: { Authorization: `tma ${good}` } });
  expect(ok.status()).toBe(200);
  const rejected = await request.get('/api/v1/me', { headers: { Authorization: `tma ${bad}` } });
  expect(rejected.status()).toBe(401);
});

test('connect OpenAI: an invalid key is rejected, a valid key is saved and only last4 shows', async ({
  page,
}) => {
  await openApp(page, '/connect');
  const input = page.getByLabel('OpenAI API key');
  await expect(input).toHaveAttribute('type', 'password');

  await input.fill('sk-proj-this-is-an-invalid-key-0000');
  await page.getByRole('button', { name: 'Save key' }).first().click();
  await expect(page.getByText(/OpenAI did not accept this key/)).toBeVisible();

  await input.fill('sk-proj-e2e-valid-key-ABCD');
  await page.getByRole('button', { name: 'Save key' }).first().click();
  await expect(page.getByText('OpenAI key saved and checked.')).toBeVisible();
  await expect(page.getByText('Key …ABCD')).toBeVisible();
  await expect(page.locator('body')).not.toContainText('e2e-valid-key');
});

test('connect Garmin, then Sync now finishes', async ({ page }) => {
  await openApp(page, '/connect');
  const garmin = page.getByLabel('Garmin Personal API key');
  await garmin.fill('garmin-e2e-key-down-0000');
  await page.getByRole('button', { name: 'Save key' }).last().click();
  await expect(page.getByText(/Garmin|unavailable|try again/i).first()).toBeVisible();

  await garmin.fill('garmin-e2e-key-WXYZ');
  await page.getByRole('button', { name: 'Save key' }).last().click();
  await expect(page.getByText(/Garmin key saved/)).toBeVisible();
  await expect(page.getByText('Key …WXYZ')).toBeVisible();

  await page.getByRole('button', { name: 'Sync now' }).click();
  await expect(page.getByText('Sync finished.')).toBeVisible({ timeout: 40_000 });
});

test('upload a .gpx, the job completes and the workout shows on the dashboard', async ({
  page,
}) => {
  await openApp(page, '/upload');
  await page.getByLabel('File').setInputFiles({
    name: 'e2e-run.gpx',
    mimeType: 'application/gpx+xml',
    buffer: Buffer.from(GPX),
  });
  await page.getByRole('button', { name: 'Upload' }).click();
  await expect(page.getByText('Done. Workouts are imported.')).toBeVisible({ timeout: 40_000 });

  await page.getByRole('link', { name: 'Home' }).click();
  await expect(page.getByRole('heading', { name: 'Readiness' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Recent workouts' })).toBeVisible();
  await expect(page.getByText('No workouts yet')).toHaveCount(0);
});

test('a document with a red-flag symptom becomes a training limit that can be toggled', async ({
  page,
}) => {
  await openApp(page, '/upload');
  await page.getByLabel('File').setInputFiles({
    name: 'cardio-note.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from('Patient reports chest pain on exertion. Further tests needed.'),
  });
  await page.getByRole('button', { name: 'Upload' }).click();
  await expect(page.getByText('Done. The coach has read the document.')).toBeVisible({
    timeout: 40_000,
  });

  await page.goto('/#/profile');
  const toggle = page.getByRole('switch', { name: /Active:.*/ }).first();
  await expect(toggle).toBeVisible();
  await expect(toggle).toBeChecked();
  await toggle.click();
  await expect(toggle).not.toBeChecked();
  await toggle.click(); // leave the limit active
  await expect(toggle).toBeChecked();
});

test('profile edit is saved and survives a reload', async ({ page }) => {
  await openApp(page, '/profile');
  const age = page.getByLabel('Age');
  await age.fill('37');
  await page.getByLabel('Injuries').fill('Old left ankle sprain');
  await page.getByRole('button', { name: /Save/ }).first().click();
  await expect(page.getByText('Profile saved.')).toBeVisible();
  await page.reload();
  await expect(page.getByLabel('Age')).toHaveValue('37');
  await expect(page.getByLabel('Injuries')).toHaveValue('Old left ankle sprain');
});

test('switch language to Russian and back', async ({ page }) => {
  await openApp(page, '/settings');
  await page.getByLabel('Language').selectOption('ru');
  await page.getByRole('button', { name: 'Save' }).click();
  await expect(page.getByText('Настройки сохранены.')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Главная' })).toBeVisible();

  await page.reload();
  await expect(page.getByRole('link', { name: 'Главная' })).toBeVisible(); // persisted on the server

  await page.getByLabel('Язык').selectOption('en');
  await page.getByRole('button', { name: 'Сохранить' }).click();
  await expect(page.getByText('Settings saved.')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Home' })).toBeVisible();
});

test('plan page renders (empty state without a plan)', async ({ page }) => {
  await openApp(page, '/plan');
  await expect(page.getByRole('heading', { name: 'Plan' })).toBeVisible();
  await expect(page.getByText(/No plan yet|Nothing planned/)).toBeVisible();
});

test('charts page renders', async ({ page }) => {
  await openApp(page, '/charts');
  await expect(page.getByRole('heading', { name: /Charts|Load|Sleep|HRV/ }).first()).toBeVisible();
});

// Last on purpose: it clears profile, goal, plan, health notes and documents (keys stay).
test('start over from Settings: confirm step, then a fresh dashboard and an empty profile', async ({
  page,
}) => {
  await openApp(page, '/settings');
  await page.getByRole('button', { name: 'Start over' }).click();
  await expect(
    page.getByText("Clear all of this and start over? This can't be undone."),
  ).toBeVisible();
  await page.getByRole('button', { name: 'Cancel' }).click();
  await expect(page.getByText(/start over\? This can't be undone/)).toHaveCount(0);

  await page.getByRole('button', { name: 'Start over' }).click();
  await page.getByRole('button', { name: 'Yes, start over' }).click();

  await expect(page.getByRole('heading', { name: /^Hi, / })).toBeVisible();
  // The OpenAI key from the connect journey survives, so onboarding goes back to chatting.
  await expect(page.getByText('Ask the coach for a plan in the chat.')).toBeVisible();

  await page.goto('/#/profile');
  await expect(page.getByLabel('Age')).toHaveValue('');
  await expect(page.getByLabel('Injuries')).toHaveValue('');
});
