(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const LABEL_BY_RATING = { like: "like", neutral: "skip", dislike: "dislike" };
  const RATING_TEXT = { like: "Нравится", neutral: "Нейтрально", dislike: "Не нравится" };
  const ICON_BY_KIND = { movie: "🎬", series: "📺", show: "🎭", gaming: "🎮", youtube: "▶" };

  const state = {
    data: null,
    channelKey: null,
    mode: "review",
    typeFilter: "all",
    ratingFilter: "all",
    search: "",
    sort: "score-desc",
    pending: new Set(),
    refreshing: false,
    autoRefreshAttempted: new Set(),
  };
  let currentReviewAction = null;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function currentChannel() {
    if (!state.data) return null;
    return state.data.channels.find((channel) => channel.key === state.channelKey) || null;
  }

  function formatViews(value) {
    if (!value) return "";
    if (value >= 1000000) return (value / 1000000).toFixed(value >= 10000000 ? 0 : 1).replace(".", ",") + " млн просмотров";
    if (value >= 1000) return Math.round(value / 1000) + " тыс. просмотров";
    return value + " просмотров";
  }

  function formatScore(score) {
    return Number.isFinite(score) ? String(score) : "—";
  }

  function scoreValue(item) {
    return Number.isFinite(item.score) ? item.score : -Infinity;
  }

  function recalcCounts(channel) {
    const counts = { like: 0, neutral: 0, dislike: 0, unrated: 0 };
    for (const item of channel.items) {
      if (item.feedback === "skip") counts.neutral += 1;
      else if (item.feedback === "like" || item.feedback === "dislike") counts[item.feedback] += 1;
      else counts.unrated += 1;
    }
    channel.counts = counts;
  }

  function reviewQueue(channel) {
    return channel.items
      .filter((item) => item.feedback === null || item.feedback === undefined)
      .sort((a, b) => {
        const aTime = Date.parse(a.first_seen_at || "") || 0;
        const bTime = Date.parse(b.first_seen_at || "") || 0;
        if (bTime !== aTime) return bTime - aTime;
        const aScore = scoreValue(a);
        const bScore = scoreValue(b);
        if (bScore !== aScore) return bScore - aScore;
        return a.title.localeCompare(b.title, "ru");
      });
  }

  function renderTabs() {
    const host = $("channelTabs");
    host.replaceChildren();
    for (const channel of state.data.channels) {
      const btn = el("button", "channel-tab" + (channel.key === state.channelKey ? " is-active" : ""));
      btn.type = "button";
      btn.setAttribute("aria-current", channel.key === state.channelKey ? "page" : "false");
      btn.append(el("span", "", channel.title), el("span", "tab-count", String(channel.count)));
      btn.addEventListener("click", () => selectChannel(channel.key));
      host.append(btn);
    }
  }

  function stat(label, value, extraClass = "") {
    const box = el("div", "stat " + extraClass);
    box.append(el("span", "stat-label", label), el("span", "stat-value", String(value)));
    return box;
  }

  function renderHero(channel) {
    $("channelTitle").textContent = channel.title;
    $("channelSubtitle").textContent = channel.subtitle || "";
    $("channelStats").replaceChildren(
      stat("Всего карточек", channel.count),
      stat("Средний score", formatScore(channel.avg_score)),
      stat("Нравится", channel.counts.like, "like"),
      stat("Нейтрально", channel.counts.neutral, "neutral"),
      stat("Не нравится", channel.counts.dislike, "dislike"),
      stat("Без оценки", channel.counts.unrated),
    );
  }

  function makeFilterButton(text, value, active, onClick) {
    const btn = el("button", (text === value ? "filter-btn" : "seg-btn") + (active ? " is-active" : ""), text);
    btn.type = "button";
    btn.dataset.value = value;
    btn.addEventListener("click", onClick);
    return btn;
  }

  function renderFilters(channel) {
    const types = [
      ["all", "Всё", channel.items.length],
      ["screen", "Фильмы и сериалы", channel.items.filter((item) => item.media_type === "screen").length],
      ["video", "Видео", channel.items.filter((item) => item.media_type === "video").length],
    ].filter(([value, , count]) => value === "all" || count > 0);
    if (!types.some(([value]) => value === state.typeFilter)) state.typeFilter = "all";

    const typeHost = $("typeFilter");
    typeHost.replaceChildren();
    for (const [value, label, count] of types) {
      const btn = el("button", "seg-btn" + (state.typeFilter === value ? " is-active" : ""), `${label} · ${count}`);
      btn.type = "button";
      btn.addEventListener("click", () => {
        state.typeFilter = value;
        renderCatalog();
      });
      typeHost.append(btn);
    }

    const filters = [
      ...(channel.key === "my" ? [["recommended", "Рекомендации", channel.items.length - channel.counts.dislike]] : []),
      ["all", "Все", channel.items.length],
      ["like", "👍 Нравится", channel.counts.like],
      ["neutral", "😐 Нейтрально", channel.counts.neutral],
      ["dislike", "👎 Не нравится", channel.counts.dislike],
      ["unrated", "Без оценки", channel.counts.unrated],
    ];
    const ratingHost = $("ratingFilter");
    ratingHost.replaceChildren();
    for (const [value, label, count] of filters) {
      const btn = el("button", "filter-btn" + (state.ratingFilter === value ? " is-active" : ""), `${label} · ${count}`);
      btn.type = "button";
      btn.addEventListener("click", () => {
        state.ratingFilter = value;
        renderCatalog();
      });
      ratingHost.append(btn);
    }
  }

  function ratingKey(item) {
    if (item.feedback === "skip") return "neutral";
    return item.feedback || null;
  }

  function filteredItems(channel) {
    const query = state.search.trim().toLocaleLowerCase("ru");
    const items = channel.items.filter((item) => {
      if (state.typeFilter !== "all" && item.media_type !== state.typeFilter) return false;
      if (state.ratingFilter === "recommended" && item.feedback === "dislike") return false;
      if (state.ratingFilter === "unrated" && ratingKey(item) !== null) return false;
      if (!["all", "recommended", "unrated"].includes(state.ratingFilter) && ratingKey(item) !== state.ratingFilter) return false;
      if (!query) return true;
      const haystack = [
        item.title, item.original_title, item.description, item.reason,
        item.source, item.group_label, ...(item.topics || []), ...(item.genres || []),
      ].join(" ").toLocaleLowerCase("ru");
      return haystack.includes(query);
    });
    if (state.sort === "score-asc") items.sort((a, b) => scoreValue(a) - scoreValue(b));
    else if (state.sort === "title") items.sort((a, b) => a.title.localeCompare(b.title, "ru"));
    else items.sort((a, b) => scoreValue(b) - scoreValue(a));
    return items;
  }

  function mediaPlaceholder(item) {
    const placeholder = el("div", "placeholder");
    placeholder.append(el("div", "placeholder-mark", ICON_BY_KIND[item.kind] || "▣"), el("span", "", "Нет изображения"));
    return placeholder;
  }

  function fillMedia(media, item) {
    if (!item.image) {
      media.classList.add("no-image");
      media.append(mediaPlaceholder(item));
      return;
    }
    media.style.setProperty("--poster", `url("${item.image.replaceAll('"', "%22")}")`);
    const img = el("img");
    img.loading = "lazy";
    img.decoding = "async";
    img.alt = "";
    img.src = item.image;
    img.addEventListener("error", () => {
      img.remove();
      media.classList.add("no-image");
      media.style.removeProperty("--poster");
      media.append(mediaPlaceholder(item));
    });
    media.append(img);
  }

  function addBadges(media, item) {
    const badges = el("div", "badges");
    badges.append(el("span", "badge", item.type_label));
    if (item.group_label) badges.append(el("span", "badge group", item.group_label));
    if (!Number.isFinite(item.score)) badges.append(el("span", "badge ai-pending", "Без оценки ИИ"));
    media.append(badges);
    if (Number.isFinite(item.score)) {
      const score = el("div", "score-badge");
      score.title = "Оценка ИИ: " + item.score + " из 100, уверенность " + item.confidence;
      score.append(el("b", "", String(item.score)), el("span", "", "из 100"));
      media.append(score);
    }
  }

  async function saveRating(channel, item, rating, buttons, options = {}) {
    const key = `${channel.key}|${item.id}`;
    if (state.pending.has(key)) return;
    state.pending.add(key);
    buttons.forEach((btn) => { btn.disabled = true; });
    try {
      const response = await fetch("/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ channel: channel.key, candidate_id: item.id, rating }),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok || !result.ok) throw new Error(result.error || "Не удалось сохранить оценку");
      item.feedback = result.label;
      item.feedback_label = RATING_TEXT[rating] || "";
      item.feedback_note = "оценка через веб-панель";
      recalcCounts(channel);
      const queueAfter = reviewQueue(channel).length;
      let message = `Сохранено: ${RATING_TEXT[rating]}`;
      if (options.fromReview && queueAfter > 0) message += " · следующая карточка";
      if (options.fromReview && queueAfter === 0) message += " · очередь разобрана";
      showToast(message);
      renderAll();
    } catch (error) {
      buttons.forEach((btn) => { btn.disabled = false; });
      showToast(error instanceof Error ? error.message : "Ошибка сохранения", true);
    } finally {
      state.pending.delete(key);
    }
  }

  async function clearRating(channel, item) {
    const key = `${channel.key}|${item.id}`;
    if (state.pending.has(key)) return;
    state.pending.add(key);
    try {
      const response = await fetch("/api/feedback", {
        method: "DELETE",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ channel: channel.key, candidate_id: item.id }),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok || !result.ok) throw new Error(result.error || "Не удалось сбросить оценку");
      item.feedback = null;
      item.feedback_label = "";
      item.feedback_note = "";
      recalcCounts(channel);
      showToast("Оценка сброшена");
      renderAll();
    } catch (error) {
      showToast(error instanceof Error ? error.message : "Ошибка сохранения", true);
    } finally {
      state.pending.delete(key);
    }
  }

  function renderCard(channel, item) {
    const card = el("article", "card");

    const media = el("div", "media" + (item.image ? "" : " no-image"));
    fillMedia(media, item);
    addBadges(media, item);
    card.append(media);

    const body = el("div", "card-body");
    const title = el("h2", "title");
    if (/^https?:\/\//i.test(item.url || "")) {
      const link = el("a", "", item.title);
      link.href = item.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      title.append(link);
    } else {
      title.textContent = item.title;
    }
    body.append(title);
    if (item.original_title) body.append(el("div", "original", "Оригинал: " + item.original_title));

    const metaPieces = [];
    if (item.year) metaPieces.push(String(item.year));
    if (item.countries && item.countries.length) metaPieces.push(item.countries.slice(0, 2).join(", "));
    if (item.duration_min) metaPieces.push(item.duration_min + " мин");
    if (item.views) metaPieces.push(formatViews(item.views));
    if (item.rating) metaPieces.push("TMDB " + Number(item.rating).toFixed(1));
    if (metaPieces.length) body.append(el("div", "meta", metaPieces.join("  ·  ")));

    if (item.genres && item.genres.length) {
      const chips = el("div", "genre-chips");
      item.genres.slice(0, 6).forEach((genre) => chips.append(el("span", "genre", genre)));
      body.append(chips);
    }

    const description = String(item.description || "Описание не указано.").trim();
    const desc = el("p", "description" + (description.length > 300 && !item._descriptionOpen ? " is-long" : ""), description);
    body.append(desc);
    if (description.length > 300) {
      const more = el("button", "more-btn", item._descriptionOpen ? "Свернуть" : "Показать полностью");
      more.type = "button";
      more.addEventListener("click", () => {
        item._descriptionOpen = !item._descriptionOpen;
        renderResults();
      });
      body.append(more);
    }

    const reasonBox = el("div", "reason-box");
    const reason = el("div", "reason");
    reason.append(el("span", "reason-mark", "✦"), el("span", "", item.reason || "Оценка ИИ отсутствует"));
    reasonBox.append(reason);
    if (item.source) reasonBox.append(el("div", "source", "Источник: " + item.source));
    body.append(reasonBox);
    body.append(el("hr", "divider"));

    const ratingLabel = el("div", "rating-label");
    ratingLabel.append(el("span", "", item.feedback ? "Ваша оценка: " + item.feedback_label : "Ваша оценка"));
    if (item.feedback) {
      const clear = el("button", "clear-btn", "Сбросить");
      clear.type = "button";
      clear.addEventListener("click", () => clearRating(channel, item));
      ratingLabel.append(clear);
    }
    body.append(ratingLabel);

    const group = el("div", "rate-group");
    const specs = [
      ["like", "👍", "Нравится"],
      ["neutral", "😐", "Нейтрально"],
      ["dislike", "👎", "Нет"],
    ];
    const buttons = [];
    for (const [rating, emoji, text] of specs) {
      const btn = el("button", "rate-btn " + rating + (ratingKey(item) === rating ? " is-active" : ""));
      btn.type = "button";
      btn.setAttribute("aria-pressed", String(ratingKey(item) === rating));
      btn.append(el("span", "emoji", emoji), el("span", "", text));
      btn.addEventListener("click", () => {
        if (ratingKey(item) === rating) return;
        saveRating(channel, item, rating, buttons);
      });
      buttons.push(btn);
      group.append(btn);
    }
    body.append(group);
    card.append(body);
    return card;
  }

  function renderResults() {
    const channel = currentChannel();
    if (!channel) return;
    const items = filteredItems(channel);
    $("resultCount").textContent = `Показано ${items.length} из ${channel.items.length}`;
    $("emptyState").hidden = items.length !== 0;
    const grid = $("grid");
    grid.hidden = items.length === 0;
    grid.replaceChildren();
    const fragment = document.createDocumentFragment();
    for (const item of items) fragment.append(renderCard(channel, item));
    grid.append(fragment);
  }

  function renderCatalog() {
    const channel = currentChannel();
    if (!channel) return;
    renderFilters(channel);
    renderResults();
  }

  function reviewMainMeta(item) {
    const pieces = [];
    if (item.year) pieces.push(String(item.year));
    if (item.countries && item.countries.length) pieces.push(item.countries.slice(0, 2).join(", "));
    if (item.duration_min) pieces.push(item.duration_min + " мин");
    if (item.views) pieces.push(formatViews(item.views));
    if (item.rating) pieces.push("TMDB " + Number(item.rating).toFixed(1));
    return pieces.join("  ·  ");
  }

  function renderReviewCard(channel, item, remaining) {
    const card = el("article", "review-card");

    const media = el("div", "review-media" + (item.image ? "" : " no-image"));
    fillMedia(media, item);
    addBadges(media, item);
    card.append(media);

    const body = el("div", "review-copy");
    const top = el("div", "review-topline");
    top.append(el("span", "review-kicker", `${channel.title} · ${item.type_label || "Карточка"}`));
    if (item.origin === "harvest") top.append(el("span", "new-chip", "новая"));
    body.append(top);

    const title = el("h2", "review-title");
    if (/^https?:\/\//i.test(item.url || "")) {
      const link = el("a", "", item.title);
      link.href = item.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      title.append(link);
    } else {
      title.textContent = item.title;
    }
    body.append(title);
    if (item.original_title) body.append(el("div", "original", "Оригинал: " + item.original_title));

    const metaText = reviewMainMeta(item);
    if (metaText) body.append(el("div", "meta", metaText));

    if (item.genres && item.genres.length) {
      const chips = el("div", "genre-chips");
      item.genres.slice(0, 8).forEach((genre) => chips.append(el("span", "genre", genre)));
      body.append(chips);
    }

    const description = String(item.description || "Описание не указано.").trim();
    body.append(el("p", "review-description", description));

    if (Number.isFinite(item.score) && item.reason) {
      const reasonBox = el("div", "reason-box");
      const reason = el("div", "reason");
      reason.append(el("span", "reason-mark", "✦"), el("span", "", item.reason));
      reasonBox.append(reason);
      body.append(reasonBox);
    }
    if (item.source) body.append(el("div", "source", "Источник: " + item.source));

    body.append(el("hr", "divider"));
    const hint = el("div", "review-choice-label", "Ваш выбор — следующая карточка откроется сама");
    body.append(hint);

    const actions = el("div", "review-actions");
    const dislike = el("button", "review-action review-dislike");
    dislike.type = "button";
    dislike.append(el("span", "review-action-emoji", "👎"), el("span", "review-action-text", "Не нравится"), el("kbd", "", "←"));
    const like = el("button", "review-action review-like");
    like.type = "button";
    like.append(el("span", "review-action-emoji", "👍"), el("span", "review-action-text", "Нравится"), el("kbd", "", "→"));
    const neutral = el("button", "review-neutral");
    neutral.type = "button";
    neutral.append(el("span", "", "😐 Нейтрально"), el("kbd", "", "N"));
    const buttons = [dislike, like, neutral];
    dislike.addEventListener("click", () => saveRating(channel, item, "dislike", buttons, { fromReview: true }));
    like.addEventListener("click", () => saveRating(channel, item, "like", buttons, { fromReview: true }));
    neutral.addEventListener("click", () => saveRating(channel, item, "neutral", buttons, { fromReview: true }));
    actions.append(dislike, like);
    body.append(actions, neutral);

    const sub = el("div", "review-keys");
    sub.append(el("span", "", `Осталось в очереди: ${remaining}`), el("span", "", "Клавиши: ← / → / N"));
    body.append(sub);
    card.append(body);
    return card;
  }

  function updateRefreshUI() {
    const refreshBtn = $("refreshBtn");
    const emptyRefresh = $("reviewEmptyRefresh");
    refreshBtn.disabled = state.refreshing;
    refreshBtn.textContent = state.refreshing ? "Ищу новые…" : "↻ Подтянуть новые";
    if (emptyRefresh) {
      emptyRefresh.disabled = state.refreshing;
      emptyRefresh.textContent = state.refreshing ? "Ищу новые…" : "Подтянуть новые";
    }
  }

  function maybeAutoRefresh(channel) {
    if (state.mode !== "review" || state.refreshing || state.autoRefreshAttempted.has(channel.key)) return;
    state.autoRefreshAttempted.add(channel.key);
    window.setTimeout(() => {
      const current = currentChannel();
      if (state.mode !== "review" || state.refreshing || !current || current.key !== channel.key) return;
      if (reviewQueue(current).length === 0) pullNewCards({ auto: true });
    }, 400);
  }

  function renderReview() {
    const channel = currentChannel();
    if (!channel) return;
    const queue = reviewQueue(channel);
    const total = channel.items.length;
    const rated = total - queue.length;
    const host = $("reviewCardHost");
    const empty = $("reviewEmpty");
    const progress = total ? Math.round((rated / total) * 100) : 100;

    $("reviewHeading").textContent = "Следующая карточка";
    $("reviewMeta").textContent = `Карточек в подборке: ${total} · вы уже оценили: ${rated}`;
    $("reviewRemaining").textContent = String(queue.length);
    $("reviewProgressBar").style.width = `${progress}%`;

    if (!queue.length) {
      host.replaceChildren();
      host.hidden = true;
      empty.hidden = false;
      currentReviewAction = null;
      $("reviewEmptyText").textContent = state.refreshing
        ? "Ищу новые карточки по всем каналам…"
        : "Новые карточки этого канала закончились.";
      updateRefreshUI();
      maybeAutoRefresh(channel);
      return;
    }

    empty.hidden = true;
    host.hidden = false;
    host.replaceChildren(renderReviewCard(channel, queue[0], queue.length));
    currentReviewAction = (rating) => {
      const current = currentChannel();
      if (!current || current.key !== channel.key || state.mode !== "review") return;
      const now = reviewQueue(current);
      if (!now.length) return;
      const buttons = Array.from(host.querySelectorAll("button"));
      saveRating(current, now[0], rating, buttons, { fromReview: true });
    };
    updateRefreshUI();
  }

  function renderModeButtons() {
    const review = state.mode === "review";
    $("reviewModeBtn").classList.toggle("is-active", review);
    $("catalogModeBtn").classList.toggle("is-active", !review);
    $("reviewModeBtn").setAttribute("aria-selected", String(review));
    $("catalogModeBtn").setAttribute("aria-selected", String(!review));
  }

  function renderAll() {
    const channel = currentChannel();
    if (!channel) return;
    renderTabs();
    renderHero(channel);
    renderModeButtons();
    const catalog = state.mode === "catalog";
    $("catalogToolbar").hidden = !catalog;
    $("catalogView").hidden = !catalog;
    $("reviewView").hidden = catalog;
    if (catalog) {
      renderCatalog();
      currentReviewAction = null;
    } else {
      renderReview();
    }
    updateRefreshUI();
  }

  function setMode(mode) {
    state.mode = mode === "catalog" ? "catalog" : "review";
    renderAll();
  }

  function selectChannel(key) {
    if (!state.data || !state.data.channels.some((channel) => channel.key === key)) return;
    state.channelKey = key;
    state.typeFilter = "all";
    state.ratingFilter = key === "my" ? "recommended" : "all";
    state.search = "";
    state.sort = "score-desc";
    $("searchInput").value = "";
    $("sortSelect").value = state.sort;
    history.replaceState(null, "", "#" + key);
    window.scrollTo({ top: 0, behavior: "smooth" });
    renderAll();
  }

  let toastTimer = null;
  function showToast(message, isError = false) {
    const toast = $("toast");
    toast.textContent = message;
    toast.className = "toast is-visible" + (isError ? " is-error" : "");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => { toast.className = "toast"; }, 3000);
  }

  async function loadPanelData() {
    const response = await fetch("/api/panel", { cache: "no-store" });
    if (!response.ok) throw new Error("Сервер вернул " + response.status);
    const data = await response.json();
    if (!data.channels || !data.channels.length) throw new Error("Нет каналов");
    return data;
  }

  function markPanelUpdated() {
    $("generatedAt").textContent = "Обновлено " + new Date(state.data.generated_at).toLocaleString("ru-RU", {
      day: "numeric", month: "long", hour: "2-digit", minute: "2-digit",
    });
  }

  function refreshSummary(result) {
    const parts = Object.entries(result.channels || {}).map(([key, item]) => `${key}: +${item.qualified_added}`);
    if (result.total_qualified_added > 0) return `Новые карточки: ${parts.join(" · ")}`;
    if (result.total_added > 0) return `Добавлено ${result.total_added}, но после фильтров новых карточек нет`;
    return "Новых карточек не найдено";
  }

  async function pullNewCards({ auto = false } = {}) {
    if (state.refreshing) return;
    state.refreshing = true;
    updateRefreshUI();
    if (state.mode === "review" && currentChannel() && reviewQueue(currentChannel()).length === 0) renderReview();
    try {
      const response = await fetch("/api/refresh", { method: "POST" });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload.ok) throw new Error(payload.error || "Не удалось подтянуть новые карточки");
      const result = payload.result || {};
      state.data = await loadPanelData();
      if (!state.data.channels.some((channel) => channel.key === state.channelKey)) {
        state.channelKey = state.data.channels[0].key;
      }
      markPanelUpdated();
      for (const [key, item] of Object.entries(result.channels || {})) {
        if ((item.qualified_added || 0) > 0) state.autoRefreshAttempted.delete(key);
      }
      state.refreshing = false;
      renderAll();
      showToast(refreshSummary(result));
    } catch (error) {
      state.refreshing = false;
      updateRefreshUI();
      renderAll();
      showToast(error instanceof Error ? error.message : "Не удалось подтянуть новые карточки", true);
    }
  }

  async function init() {
    try {
      state.data = await loadPanelData();
      const wanted = decodeURIComponent(location.hash.replace(/^#/, ""));
      state.channelKey = state.data.channels.some((channel) => channel.key === wanted)
        ? wanted : state.data.channels[0].key;
      state.ratingFilter = state.channelKey === "my" ? "recommended" : "all";
      markPanelUpdated();
      $("loadingState").hidden = true;
      $("sortSelect").value = state.sort;
      renderAll();
    } catch (error) {
      $("loadingState").hidden = true;
      $("errorState").hidden = false;
      $("errorState").textContent = "Не удалось загрузить панель: " + (error instanceof Error ? error.message : String(error));
    }
  }

  $("reviewModeBtn").addEventListener("click", () => setMode("review"));
  $("catalogModeBtn").addEventListener("click", () => setMode("catalog"));
  $("refreshBtn").addEventListener("click", () => pullNewCards({ auto: false }));
  $("reviewEmptyRefresh").addEventListener("click", () => pullNewCards({ auto: false }));

  $("searchInput").addEventListener("input", (event) => {
    state.search = event.target.value;
    renderResults();
  });
  $("sortSelect").addEventListener("change", (event) => {
    state.sort = event.target.value;
    renderResults();
  });
  $("resetFilters").addEventListener("click", () => {
    state.typeFilter = "all";
    state.ratingFilter = state.channelKey === "my" ? "recommended" : "all";
    state.search = "";
    $("searchInput").value = "";
    renderCatalog();
  });

  document.addEventListener("keydown", (event) => {
    if (state.mode !== "review" || !currentReviewAction || state.pending.size) return;
    const target = event.target;
    if (target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return;
    let rating = null;
    if (event.key === "ArrowRight" || event.key === "1") rating = "like";
    else if (event.key === "ArrowLeft" || event.key === "2") rating = "dislike";
    else if (event.key.toLowerCase() === "n" || event.key === "0") rating = "neutral";
    if (!rating) return;
    event.preventDefault();
    currentReviewAction(rating);
  });

  init();
})();
