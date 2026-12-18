import { test, expect, signIn, checkPage } from './fixtures';
import { readFileSync } from 'node:fs';

test('CSV export downloads and atomic idempotent CSV import on /data', async ({ page, server }) => {
  await signIn(page, server.url);
  await page.goto(server.url + '/data');
  await checkPage(page, 'en');

  // Verify CSV exports download with expected headers and content.
  for (const [href, header, needle] of [
    ['/data/export/catalogue.csv', 'title,author,isbn,language,barcode,status', 'Kisah Sang Kancil'],
    ['/data/export/members.csv', 'member_no,name,loan_limit,on_loan,overdue', 'M0001'],
    ['/data/export/overdue.csv', 'member_no,member_name,barcode,title,lent_on,due_on,days_overdue', 'M0003'],
  ] as const) {
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.click('a[href="' + href + '"]'),
    ]);
    const filePath = await download.path();
    expect(filePath).toBeTruthy();
    const content = readFileSync(filePath!, 'utf8');
    expect(content.split(/\r?\n/)[0]).toBe(header);
    expect(content).toContain(needle);
  }

  // Import a new catalogue title + copy via paste.
  const catCsv = [
    'title,author,isbn,language,barcode',
    'Cerita E2E Pagi,Penulis Ujian,9780000000996,ms,C901-1',
  ].join('\n');
  await page.fill('#cat-text', catCsv);
  await page.click('form[action="/data/import/catalogue"] button[type="submit"]');
  await expect(page.locator('p.success')).toBeVisible();

  // Re-importing the exact same CSV is idempotent.
  await page.fill('#cat-text', catCsv);
  await page.click('form[action="/data/import/catalogue"] button[type="submit"]');
  await expect(page.locator('p.success')).toContainText(/0/);

  // Import another title + copy via multipart file upload.
  await page.setInputFiles('#cat-file', {
    name: 'upload.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from(
      'title,author,isbn,language,barcode\nKisah Muat Naik,Penulis Fail,9780000000989,ms,C902-1\n',
      'utf8',
    ),
  });
  await page.click('form[action="/data/import/catalogue"] button[type="submit"]');
  await expect(page.locator('p.success')).toBeVisible();

  // New titles appear in the public catalogue.
  await page.goto(server.url + '/?q=Cerita+E2E');
  await expect(page.locator('tbody')).toContainText('Cerita E2E Pagi');
  await page.goto(server.url + '/?q=Muat+Naik');
  await expect(page.locator('tbody')).toContainText('Kisah Muat Naik');

  // Import a new member via paste.
  await page.goto(server.url + '/data');
  const memCsv = [
    'member_no,name,loan_limit',
    'M9001,Ahli Ujian E2E,4',
  ].join('\n');
  await page.fill('#mem-text', memCsv);
  await page.click('form[action="/data/import/members"] button[type="submit"]');
  await expect(page.locator('p.success')).toBeVisible();

  // Bad member CSV fails with 400 and rolls back atomically (M9002 must not be inserted).
  const badMemCsv = [
    'member_no,name,loan_limit',
    'M9002,Ahli Tidak Disimpan,3',
    'M9003,Ahli Had Salah,99',
  ].join('\n');
  await page.fill('#mem-text', badMemCsv);
  const [badResp] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/data/import/members') && r.request().method() === 'POST'),
    page.click('form[action="/data/import/members"] button[type="submit"]'),
  ]);
  expect(badResp.status()).toBe(400);
  await expect(page.locator('[role="alert"]')).toBeVisible();

  await page.goto(server.url + '/members');
  await expect(page.locator('tbody')).toContainText('M9001');
  await expect(page.locator('tbody')).not.toContainText('M9002');

  // Verify /data in BM passes axe + overflow + touch-target checks.
  await page.goto(server.url + '/data?lang=ms');
  await checkPage(page, 'ms');
});
