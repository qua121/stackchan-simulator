// The settings pages of AI_StackChan_Ex.
import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { load, read, setGlobal } from './browser.mjs';
import { Document } from './dom.mjs';
import { facts } from './facts.mjs';

const PAGES = 'ai_stackchan_ex/pages/';
let page, asked, answers, agrees, question;

beforeEach(() => {
  asked = [];
  answers = {};
  agrees = true;
  question = null;
  setGlobal('window', { confirm: (text) => { question = text; return agrees; } });
  setGlobal('fetch', async (path, { method = 'GET', body, headers } = {}) => {
    asked.push([method, path, ...(body === undefined ? [] : [body])]);
    if (body !== undefined) assert.match(headers['Content-Type'], /charset=UTF-8$/);
    const answer = answers[`${method} ${path}`] ?? '';
    if (answer instanceof Error) throw answer;
    const { ok = true, text = answer } = answer;
    return { ok, text: async () => text, json: async () => JSON.parse(text) };
  });
});

const settle = async () => { for (let i = 0; i < 3; i++) await new Promise(setImmediate); };
const $ = (id) => page.getElementById(id);
const status = () => $('status').textContent;

async function open(name) {
  page = new Document(read(`${PAGES}${name}.html`));
  setGlobal('document', page);
  await load(`../../${PAGES}${name}.js`);
  await settle();
}

// --- config.html ------------------------------------------------------------ //

const CONFIG = facts.ex_config;
const field = (name) => $('config').elements.find((input) => input.name === name);

async function openConfig(change = () => {}) {
  const config = structuredClone(CONFIG);
  change(config);
  answers['GET /config'] = JSON.stringify(config);
  await open('config');
}

async function save() {
  asked = [];
  const event = $('config').fire('submit');
  await settle();
  assert.equal(event.prevented, true);
  const [[method, path, body]] = asked;
  assert.deepEqual([method, path], ['POST', '/config']);
  return JSON.parse(body);
}

test('shows the settings', async () => {
  await openConfig();
  const shown = (name) => { const it = field(name); return it.type === 'checkbox' ? it.checked : it.value; };
  assert.equal(shown('sec.wifi.ssid'), 's');
  assert.equal(shown('ex.llm.type'), '3');
  assert.equal(shown('ex.llm.enableMemory'), true);
  assert.equal(shown('basic.servo_type'), 'M5_SCS');
  assert.equal(shown('basic.takao_base'), true);
  assert.equal(shown('basic.servo.upper_limit.y'), '24');
  assert.deepEqual(['name', 'url', 'port', 'disabled'].map((key) => shown(`server.4.${key}`)), ['n4', 'h4', '104', true]);
  assert.equal(field('sec.apikey.aiservice').type, 'password');
  assert.equal(status(), '');
});

test('saved without a change, the settings stay the same', async () => {
  await openConfig();
  const { sec, basic, ex } = await save();
  assert.deepEqual({ basic, ex }, { basic: CONFIG.basic, ex: CONFIG.ex });
  // The page has no fields for these two, and empties them
  assert.deepEqual(sec, { ...CONFIG.sec, apikey: { ...CONFIG.sec.apikey, tts: '', stt: '' } });
  assert.equal(status(), '保存しました。');
});

test('a choice that the page does not offer is kept', async () => {
  await openConfig((config) => { config.ex.llm.type = 4; config.basic.servo_type = 'OTHER'; });
  const { basic, ex } = await save();
  assert.deepEqual([ex.llm.type, basic.servo_type], [4, 'OTHER']);
});

test('the service has the name that the device gives it', async () => {
  await openConfig((config) => { config.ui.openaiServiceLabel = 'OpenAI Realtime'; });
  assert.equal(field('ex.llm.type').querySelectorAll('option')[0].textContent, 'OpenAI Realtime');
});

test('empty rows of the servers are left out', async () => {
  await openConfig((config) => { config.ex.llm.mcpServers.splice(1); });
  assert.equal(field('server.1.port').value, '');
  field('server.3.name').value = 'x'; // half filled: for the device to refuse
  const { ex } = await save();
  assert.deepEqual(ex.llm.mcpServers, [CONFIG.ex.llm.mcpServers[0], { name: 'x', url: '', port: 0, disabled: false }]);
});

for (const [key, value] of [['url', 'host'], ['port', 80]]) {
  test(`a row with only its ${key} is not left out`, async () => {
    await openConfig((config) => { config.ex.llm.mcpServers = []; });
    field(`server.0.${key}`).value = value;
    assert.equal((await save()).ex.llm.mcpServers[0][key], value);
  });
}

test('a change is sent as its own kind', async () => {
  await openConfig();
  field('basic.servo.offset.x').value = '-7';
  field('ex.llm.enableMemory').checked = false;
  field('ex.llm.type').value = '0';
  const { basic, ex } = await save();
  assert.deepEqual([basic.servo.offset.x, ex.llm.enableMemory, ex.llm.type], [-7, false, 0]);
});

test('says why the device refused', async () => {
  await openConfig();
  answers['POST /config'] = { ok: false, text: 'port must be an integer' };
  await save();
  assert.equal(status(), '失敗しました: port must be an integer');
});

test('says when the device does not answer', async () => {
  answers['GET /config'] = new Error('no network');
  await open('config');
  assert.equal(status(), '失敗しました: no network');
});

test('restarts only after a yes', async () => {
  await openConfig();
  asked = [];
  agrees = false;
  $('restart').click();
  await settle();
  assert.deepEqual([asked, status()], [[], '']);
  assert.match(question, /再起動/);
  agrees = true;
  $('restart').click();
  await settle();
  assert.deepEqual([asked, status()], [[['POST', '/config/restart']], '再起動します。']);
});

// --- personalize.html ------------------------------------------------------- //

async function openRole() {
  Object.assign(answers, { 'GET /role_get': '猫', 'GET /memory_get': '雨' });
  await open('personalize');
}

test('shows the role and the memory', async () => {
  await openRole();
  assert.deepEqual([$('roleText').value, $('memoryText').value, status()], ['猫', '雨', '']);
});

for (const role of ['犬', '']) {
  test(`saves the role ${JSON.stringify(role)}, and shows what the device made of it`, async () => {
    await openRole();
    $('roleText').value = role;
    asked = [];
    answers['GET /role_get'] = '既定';
    assert.equal($('role').fire('submit').prevented, true);
    await settle();
    // The device takes an empty body for that of the last request, unless this was a GET
    assert.deepEqual(asked, [['GET', '/role_get'], ['POST', '/role_set', role], ['GET', '/role_get'], ['GET', '/memory_get']]);
    assert.deepEqual([$('roleText').value, status()], ['既定', '役割を保存しました。']);
  });
}

test('forgets only after a yes', async () => {
  await openRole();
  asked = [];
  agrees = false;
  $('clear').click();
  await settle();
  assert.deepEqual(asked, []);
  assert.match(question, /元に戻せません/);
  agrees = true;
  answers['GET /memory_get'] = '';
  $('clear').click();
  await settle();
  assert.equal(asked[0][1], '/memory_clear');
  assert.deepEqual([$('memoryText').value, status()], ['', '記憶を消しました。']);
});

test('says when the role could not be saved, and keeps the text', async () => {
  await openRole();
  $('roleText').value = '犬';
  answers['POST /role_set'] = { ok: false, text: 'busy' };
  $('role').fire('submit');
  await settle();
  assert.deepEqual([$('roleText').value, status()], ['犬', '失敗しました: busy']);
});
