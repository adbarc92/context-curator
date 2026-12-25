#!/usr/bin/env node
// Cross-platform Atlas gate runner for pytest checks (Windows sandbox + Linux CI).
// Prepends <cwd>/src to PYTHONPATH so sabotage temp copies always import the copy's src/.
import { existsSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import path from 'node:path';

const root = process.cwd();
const candidates = [
  process.env.ATLAS_PYTHON,
  path.join(root, '.venv', 'Scripts', 'python.exe'),
  path.join(root, '.venv', 'bin', 'python'),
].filter(Boolean);

const py = candidates.find((p) => existsSync(p)) || (process.platform === 'win32' ? 'python' : 'python3');
const srcDir = path.join(root, 'src');
const env = { ...process.env };
env.PYTHONPATH = env.PYTHONPATH ? `${srcDir}${path.delimiter}${env.PYTHONPATH}` : srcDir;

const args = ['-m', 'pytest', '-p', 'no:cacheprovider', '-q', ...process.argv.slice(2)];
const r = spawnSync(py, args, { cwd: root, env, stdio: 'inherit', windowsHide: true });
if (r.error) {
  console.error(r.error.message);
  process.exit(127);
}
process.exit(r.status ?? 1);
