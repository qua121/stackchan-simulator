const byId = (id) => document.getElementById(id);

async function ask(path, options) {
  const answer = await fetch(path, { cache: 'no-store', ...options });
  const text = await answer.text();
  if (!answer.ok) throw new Error(text);
  return text;
}

async function run(action, done) {
  try {
    await action();
    byId('status').textContent = done;
  } catch (error) {
    byId('status').textContent = `失敗しました: ${error.message}`;
  }
}

async function load() {
  byId('roleText').value = await ask('/role_get');
  byId('memoryText').value = await ask('/memory_get');
}

byId('role').addEventListener('submit', (event) => {
  event.preventDefault();
  run(async () => {
    // The device takes an empty body for that of the last request, unless this was a GET.
    await ask('/role_get');
    await ask('/role_set', {
      method: 'POST',
      headers: { 'Content-Type': 'text/plain;charset=UTF-8' },
      body: byId('roleText').value,
    });
    await load();
  }, '役割を保存しました。');
});

byId('clear').addEventListener('click', () => {
  if (!window.confirm('記憶を消しますか。元に戻せません。')) return;
  run(async () => {
    await ask('/memory_clear');
    await load();
  }, '記憶を消しました。');
});

run(load, '');
