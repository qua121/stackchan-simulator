// What the server says about itself: from the file that tests/test_browser.py wrote, or asked now.
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const file = process.env.STACKCHAN_FACTS;
export const facts = JSON.parse(file ? readFileSync(file, 'utf8')
  : execFileSync('uv', ['run', 'python', fileURLToPath(new URL('facts.py', import.meta.url))], { encoding: 'utf8', maxBuffer: 1e8 }));
