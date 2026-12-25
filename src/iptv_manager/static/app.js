const appBase = document.querySelector('meta[name="app-base"]')?.content || "";
let channel = "my";
let generation = 0;
let loading = false;
let toastTimer;
const channelNames = { my: "My", kids: "Kids", relax: "Relax" };
const sourceNames = {
  youtube_video: "YouTube · ролик",
  youtube_playlist: "YouTube · плейлист",
  youtube_recommendations: "YouTube · рекомендации",
  youtube_channel: "YouTube · канал",
  vk_community: "VK · видео паблика",
  vk_video: "VK Video · ролик",
  local: "Локальная папка",
  local_series: "Сериал · серии по порядку",
};

function toast(message, isError = false) {
  const element = document.querySelector("#toast");
  clearTimeout(toastTimer);
  element.textContent = message;
  element.classList.toggle("error", isError);
  element.classList.add("show");
  toastTimer = setTimeout(() => element.classList.remove("show"), 4000);
}

async function api(path, options = {}) {
  const headers = { Accept: "application/json", ...(options.headers || {}) };
  if (options.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
  const response = await fetch(appBase + path, { ...options, headers });
  const text = await response.text();
  let data = null;
  if (text) {
    try { data = JSON.parse(text); } catch { data = text; }
  }
  if (!response.ok) {
    const detail = data && typeof data === "object" ? data.detail : data;
    throw new Error(detail || `Ошибка HTTP ${response.status}`);
  }
  return data;
}

function formatBytes(value) {
  if (value < 1024) return `${Math.round(value)} Б`;
  if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} КБ`;
  if (value >= 1024 ** 3) return `${(value / 1024 ** 3).toFixed(1)} ГБ`;
  return `${(value / 1024 ** 2).toFixed(1)} МБ`;
}

function formatDuration(value) {
  const seconds = Math.round(value);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return hours > 0
    ? `${hours}:${String(minutes).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`
    : `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
}

function actionButton(label, action, kind = "") {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  if (kind) button.classList.add(kind);
  button.addEventListener("click", () => perform(action));
  return button;
}

async function perform(action) {
  try {
    await action();
    await refresh();
  } catch (error) {
    toast(error.message, true);
  }
}

function renderStream(status) {
  const state = document.querySelector("#stream-state");
  const dot = document.createElement("span");
  dot.className = "status-dot";
  const label = document.createElement("span");
  label.textContent = status.streaming ? "В эфире · поток активен" : status.stopped ? "Канал остановлен" : "Поток отсутствует или завис";
  state.classList.toggle("offline", !status.streaming);
  state.replaceChildren(dot, label);
  document.querySelector('[data-control="start"]').disabled = status.running && !status.stopped;
  document.querySelector('[data-control="stop"]').disabled = status.stopped;
  const stats = document.querySelector("#status");
  stats.replaceChildren();
  const details = [["PID", status.running ? status.pid : "—"], ["Передано", formatBytes(status.bytes_sent)]];
  if (status.last_error) details.push(["Ошибка", status.last_error]);
  for (const [name, value] of details) {
    const term = document.createElement("dt");
    term.textContent = name;
    const description = document.createElement("dd");
    description.textContent = value;
    stats.append(term, description);
  }
}

function renderSources(sources) {
  const root = document.querySelector("#sources");
  document.querySelector("#source-count").textContent = String(sources.length);
  root.replaceChildren();
  if (!sources.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "Источников пока нет. Добавьте первый выше.";
    root.append(empty);
    return;
  }
  sources.forEach((source) => {
    const row = document.createElement("div");
    row.className = "row";
    const content = document.createElement("div");
    const title = document.createElement("p");
    title.className = "row-title";
    title.textContent = sourceNames[source.kind] || source.kind;
    const url = document.createElement("p");
    url.className = "row-meta";
    url.textContent = source.url;
    content.append(title, url);
    const actions = document.createElement("div");
    actions.className = "row-actions";
    actions.append(
      actionButton(source.enabled ? "Отключить" : "Включить", async () => {
        await api(`/api/sources/${source.id}/enabled`, { method: "POST", body: JSON.stringify({ enabled: !source.enabled }) });
        toast(source.enabled ? "Источник отключён" : "Источник включён");
      }),
      actionButton("Удалить", async () => {
        if (!window.confirm(`Удалить источник ${source.url}?`)) return;
        await api(`/api/sources/${source.id}`, { method: "DELETE" });
        toast("Источник удалён");
      }, "danger"),
    );
    row.append(content, actions);
    root.append(row);
  });
}

async function changeMediaStatus(item, status) {
  return api(`/api/channels/${item.channel}/media/${item.id}/status`, {
    method: "POST", body: JSON.stringify({ status }),
  });
}

function renderMedia(items) {
  const media = items.filter(item => item.status === "ready");
  const excluded = items.filter(item => item.status === "excluded");
  const details = document.querySelector("#excluded");
  details.hidden = excluded.length === 0;
  details.querySelector("summary").textContent = `Исключённые ролики (${excluded.length})`;
  const excludedList = details.querySelector(".rows");
  excludedList.replaceChildren();
  for (const item of excluded) {
    const row = document.createElement("div");
    row.className = "row";
    const title = document.createElement("span");
    title.className = "row-title";
    title.textContent = item.title;
    row.append(title, actionButton("Вернуть в очередь", () => changeMediaStatus(item, "ready")));
    excludedList.append(row);
  }
  const root = document.querySelector("#media");
  document.querySelector("#media-count").textContent = String(media.length);
  root.replaceChildren();
  if (!media.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "Нет проверенных файлов. Нажмите «Подготовить программу» после добавления источника.";
    root.append(empty);
    return;
  }
  media.forEach((item, index) => {
    const row = document.createElement("div");
    row.className = "row";
    const content = document.createElement("div");
    const title = document.createElement("p");
    title.className = "row-title";
    title.textContent = `${index + 1}. ${item.title}`;
    const meta = document.createElement("p");
    meta.className = "row-meta";
    meta.textContent = `${formatDuration(item.duration)} · ${item.origin}`;
    content.append(title, meta);
    const actions = document.createElement("div");
    actions.className = "row-actions";
    const move = async (target) => {
      const ids = media.map((entry) => entry.id);
      [ids[index], ids[target]] = [ids[target], ids[index]];
      await api(`/api/channels/${channel}/queue`, { method: "POST", body: JSON.stringify({ item_ids: ids }) });
    };
    const up = actionButton("Выше", () => move(index - 1));
    up.disabled = index === 0;
    const down = actionButton("Ниже", () => move(index + 1));
    down.disabled = index === media.length - 1;
    const share = document.createElement("select");
    share.setAttribute("aria-label", `Добавить «${item.title}» в другой канал`);
    share.add(new Option("Добавить в канал…", ""));
    for (const [key, name] of Object.entries(channelNames)) {
      if (key !== item.channel) share.add(new Option(name, key));
    }
    share.addEventListener("change", () => {
      const target = share.value;
      if (!target) return;
      share.value = "";
      perform(async () => {
        const result = await api(`/api/channels/${target}/media/${item.id}`, { method: "POST" });
        toast(result.status === "excluded" ? `Ролик в исключениях канала ${channelNames[target]}` : `Ролик в очереди канала ${channelNames[target]}`);
      });
    });
    actions.append(up, down, share, actionButton("Исключить", async () => {
      if (!window.confirm(`Исключить «${item.title}» из следующей программы?`)) return;
      await changeMediaStatus(item, "excluded");
      toast("Ролик исключён из очереди");
    }, "danger"));
    row.append(content, actions);
    root.append(row);
  });
}

function renderSystem(system) {
  document.querySelector("#disk-free").textContent = formatBytes(system.disk.free);
  document.querySelector("#cache-size").textContent = formatBytes(system.cache_bytes);
  const root = document.querySelector("#events");
  root.replaceChildren();
  if (!system.events.length) {
    const empty = document.createElement("li");
    empty.className = "empty";
    empty.textContent = "Событий пока нет.";
    root.append(empty);
    return;
  }
  system.events.forEach((event) => {
    const item = document.createElement("li");
    item.dataset.kind = event.kind;
    const time = document.createElement("time");
    time.textContent = `${event.created_at.replace("T", " ").slice(0, 19)} · ${event.channel || "system"} · ${event.kind}`;
    const message = document.createElement("span");
    message.textContent = event.message;
    item.append(time, message);
    root.append(item);
  });
}

let downloadSnapshot = "";
let activeDownloads = false;
let lastDownloadPoll = 0;
const downloadStates = {starting:"Запуск",downloading:"Скачивание",processing:"Обработка",
  checking:"Проверка",copying:"Перенос в медиатеку",ready:"Готово",error:"Ошибка",
  paused:"Остановлено",waiting:"Ожидание",imported:"В медиатеке · раздача остановлена"};
async function loadDownloads() {
  const target = channel;
  try {
    const jobs = await api(`/api/channels/${target}/downloads`);
    if (target !== channel) return;
    lastDownloadPoll = Date.now();
    activeDownloads = jobs.some(job => ["starting", "downloading", "processing", "checking", "copying"].includes(job.state));
    const snapshot = JSON.stringify(jobs);
    if (snapshot === downloadSnapshot) return;
    downloadSnapshot = snapshot;
    const root = document.querySelector("#downloads");
    root.replaceChildren();
    for (const job of jobs) {
      const row = document.createElement("div");
      row.className = "download-row";
      const title = document.createElement("strong");
      title.textContent = job.title;
      const meta = document.createElement("p");
      meta.className = "row-meta";
      const total = job.total ? ` / ${formatBytes(job.total)}` : "";
      const speed = job.speed ? ` · ${formatBytes(job.speed)}/с` : "";
      const eta = job.eta != null && job.eta > 0 ? ` · осталось ${formatDuration(job.eta)}` : "";
      meta.textContent = `${job.provider} · ${downloadStates[job.state] || job.state} · ${formatBytes(job.downloaded)}${total}${speed}${eta}`;
      const bar = document.createElement("progress");
      bar.max = job.total || 1;
      if (job.total) bar.value = Math.min(job.downloaded,job.total);
      row.append(title, meta, bar);
      if (job.provider === "torrent" && job.state !== "imported") {
        const action = job.state === "paused" ? "start" : "stop";
        row.append(actionButton(action === "start" ? "Продолжить" : "Остановить", async () => {
          await api(`/api/torrents/${job.id.slice(8)}/control`, {method: "POST", body: JSON.stringify({action})});
          downloadSnapshot = "";
        }));
      }
      if (job.error) {
        const error = document.createElement("p");
        error.className = "download-error";
        error.textContent = job.error;
        row.append(error);
      }
      root.append(row);
    }
    if (!jobs.length) root.textContent = "Загрузок пока нет. Скачайте ролик по ссылке или добавьте торрент в категорию iptv-my-series.";
  } catch (error) { if (target === channel) toast(error.message,true); }
}
document.querySelector("#download-form").addEventListener("submit",event => {
  event.preventDefault();
  const target=channel;
  const form=event.currentTarget;
  const button=form.querySelector("button");
  const values=Object.fromEntries(new FormData(form));
  button.disabled=true;
  perform(async () => {
    const result = await api(`/api/channels/${target}/downloads`, {method:"POST",body:JSON.stringify(values)});
    form.reset();
    toast(`Ролик готов для ${channelNames[target]}`);
    if (!result.program_ready) throw new Error(result.program_error || "Программа ещё не подготовлена");
    await loadDownloads();
  }).finally(()=>{button.disabled=false;});
});
document.querySelector("#torrent-form").addEventListener("submit", event => {
  event.preventDefault();
  const form = event.currentTarget;
  const file = form.querySelector('input[type="file"]').files[0];
  const magnet = form.querySelector('input[name="magnet"]').value.trim();
  const button = form.querySelector("button");
  button.disabled = true;
  perform(async () => {
    if (!file && !magnet) throw new Error("Выберите .torrent или вставьте magnet-ссылку");
    await api("/api/torrents", file
      ? {method: "POST", headers: {"Content-Type": "application/x-bittorrent"}, body: file}
      : {method: "POST", body: JSON.stringify({magnet})});
    form.reset();
    toast("Раздача добавлена в сериалы My");
  }).finally(() => {button.disabled = false;});
});
setInterval(()=>{if (!document.hidden && (activeDownloads || Date.now() - lastDownloadPoll > 15000)) loadDownloads();},2000);
loadDownloads();

let releaseRequest = 0;
async function loadReleases() {
  const request = ++releaseRequest;
  const target = channel;
  const base = `/api/channels/${target}/releases`;
  try {
    const { topics, library, account } = await api(base);
    if (request !== releaseRequest || target !== channel) return;
    document.querySelector("#rutracker-account").textContent = account
      ? (account.authenticated ? "Аккаунт RuTracker подключён" : "Обновите cookies для входа в RuTracker")
      : "Публичные ленты RuTracker";
    const available = document.querySelector("#release-list");
    const shortlist = document.querySelector("#release-picks");
    available.replaceChildren();
    shortlist.replaceChildren();
    const update = async (path, method) => {
      await api(path, { method });
      if (target === channel) await loadReleases();
    };
    for (const topic of topics) {
      const row = document.createElement("div");
      row.className = "release-row";
      const link = document.createElement("a");
      link.textContent = topic.title;
      link.href = `https://rutracker.org/forum/viewtopic.php?t=${topic.id}`;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      const info = document.createElement("small");
      info.textContent = `${topic.kind} · ${new Date(topic.published).toLocaleDateString("ru-RU")}`;
      row.append(info, link);
      const path = `${base}/${topic.id}`;
      if (!topic.picked) {
        row.append(actionButton(`Отобрать для ${channelNames[target]}`, () => update(path, "POST")));
        available.append(row);
        continue;
      }
      if (!topic.media_id && library.length) {
        const select = document.createElement("select");
        select.setAttribute("aria-label", "Файл для эфира");
        select.add(new Option("Выберите файл медиатеки", ""));
        library.forEach(file => select.add(new Option(`${file.title} · ${file.path}`, file.id)));
        row.append(select, actionButton("Добавить в очередь", () => {
          if (!select.value) throw new Error("Выберите файл медиатеки");
          return update(`${path}?media_id=${encodeURIComponent(select.value)}`, "POST");
        }));
      } else {
        const note = document.createElement("span");
        note.textContent = topic.media_id ? "Файл добавлен в очередь" : "Для эфира добавьте файл в медиатеку и подготовьте программу.";
        row.append(note);
      }
      row.append(actionButton("Убрать из подборки", () => update(path, "DELETE")));
      shortlist.append(row);
    }
    if (!available.children.length) available.textContent = "Пока нет новых предложений.";
    if (!shortlist.children.length) shortlist.textContent = "Вы ещё не отобрали публикации.";
  } catch (error) { if (target === channel) toast(error.message, true); }
}
document.querySelectorAll("#release-discovery, #release-shortlist").forEach(details => {
  details.addEventListener("toggle", () => { if (details.open) loadReleases(); });
});
document.querySelector("#refresh-releases").addEventListener("click", async event => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const result = await api("/api/releases/refresh", { method: "POST" });
    document.querySelector("#release-discovery").open = true;
    await loadReleases();
    if (result.failed_feeds) toast(`Недоступно лент: ${result.failed_feeds} из ${result.feeds}`, true);
  } catch (error) { toast(error.message, true); }
  finally { button.disabled = false; }
});

async function refresh() {
  const request = ++generation;
  loading = true;
  try {
    const [now, statuses, sources, media, system] = await Promise.all([
      api(`/api/channels/${channel}/now`),
      api("/api/status"),
      api(`/api/channels/${channel}/sources`),
      api(`/api/channels/${channel}/media?include_excluded=true`),
      api("/api/system"),
    ]);
    if (request !== generation) return;
    document.querySelector("#now-title").textContent = now.current ? now.current.title : "Нет программы";
    document.querySelector("#next-title").textContent = now.next ? `Далее: ${now.next.title}` : "Добавьте источник и подготовьте суточную программу";
    renderStream(statuses[channel]);
    renderSources(sources);
    renderMedia(media);
    renderSystem(system);
    document.querySelector("#console").hidden = false;
    document.querySelector("#load-status").hidden = true;
  } catch (error) {
    if (request !== generation) return;
    if (document.querySelector("#console").hidden) {
      document.querySelector("#load-status").textContent = "Не удалось загрузить канал. Повтор через 10 секунд.";
    }
    toast(error.message, true);
  } finally {
    if (request === generation) loading = false;
  }
}

document.querySelectorAll("[data-channel]").forEach((button) => {
  button.addEventListener("click", () => {
    if (button.dataset.channel === channel) return;
    channel = button.dataset.channel;
    downloadSnapshot = "";
    document.querySelector("#downloads").replaceChildren();
    loadDownloads();
    document.querySelector("#release-discovery").open = false;
    document.querySelector("#release-shortlist").open = false;
    document.querySelector("#release-list").replaceChildren();
    document.querySelector("#release-picks").replaceChildren();
    document.querySelectorAll("[data-channel]").forEach((item) => {
      const active = item === button;
      item.classList.toggle("active", active);
      item.setAttribute("aria-pressed", String(active));
    });
    document.querySelector("#console").hidden = true;
    const message = document.querySelector("#load-status");
    message.textContent = `Загрузка канала ${channelNames[channel]}…`;
    message.hidden = false;
    updatePlaceholder();
    loadCuration();
    refresh();
  });
});

document.querySelector("#source-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const form = event.target;
  const targetChannel = channel;
  const submit = form.querySelector('button[type="submit"]');
  submit.disabled = true;
  perform(async () => {
    const data = Object.fromEntries(new FormData(form));
    await api(`/api/channels/${channel}/sources`, { method: "POST", body: JSON.stringify(data) });
    if (channel === targetChannel) {
      form.reset();
      updatePlaceholder();
    }
    toast(`Источник добавлен на канал ${channelNames[targetChannel]}`);
  }).finally(() => { submit.disabled = false; });
});

function updatePlaceholder() {
  const input = document.querySelector('#source-form input[name="url"]');
  const recommendations = document.querySelector('#source-form select[name="kind"]').value === "youtube_recommendations";
  if (recommendations) input.value = "https://www.youtube.com/feed/recommended";
  else if (input.readOnly) input.value = "";
  input.readOnly = recommendations;
  if (document.querySelector('#source-form select[name="kind"]').value === "local_series") {
    input.placeholder = "/media/Series";
    return;
  }
  input.placeholder = document.querySelector('#source-form select[name="kind"]').value === "local" ? `/media/${channelNames[channel]}` : "https://…";
}
document.querySelector('#source-form select[name="kind"]').addEventListener("change", updatePlaceholder);

document.querySelectorAll("[data-control]").forEach((button) => {
  button.addEventListener("click", () => perform(async () => {
    const targetChannel = channel;
    await api(`/api/channels/${targetChannel}/control`, { method: "POST", body: JSON.stringify({ action: button.dataset.control }) });
    toast(`Команда «${button.textContent}» выполнена для ${channelNames[targetChannel]}`);
  }));
});

document.querySelector('[data-action="prepare"]').addEventListener("click", (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  button.textContent = "Подготовка…";
  toast("Проверка готовых файлов и подготовка программы запущены");
  perform(async () => {
    const results = await api("/api/jobs/prepare-cached", { method: "POST" });
    const failed = Object.values(results).filter((result) => result.status === "error").length;
    toast(failed ? `Подготовка завершена с ошибками: ${failed} канал(а)` : "Новая суточная программа готова", failed > 0);
  }).finally(() => {
    button.disabled = false;
    button.textContent = "Подготовить программу";
  });
});

refresh();
setInterval(() => { if (!document.hidden && !loading) refresh(); }, 10000);

api('/api/account').then(account => {
  const link = document.querySelector('#admin-playlist');
  link.href = account.playlist_url;
  link.hidden = false;
  const copy = document.querySelector('#copy-admin-playlist');
  copy.disabled = false;
  copy.addEventListener('click', async () => {
    try { await window.copyIptvLink(account.playlist_url); toast('Ссылка для просмотра скопирована'); }
    catch (error) { toast(error.message, true); }
  });
}).catch(error => { document.querySelector('#playlist-copy-status').textContent = error.message; });


let curationRequest = 0;
let curationRefreshing = false;
const curationProfiles = {
  my: "Новые фильмы и сериалы по рейтингу TMDB.",
  relax: "Мелодрамы, романтические сериалы и шоу Ю и Домашнего.",
  kids: "Популярные семейные мультфильмы и мультсериалы с известным возрастным рейтингом. Игровые видео Minecraft, Roblox, Fortnite и других игр — по популярности. Название и метаданные не гарантируют пригодность ролика для детей, перед добавлением проверьте его содержание.",
};
const curationKinds = {movie: "Фильм", series: "Сериал", show: "Передача", gaming: "Игры"};
async function loadCuration() {
  const request = ++curationRequest;
  const target = channel;
  document.querySelector("#curation-profile").textContent = curationProfiles[target];
  document.querySelector("#curation-years").hidden = target !== "my";
  document.querySelector("#curation-age").hidden = target !== "kids";
  document.querySelector("#curation-items").replaceChildren();
  try {
    const data = await api(`/api/channels/${target}/curation`);
    if (request !== curationRequest || target !== channel) return;
    const form = document.querySelector("#curation-form");
    for (const [key, value] of Object.entries(data.policy)) {
      const field = form.elements.namedItem(key);
      if (field.type === "checkbox") field.checked = value;
      else field.value = value;
    }
    curationRefreshing = data.refreshing;
    const meta = data.status || {};
    const errors = Object.entries(meta.errors || {}).map(([source, error]) => `${source}: ${error}`);
    const at = meta.at ? new Date(meta.at).toLocaleString("ru-RU") : "ещё не обновлялся";
    document.querySelector("#curation-status").textContent = `${data.refreshing ? "Обновление каталога выполняется. " : ""}Каталог: ${at}. Предложений: ${data.items.length}. ${data.pending_prepare ? "Подготовка программы ожидает повторной попытки. " : ""}${errors.length ? "Источники с ошибками: " + errors.join("; ") + ". Сохранён предыдущий каталог." : ""}`;
    document.querySelector("#curation-location").textContent = `Папка на NAS: /Volume1/local-iptv-manager/media/Library. Проверено файлов за последний проход: ${data.library_status?.indexed || 0}, добавлено в очередь: ${data.library_status?.linked || 0}. Ошибок файлов: ${data.library_status?.errors?.length || 0}.`;
    const root = document.querySelector("#curation-items");
    const items = [...data.items].sort((a, b) => Number(a.excluded) - Number(b.excluded) || (b.score || 0) - (a.score || 0));
    for (const item of items) {
      const row = document.createElement("div");
      row.className = "release-row";
      const link = document.createElement("a");
      link.textContent = item.title;
      if (/^https:\/\//.test(item.url)) link.href = item.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      const meta = document.createElement("small");
      const rating = item.rating != null ? ` · ${item.rating.toFixed(1)} / 10 · ${item.votes} голосов` : item.views ? ` · ${item.views.toLocaleString("ru-RU")} просмотров` : "";
      const age = item.age != null ? ` · ${item.age}+` : "";
      const state = item.excluded ? "Исключено" : !item.eligible ? "Не проходит текущие правила" : item.files ? `Файлов в очереди: ${item.files}` : "Ожидает готового файла";
      meta.textContent = `${curationKinds[item.kind]} · ${item.source}${rating}${age} · ${state}`;
      row.append(link, meta);
      const update = async body => {
        await api(`/api/channels/${target}/curation/item`, {method: "POST", body: JSON.stringify({id: item.id, ...body})});
        if (target === channel) await loadCuration();
      };
      if (!item.excluded && item.eligible && data.library_files.length) {
        const select = document.createElement("select");
        select.setAttribute("aria-label", `Файл для «${item.title}»`);
        select.add(new Option("Связать с готовым файлом…", ""));
        for (const file of data.library_files) select.add(new Option(`${file.title} · ${file.path}`, file.id));
        row.append(select, actionButton("Добавить файл в очередь", () => {
          if (!select.value) throw new Error("Выберите файл медиатеки");
          return update({media_id: select.value});
        }));
      }
      row.append(actionButton(item.excluded ? "Вернуть в подбор" : "Исключить", () => update({excluded: !item.excluded})));
      root.append(row);
    }
    if (!items.length) root.textContent = "Предложений пока нет. Обновите каталог или измените пороги рейтинга.";
  } catch (error) { if (request === curationRequest && target === channel) toast(error.message, true); }
}
document.querySelector("#curation-form").addEventListener("submit", event => {
  event.preventDefault();
  const target = channel;
  const form = event.currentTarget;
  const button = form.querySelector("button");
  const data = Object.fromEntries(new FormData(form));
  for (const key of ["min_rating", "min_votes", "recent_years", "max_age"]) data[key] = Number(data[key]);
  data.enabled = form.elements.namedItem("enabled").checked;
  button.disabled = true;
  perform(async () => {
    await api(`/api/channels/${target}/curation`, {method: "PUT", body: JSON.stringify(data)});
    toast("Правила сохранены. Обновите каталог для нового отбора.");
    if (target === channel) await loadCuration();
  }).finally(() => {button.disabled = false;});
});
for (const [id, endpoint, label] of [["refresh-curation", "refresh", "Обновление каталога запущено"], ["scan-library", "library", "Готовые файлы проверены"]]) {
  document.getElementById(id).addEventListener("click", event => {
    const button = event.currentTarget;
    button.disabled = true;
    perform(async () => {
      await api(`/api/curation/${endpoint}`, {method: "POST"});
      if (endpoint === "refresh") curationRefreshing = true;
      else await loadCuration();
      toast(label);
    }).finally(() => {button.disabled = false;});
  });
}
loadCuration();

setInterval(() => { if (!document.hidden && curationRefreshing) loadCuration(); }, 5000);
