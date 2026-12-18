import { test, expect, signIn, checkPage } from './fixtures';

test('staff sign-in rejects wrong password, lends, renews, returns and signs out', async ({ page, server }) => {
  // Wrong password renders an error alert and stays on sign-in.
  await page.goto(server.url + '/staff/login');
  await page.fill('#password', 'wrong-password-123');
  await page.click('button[type="submit"]');
  await expect(page.locator('#login-error')).toBeVisible();
  await checkPage(page, 'en');

  // Valid sign-in lands on /desk.
  await signIn(page, server.url);
  await expect(page.locator('h1')).toBeVisible();
  await checkPage(page, 'en');

  // Lend an available copy (C001-2) to M0004 (no overdue loans, 0 open loans).
  await page.fill('#member_no', 'M0004');
  await page.fill('#barcode', 'C001-2');
  await page.click('form[action="/desk/lend"] button[type="submit"]');
  await expect(page.locator('p.success')).toContainText('C001-2');
  await expect(page.locator('table')).toContainText('C001-2');

  // Lending the same copy again is refused with an alert.
  await page.fill('#member_no', 'M0001');
  await page.fill('#barcode', 'C001-2');
  await page.click('form[action="/desk/lend"] button[type="submit"]');
  await expect(page.locator('#lend-error')).toBeVisible();

  // Member with an overdue loan (M0003) is blocked from borrowing.
  await page.fill('#member_no', 'M0003');
  await page.fill('#barcode', 'C001-3');
  await page.click('form[action="/desk/lend"] button[type="submit"]');
  await expect(page.locator('#lend-error')).toContainText(/overdue/i);

  // Renew M0004's loan on C001-2 from the member detail page.
  await page.goto(server.url + '/members/M0004');
  await checkPage(page, 'en');
  await page.click('form[action="/desk/renew"] button[type="submit"]');
  await expect(page.locator('p.success')).toContainText('C001-2');
  await expect(page.locator('form[action="/desk/renew"]')).toHaveCount(0);

  // Return C001-2 from the desk.
  await page.goto(server.url + '/desk');
  await page.fill('#return_barcode', 'C001-2');
  await page.click('form[action="/desk/return"] button[type="submit"]');
  await expect(page.locator('p.success')).toContainText('C001-2');

  // Members list & Overdue list pass axe and show M0003's overdue loan.
  await page.goto(server.url + '/members');
  await expect(page.locator('tbody')).toContainText('M0003');
  await checkPage(page, 'en');

  await page.goto(server.url + '/overdue');
  await expect(page.locator('tbody')).toContainText('M0003');
  await checkPage(page, 'en');

  // Sign out locks /desk again.
  await page.click('form[action="/staff/logout"] button[type="submit"]');
  await page.goto(server.url + '/desk');
  await expect(page).toHaveURL(/\/staff\/login/);
});
