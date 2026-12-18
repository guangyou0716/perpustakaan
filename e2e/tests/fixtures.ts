import { test as base, expect, type Page } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { spawn, type ChildProcess } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';

const REPO_ROOT = path.resolve(__dirname, '..', '..');

// Test-only password, not a secret: CI sets its own made-up value in the env.
export const PASSWORD = process.env.PERPUSTAKAAN_E2E_PASSWORD || 'local-e2e-made-up-password';

// Some tests intentionally trigger 422 validation errors; Chromium logs those
// as console errors. Everything else fails the test.
const statusLog = (codes: number[]) =>
  new RegExp(`Failed to load resource: the server responded with a status of (${codes.join('|')})`);

export type Server = {
  url: string;
};

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.once('error', reject);
    s.listen(0, '127.0.0.1', () => {
      const port = (s.address() as net.AddressInfo).port;
      s.close(() => resolve(port));
    });
  });
}

async function waitHealthy(url: string, proc: ChildProcess, log: () => string) {
  for (let i = 0; i < 120; i++) {
    if (proc.exitCode !== null) throw new Error('perpustakaan exited early:\n' + log());
    try {
      const r = await fetch(url + '/healthz');
      if (r.ok) return;
    } catch {
      // not listening yet
    }
    await new Promise((r) => setTimeout(r, 100));
  }
  throw new Error('perpustakaan did not become healthy:\n' + log());
}

export const test = base.extend<{
  server: Server;
  consoleErrors: string[];
  allowedStatuses: number[];
}>({
  allowedStatuses: [[400], { option: true }],
  server: async ({}, use) => {
    const staffHash = process.env.PERPUSTAKAAN_E2E_HASH;
    if (!staffHash) {
      throw new Error('PERPUSTAKAAN_E2E_HASH was not set by global-setup.ts');
    }
    const dir = mkdtempSync(path.join(os.tmpdir(), 'perpustakaan-e2e-'));
    const db = path.join(dir, 'perpustakaan.db');
    const port = await freePort();
    const url = `http://127.0.0.1:${port}`;
    let output = '';
    const proc = spawn(
      'uv',
      ['run', '--no-sync', 'python', '-m', 'perpustakaan', '--db', db, '--seed', '--host', '127.0.0.1', '--port', String(port)],
      {
        cwd: REPO_ROOT,
        env: { ...process.env, PERPUSTAKAAN_STAFF_PASSWORD_HASH: staffHash },
        stdio: ['ignore', 'pipe', 'pipe'],
      },
    );
    proc.stdout.on('data', (d) => { output += d.toString(); });
    proc.stderr.on('data', (d) => { output += d.toString(); });
    try {
      await waitHealthy(url, proc, () => output);
      await use({ url });
    } finally {
      if (proc.exitCode === null) {
        proc.kill('SIGTERM');
        await new Promise((resolve) => {
          proc.once('exit', resolve);
          setTimeout(() => {
            if (proc.exitCode === null) proc.kill('SIGKILL');
            resolve(undefined);
          }, 3000);
        });
      }
      rmSync(dir, { recursive: true, force: true });
    }
  },

  consoleErrors: [
    async ({ page, allowedStatuses }, use) => {
      const errors: string[] = [];
      const allowed = allowedStatuses.length ? statusLog(allowedStatuses) : null;
      page.on('console', (m) => {
        if (m.type() !== 'error') return;
        const text = m.text();
        if (allowed && allowed.test(text)) return;
        errors.push(text);
      });
      page.on('pageerror', (e) => errors.push(String(e)));
      await use(errors);
      expect(errors, 'unexpected browser console or page errors').toEqual([]);
    },
    { auto: true },
  ],
});

export { expect };

export async function signIn(page: Page, baseUrl: string) {
  await page.goto(`${baseUrl}/staff/login`);
  await page.fill('#password', PASSWORD);
  await Promise.all([
    page.waitForURL(`${baseUrl}/desk`),
    page.click('button[type="submit"]'),
  ]);
}

export async function checkPage(page: Page, expectedLang: 'en' | 'ms' = 'en') {
  const htmlLang = await page.evaluate(() => document.documentElement.lang);
  expect(htmlLang, 'html[lang]').toBe(expectedLang);

  const axe = await new AxeBuilder({ page }).analyze();
  const summary = axe.violations.map((v) => `${v.id} (${v.impact}): ${v.nodes.length} node(s)`);
  expect(summary, 'axe accessibility violations').toEqual([]);

  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth,
  );
  expect(overflow, 'no horizontal overflow').toBe(false);

  const smallTargets = await page.evaluate(() =>
    [...document.querySelectorAll('a,button,input,select')]
      .filter((el) => {
        const r = el.getBoundingClientRect();
        return (
          r.width > 0 &&
          r.height < 44 &&
          !el.classList.contains('skip') &&
          !el.classList.contains('brand')
        );
      })
      .map((el) => el.outerHTML.slice(0, 90)),
  );
  expect(smallTargets, 'interactive controls >= 44px tall').toEqual([]);
}
