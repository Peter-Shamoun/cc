import { test, expect, type Page } from '@playwright/test';

const customers = ['labcorp', 'brli', 'soniccpl', 'mock'];
const apiRequests = (url: URL) => url.pathname.startsWith('/api/');

async function signIn(page: Page, customer: string) {
  await page.goto('/sign-in');
  await page.getByRole('button', { name: 'Sign in with Microsoft' }).click();
  await page.getByRole('link').filter({ hasText: `analyst@${customer}.example` }).click();
  await expect(page.getByRole('textbox', { name: 'Message', exact: true })).toBeVisible();
  await expect(page.getByTestId('account-button')).toBeVisible();
  const me = await page.request.get('/api/me');
  expect(me.status()).toBe(200);
  expect((await me.json()).customer.id).toBe(customer);
}

async function signOut(page: Page) {
  await page.getByTestId('account-button').click();
  await page.getByRole('menuitem', { name: 'Sign out', exact: true }).click();
  await expect(page.getByTestId('sign-in')).toBeVisible();
}

for (const previous of customers) {
  for (const following of customers) {
    test(`${previous} → sign-out → ${following} and direct account switch`, async ({ page }) => {
      const errors: string[] = [];
      page.on('pageerror', (error) => errors.push(error.message));
      await signIn(page, previous);
      await page.getByRole('textbox', { name: 'Message', exact: true }).fill('Synthetic private draft');
      await signOut(page);
      expect((await page.request.get('/api/me')).status()).toBe(401);
      await signIn(page, following);
      await expect(page.getByRole('textbox', { name: 'Message', exact: true })).toHaveValue('');
      const list = await page.request.get('/api/conversations');
      expect((await list.json()).items.map((item: { id: string }) => item.id)).toEqual([`c_${following}`]);
      await signIn(page, previous);
      expect((await page.request.get('/api/health')).status()).toBe(200);
      expect(errors).toEqual([]);
    });
  }
}

test('server unavailable → signed-in; sign-in remains local during an outage', async ({ page }) => {
  await page.route(apiRequests, (route) => route.fulfill({ status: 502, body: 'Bad Gateway' }));
  await page.goto('/');
  await expect(page.getByTestId('server-unavailable')).toBeVisible();
  await page.goto('/sign-in');
  await page.getByRole('button', { name: 'Sign in with Microsoft' }).click();
  await expect(page.getByRole('alert')).toHaveText(/Can’t reach the server/);
  expect(new URL(page.url()).pathname).toBe('/sign-in');
  await page.unroute(apiRequests);
  await signIn(page, 'mock');
});

test('failed sign-out → retry → signed-out', async ({ page }) => {
  await signIn(page, 'mock');
  await page.route('**/api/auth/sign-out', (route) => route.fulfill({ status: 502 }));
  await page.getByTestId('account-button').click();
  await page.getByRole('menuitem', { name: 'Sign out', exact: true }).click();
  await expect(page.getByTestId('sign-out-failed')).toBeVisible();
  expect((await page.request.get('/api/me')).status()).toBe(200); // the failed POST did not revoke the cookie
  await page.unroute('**/api/auth/sign-out');
  await page.getByRole('button', { name: 'Try sign-out again' }).click();
  await expect(page.getByTestId('sign-in')).toBeVisible();
  expect((await page.request.get('/api/me')).status()).toBe(401);
});

test('sign-out clears another tab and Back revalidates the session', async ({ page, context }) => {
  await signIn(page, 'labcorp');
  const other = await context.newPage();
  await other.goto('/');
  await expect(other.getByRole('textbox', { name: 'Message', exact: true })).toBeVisible();
  await page.bringToFront();
  await signOut(page);
  await expect(other.getByTestId('sign-in')).toBeVisible();
  await page.goBack();
  await expect(page.getByTestId('sign-in')).toBeVisible();
  await expect(page.getByRole('textbox', { name: 'Message', exact: true })).toHaveCount(0);
});

test('another tab switches accounts → focus replaces the old account and draft', async ({ page, context }) => {
  await signIn(page, 'labcorp');
  await page.getByRole('textbox', { name: 'Message', exact: true }).fill('Synthetic labcorp draft');
  const other = await context.newPage();
  await signIn(other, 'brli');
  await page.bringToFront();
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect(page.getByRole('textbox', { name: 'Message', exact: true })).toHaveValue('');
  await expect(page.getByText('analyst@brli.example', { exact: true }).first()).toBeVisible();
});
