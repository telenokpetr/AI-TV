const base = document.querySelector('meta[name="app-base"]').content;
const page = document.querySelector('[data-page]').dataset.page;
const status = document.querySelector('#page-status');
let toastTimer;

function notify(message, error = false) {
  const toast = document.querySelector('#toast');
  toast.textContent = message;
  toast.classList.toggle('error', error);
  toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), 5000);
}

async function request(path, method = 'GET', body) {
  const response = await fetch(base + path, {
    method, cache: 'no-store',
    headers: { Accept: 'application/json', ...(body ? { 'Content-Type': 'application/json' } : {}) },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Проверьте заполненные поля');
  return data;
}

function node(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}

function button(text, action, className = '') {
  const el = node('button', className, text);
  el.type = 'button';
  el.addEventListener('click', async () => {
    el.disabled = true;
    try { await action(); } catch (error) { notify(error.message, true); }
    finally { el.disabled = false; }
  });
  return el;
}

function field(label, value, className = '') {
  const wrapper = node('label', className, label);
  const input = node('input');
  input.value = value;
  input.readOnly = true;
  input.autocomplete = 'off';
  input.spellcheck = false;
  wrapper.append(input);
  return { wrapper, input };
}

async function loadClients() {
  const clients = await request('/api/clients');
  const list = document.querySelector('#clients-list');
  list.replaceChildren();
  document.querySelector('#client-count').textContent = String(clients.length);
  status.textContent = clients.length ? '' : 'Клиентов пока нет. Нажмите «+ Новый клиент».';
  for (const client of clients) {
    const card = node('section', 'client-card');
    card.dataset.client = client.id;
    const heading = node('div', 'section-heading');
    const title = node('div');
    title.append(node('h2', '', client.name), node('p', 'row-meta', client.enabled ? 'Доступ включён' : 'Доступ отключён'));
    heading.append(title, button(client.enabled ? 'Отключить' : 'Включить', async () => {
      await request(`/api/clients/${client.id}`, 'PATCH', { enabled: !client.enabled });
      await loadClients();
    }));
    card.append(heading);
    const credentials = node('div', 'client-credentials access-form');
    credentials.append(field('Логин', client.username).wrapper, field('Пароль', client.password).wrapper);
    card.append(credentials);
    const channels = node('fieldset', 'client-channels');
    channels.append(node('legend', '', 'Каналы'));
    for (const [key, name] of [['my', 'My'], ['kids', 'Kids'], ['relax', 'Relax']]) {
      const label = node('label');
      const check = node('input');
      check.type = 'checkbox';
      check.value = key;
      check.checked = client.channels.includes(key);
      check.addEventListener('change', async () => {
        const selected = [...channels.querySelectorAll('input:checked')].map(el => el.value);
        if (!selected.length) { check.checked = true; notify('Оставьте хотя бы один канал', true); return; }
        const inputs = [...channels.querySelectorAll('input')];
        inputs.forEach(el => { el.disabled = true; });
        try { await request(`/api/clients/${client.id}`, 'PATCH', { channels: selected }); }
        catch (error) { check.checked = !check.checked; notify(error.message, true); }
        finally { inputs.forEach(el => { el.disabled = false; }); }
      });
      label.append(check, document.createTextNode(name));
      channels.append(label);
    }
    card.append(channels);
    const link = field('Ссылка на плейлист с логином и паролем', client.playlist_url, 'access-form');
    card.append(link.wrapper);
    const actions = node('div', 'access-actions');
    actions.append(button('Скопировать ссылку', async () => {
      await window.copyIptvLink(client.playlist_url, link.input); notify('Ссылка с логином и паролем скопирована');
    }, 'primary'));
    const open = node('a', 'playlist-link', 'Открыть M3U ↗');
    open.href = client.playlist_url;
    actions.append(open);
    card.append(actions);
    const advanced = node('details', 'client-advanced');
    advanced.append(node('summary', '', 'Управление доступом'));
    const advancedActions = node('div', 'access-actions');
    advancedActions.append(button('Новый пароль', async () => {
      await request(`/api/clients/${client.id}/password`, 'POST');
      await loadClients(); notify('Пароль обновлён. Скопируйте новую ссылку.');
    }), button('Удалить клиента', async () => {
      await request(`/api/clients/${client.id}`, 'DELETE');
      await loadClients(); notify('Клиент удалён');
    }, 'danger'));
    advanced.append(advancedActions);
    card.append(advanced);
    list.append(card);
  }
}

if (page === 'clients') {
  const add = document.querySelector('#add-client');
  add.addEventListener('click', async () => {
    add.disabled = true;
    try {
      const client = await request('/api/clients', 'POST');
      await loadClients(); notify(`${client.username} создан. Ссылка готова к копированию.`);
    } catch (error) { notify(error.message, true); }
    finally { add.disabled = false; }
  });
  loadClients().catch(error => { status.textContent = error.message; });
} else {
  const form = document.querySelector('#account-form');
  const copy = document.querySelector('#copy-my-playlist');
  function showAccount(account) {
    form.elements.username.value = account.username;
    document.querySelector('#my-playlist').value = account.playlist_url;
    const open = document.querySelector('#open-my-playlist');
    open.href = account.playlist_url;
    open.hidden = false;
    copy.disabled = false;
  }
  document.querySelector('#rotate-my-playlist').addEventListener('click', async () => {
    try {
      showAccount(await request('/api/account/playlist', 'POST'));
      notify('Прежняя ссылка отключена');
    } catch (error) { notify(error.message, true); }
  });
  request('/api/account').then(showAccount).catch(error => { status.textContent = error.message; });
  copy.addEventListener('click', async () => {
    const input = document.querySelector('#my-playlist');
    try { await window.copyIptvLink(input.value, input); notify('Ссылка для просмотра скопирована'); }
    catch (error) { notify(error.message, true); }
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(form));
    if (data.password !== data.confirmation) { status.textContent = 'Новые пароли не совпадают'; return; }
    const submit = form.querySelector('button[type="submit"]');
    submit.disabled = true;
    delete data.confirmation;
    try {
      const account = await request('/api/account', 'POST', data);
      showAccount(account);
      form.reset();
      form.hidden = true;
      status.textContent = 'Данные сохранены. Скопируйте обновлённую ссылку и войдите в панель с новым логином и паролем.';
      document.querySelector('#sign-in-again').hidden = false;
    } catch (error) { status.textContent = error.message; submit.disabled = false; }
  });
}
