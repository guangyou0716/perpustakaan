import { test, expect, checkPage } from './fixtures';

test('public catalogue search, empty state and EN/BM language switcher', async ({ page, server }) => {
  await page.goto(server.url + '/');
  await expect(page.locator('h1')).toHaveText('Catalogue');
  await expect(page.locator('body')).toContainText('10 titles');
  await expect(page.locator('tbody tr')).toHaveCount(10);
  await checkPage(page, 'en');

  // Search by Malay title keyword.
  await page.fill('#q', 'kancil');
  await page.click('form.search button[type="submit"]');
  await expect(page).toHaveURL(/\?q=kancil/);
  await expect(page.locator('tbody tr')).toHaveCount(1);
  await expect(page.locator('tbody')).toContainText('Kisah Sang Kancil');
  await checkPage(page, 'en');

  // Clear restores full list.
  await page.click('a.clear');
  await expect(page.locator('tbody tr')).toHaveCount(10);

  // No-match search shows empty state.
  await page.fill('#q', 'zzzz-no-such-book');
  await page.click('form.search button[type="submit"]');
  await expect(page.locator('p.empty')).toContainText('No titles match');

  // Switch to Bahasa Melayu via header switcher and verify cookie persists on reload.
  await page.goto(server.url + '/');
  await page.click('a[href^="/lang/ms"]');
  await expect(page.locator('h1')).toHaveText('Katalog');
  await expect(page.locator('body')).toContainText('10 tajuk');
  await checkPage(page, 'ms');

  await page.reload();
  await expect(page.locator('h1')).toHaveText('Katalog');

  // Per-request ?lang=en override works without losing BM cookie.
  await page.goto(server.url + '/?lang=en');
  await expect(page.locator('h1')).toHaveText('Catalogue');
  await checkPage(page, 'en');

  await page.goto(server.url + '/');
  await expect(page.locator('h1')).toHaveText('Katalog');

  // Switch back to EN via header switcher.
  await page.click('a[href^="/lang/en"]');
  await expect(page.locator('h1')).toHaveText('Catalogue');
});

test('staff pages redirect to sign-in when unauthenticated', async ({ page, server }) => {
  for (const route of ['/desk', '/members', '/holds', '/overdue', '/data']) {
    await page.goto(server.url + route);
    const expected = '/staff/login?next=' + encodeURIComponent(route);
    expect(page.url().endsWith(expected), page.url()).toBe(true);
  }
  await checkPage(page, 'en');
});
