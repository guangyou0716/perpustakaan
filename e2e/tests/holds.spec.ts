import { test, expect, signIn, checkPage } from './fixtures';

test('FIFO holds queue: place, promote on return, block other borrower, fulfill and cancel', async ({ page, server }) => {
  await signIn(page, server.url);

  // Lend the single copy of A Map of Quiet Islands (C004-1) to M0002 so none remain on the shelf.
  await page.fill('#member_no', 'M0002');
  await page.fill('#barcode', 'C004-1');
  await page.click('form[action="/desk/lend"] button[type="submit"]');
  await expect(page.locator('p.success')).toContainText('C004-1');

  // Place a waiting hold for M0004 on A Map of Quiet Islands.
  await page.goto(server.url + '/holds');
  await checkPage(page, 'en');

  await page.fill('#hold_member_no', 'M0004');
  const optionVal = await page
    .locator('#hold_title_id option', { hasText: 'A Map of Quiet Islands' })
    .getAttribute('value');
  expect(optionVal).toBeTruthy();
  await page.selectOption('#hold_title_id', optionVal!);
  await page.click('form[action="/holds/place"] button[type="submit"]');
  await expect(page.locator('p.success')).toBeVisible();
  await expect(page.locator('body')).toContainText('M0004');

  // Return C004-1 at the desk -> promotes M0004's hold to ready.
  await page.goto(server.url + '/desk');
  await page.fill('#return_barcode', 'C004-1');
  await page.click('form[action="/desk/return"] button[type="submit"]');
  await expect(page.locator('p.success')).toContainText('M0004');

  // Another member (M0001) cannot borrow C004-1 while it is on the hold shelf for M0004.
  await page.fill('#member_no', 'M0001');
  await page.fill('#barcode', 'C004-1');
  await page.click('form[action="/desk/lend"] button[type="submit"]');
  await expect(page.locator('#lend-error')).toBeVisible();

  // Check /holds in BM and EN, then fulfill the ready hold by lending to M0004.
  await page.goto(server.url + '/holds?lang=ms');
  await checkPage(page, 'ms');

  await page.goto(server.url + '/holds');
  await checkPage(page, 'en');
  await page.click('form[action="/desk/lend"] button[type="submit"]');
  await expect(page.locator('p.success')).toContainText('C004-1');

  // Place a waiting hold for M0001 on the same title (now lent to M0004), then cancel it.
  await page.fill('#hold_member_no', 'M0001');
  await page.selectOption('#hold_title_id', optionVal!);
  await page.click('form[action="/holds/place"] button[type="submit"]');
  await expect(page.locator('p.success')).toBeVisible();

  await page.click('form[action^="/holds/"][action$="/cancel"] button[type="submit"]');
  await expect(page.locator('p.success')).toBeVisible();
});
