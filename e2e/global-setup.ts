import { execFileSync } from 'node:child_process';
import path from 'node:path';

const REPO_ROOT = path.resolve(__dirname, '..');

// Test-only password, not a secret: CI sets its own made-up value in the env.
export const PASSWORD = process.env.PERPUSTAKAAN_E2E_PASSWORD || 'local-e2e-made-up-password';

export default async function globalSetup() {
  if (process.env.PERPUSTAKAAN_E2E_HASH) return;
  const hash = execFileSync('uv', ['run', '--no-sync', 'python', '-m', 'perpustakaan', 'hash-password'], {
    cwd: REPO_ROOT,
    input: PASSWORD + '\n',
    encoding: 'utf8',
    stdio: ['pipe', 'pipe', 'inherit'],
  }).trim();
  if (!hash.startsWith('scrypt$')) {
    throw new Error('Unexpected hash-password output: ' + hash.slice(0, 20));
  }
  process.env.PERPUSTAKAAN_E2E_HASH = hash;
}
