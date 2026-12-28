const form = document.getElementById('config');
const status = document.getElementById('status');
const SERVERS = 5;
const AXES = {
  pin: 'ピン', offset: 'ずれ', center: '中央', lower_limit: '下限', upper_limit: '上限',
};

function addField(parent, name, text, type) {
  const label = document.createElement('label');
  const input = document.createElement('input');
  input.name = name;
  input.type = type;
  if (type === 'number') input.step = 1;
  label.append(`${text} `, input);
  parent.append(label);
}

for (let i = 0; i < SERVERS; i += 1) {
  const parent = document.getElementById('servers');
  addField(parent, `server.${i}.name`, `${i + 1}. 名前`, 'text');
  addField(parent, `server.${i}.url`, 'ホスト名', 'text');
  addField(parent, `server.${i}.port`, 'ポート', 'number');
  addField(parent, `server.${i}.disabled`, '使わない', 'checkbox');
}
for (const [key, text] of Object.entries(AXES)) {
  for (const axis of ['x', 'y']) {
    addField(document.getElementById('servo'), `basic.servo.${key}.${axis}`, `${text} ${axis}`, 'number');
  }
}

function read(input) {
  if (input.type === 'checkbox') return input.checked;
  if (input.type === 'number' || input.name === 'ex.llm.type') return Number(input.value);
  return input.value;
}

function write(input, value) {
  if (input.type === 'checkbox') input.checked = !!value;
  else input.value = value ?? '';
  // 選べない値も、そのまま保存できるように残す
  if (input.tagName === 'SELECT' && value !== undefined && input.value !== String(value)) {
    const option = document.createElement('option');
    option.value = option.textContent = value;
    input.append(option);
    input.value = value;
  }
}

const fields = () => [...form.elements].filter((input) => input.name);

async function load() {
  const config = await (await fetch('/config', { cache: 'no-store' })).json();
  config.server = config.ex.llm.mcpServers;
  form.querySelector('option[value="0"]').textContent = config.ui.openaiServiceLabel;
  for (const input of fields()) {
    write(input, input.name.split('.').reduce((value, key) => value?.[key], config));
  }
}

function collect() {
  const config = {};
  for (const input of fields()) {
    const keys = input.name.split('.');
    const last = keys.pop();
    let target = config;
    for (const key of keys) target = target[key] ??= {};
    target[last] = read(input);
  }
  config.ex.llm.mcpServers = Object.values(config.server).filter((s) => s.name || s.url || s.port);
  delete config.server;
  config.sec.apikey.tts = '';
  config.sec.apikey.stt = '';
  return config;
}

async function run(action, done) {
  try {
    const answer = await action();
    if (answer && !answer.ok) throw new Error(await answer.text());
    status.textContent = done;
  } catch (error) {
    status.textContent = `失敗しました: ${error.message}`;
  }
}

form.addEventListener('submit', (event) => {
  event.preventDefault();
  run(() => fetch('/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json;charset=UTF-8' },
    body: JSON.stringify(collect()),
  }), '保存しました。');
});

document.getElementById('restart').addEventListener('click', () => {
  if (window.confirm('再起動しますか。会話の履歴は消えます。')) {
    run(() => fetch('/config/restart', { method: 'POST' }), '再起動します。');
  }
});

run(load, '');
