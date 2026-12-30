(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const LABEL_BY_RATING = { like: "like", neutral: "skip", dislike: "dislike" };
  const RATING_TEXT = { like: "Нравится", neutral: "Нейтрально", dislike: "Не нравится" };
  const ICON_BY_KIND = { movie: "🎬", series: "📺", show: "🎭", gaming: "🎮", youtube: "▶" };
  const DEFAULT_MIX = { series: 30, movies: 30, youtube: 40 };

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
    creating: false,
    previousChannelKey: null,
    studioLoadedKey: null,
    saving: false,
    youtubeBusy: false,
    jobs: {},
    pollTimer: null,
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

  function capabilities() {
    return (state.data && state.data.capabilities) || {};
  }

  function splitList(value) {
    const seen = new Set();
    const result = [];
    for (const raw of String(value || "").split(/[\n,;]+/)) {
      const text = raw.replace(/\s+/g, " ").trim();
      if (text && !seen.has(text)) {
        seen.add(text);
        result.push(text);
      }
    }
    return result;
  }

  function numberOrNull(value) {
    const text = String(value ?? "").trim();
    if (!text) return null;
    const number = Number(text);
    return Number.isFinite(number) ? number : null;
  }

  function freshMix(mix) {
    return {
      series: Number(mix && mix.series) || 0,
      movies: Number(mix && mix.movies) || 0,
      youtube: Number(mix && mix.youtube) || 0,
    };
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
        if (a.home_rank && b.home_rank) return a.home_rank - b.home_rank;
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
      const active = !state.creating && channel.key === state.channelKey;
      const btn = el("button", "channel-tab" + (active ? " is-active" : ""));
      btn.type = "button";
      btn.setAttribute("aria-current", active ? "page" : "false");
      btn.append(el("span", "", channel.title), el("span", "tab-count", String(channel.count)));
      btn.addEventListener("click", () => selectChannel(channel.key));
      host.append(btn);
    }
    const add = el("button", "channel-tab new-channel-btn" + (state.creating ? " is-active" : ""));
    add.type = "button";
    add.textContent = "＋ Новый канал";
    add.title = "Создать канал по анкете";
    add.addEventListener("click", () => startNewChannel());
    host.append(add);
  }

  function stat(label, value, extraClass = "") {
    const box = el("div", "stat " + extraClass);
    box.append(el("span", "stat-label", label), el("span", "stat-value", String(value)));
    return box;
  }

  function renderHero(channel) {
    $("channelTitle").textContent = channel.title;
    $("channelSubtitle").textContent = channel.subtitle || "";
    const logo = $("channelLogo");
    if (channel.logo) {
      logo.src = channel.logo;
      logo.alt = "Логотип канала " + channel.title;
      logo.hidden = false;
    } else {
      logo.removeAttribute("src");
      logo.alt = "";
      logo.hidden = true;
    }
    $("channelStats").replaceChildren(
      stat("Всего карточек", channel.count),
      stat("Средний score", formatScore(channel.avg_score)),
      stat("Нравится", channel.counts.like, "like"),
      stat("Нейтрально", channel.counts.neutral, "neutral"),
      stat("Не нравится", channel.counts.dislike, "dislike"),
      stat("Без оценки", channel.counts.unrated),
    );
  }

  function renderNewHero() {
    $("channelTitle").textContent = "Новый канал";
    $("channelSubtitle").textContent = "Заполните анкету — канал появится в списке после сохранения.";
    const logo = $("channelLogo");
    logo.removeAttribute("src");
    logo.alt = "";
    logo.hidden = true;
    $("channelStats").replaceChildren();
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
    refreshBtn.disabled = state.refreshing || state.creating;
    refreshBtn.textContent = state.refreshing ? "Ищу новые…" : "↻ Подтянуть новые";
    if (emptyRefresh) {
      emptyRefresh.disabled = state.refreshing;
      emptyRefresh.textContent = state.refreshing ? "Ищу новые…" : "Подтянуть новые";
    }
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
        : "Очередь разобрана. Новые карточки появятся только по кнопке «Подтянуть новые».";
      updateRefreshUI();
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

  function studioMix() {
    return {
      series: Number.parseInt($("studioSeries").value, 10) || 0,
      movies: Number.parseInt($("studioMovies").value, 10) || 0,
      youtube: Number.parseInt($("studioYoutube").value, 10) || 0,
    };
  }

  function updateMixUI() {
    const mix = studioMix();
    const total = mix.series + mix.movies + mix.youtube;
    const badge = $("studioMixTotal");
    badge.textContent = total + "%";
    badge.classList.toggle("is-invalid", total !== 100);
    const base = Math.max(total, 1);
    $("mixBarSeries").style.width = (mix.series / base * 100) + "%";
    $("mixBarMovies").style.width = (mix.movies / base * 100) + "%";
    $("mixBarYoutube").style.width = (mix.youtube / base * 100) + "%";
    const isDefault = mix.series === 30 && mix.movies === 30 && mix.youtube === 40;
    $("studioMixHint").textContent = total === 100
      ? (isDefault
        ? "По умолчанию: 30% сериалы, 30% фильмы, 40% YouTube."
        : `Баланс: ${mix.series}% сериалы · ${mix.movies}% фильмы · ${mix.youtube}% YouTube.`)
      : `Сумма ${total}% — нужно ровно 100%.`;
  }

  function updatePromptCounter() {
    $("studioPromptCounter").textContent = `${$("studioPrompt").value.length} / 6000`;
  }

  function setEvalBadge(kind, label) {
    const badge = $("studioEvalBadge");
    badge.textContent = label;
    badge.className = "status-pill" + (kind ? " is-" + kind : "");
  }

  function renderStudioEvaluation(channel) {
    const box = $("studioEvalStatus");
    const evaluateButton = $("studioSaveEvaluateBtn");
    if (state.creating || !channel) {
      setEvalBadge("", "—");
      box.className = "eval-status";
      box.textContent = "Сначала сохраните анкету нового канала — после этого станет доступна переоценка.";
      evaluateButton.disabled = true;
      return;
    }
    if (!capabilities().evaluate) {
      setEvalBadge("", "—");
      box.className = "eval-status";
      box.textContent = "Переоценка не подключена. Запустите панель командой «panel» в рабочей копии агента.";
      evaluateButton.disabled = true;
      return;
    }
    const job = state.jobs[channel.key] || channel.evaluation || { state: "idle" };
    evaluateButton.disabled = state.saving || job.state === "running";
    if (job.state === "running") {
      setEvalBadge("busy", "идёт оценка");
      box.className = "eval-status is-running";
      box.textContent = job.progress || "Оценка идёт…";
      return;
    }
    if (job.state === "failed") {
      setEvalBadge("error", "ошибка");
      box.className = "eval-status is-error";
      box.textContent = job.error || "Переоценка не выполнена.";
      return;
    }
    if (job.state === "done" || job.state === "partial") {
      const result = job.result || {};
      const counts = (result.channels || {})[channel.key] || {};
      const parts = [];
      if (Number.isFinite(counts.evaluated)) parts.push(`оценено ${counts.evaluated}`);
      if (Number.isFinite(counts.failed)) parts.push(`ошибок ${counts.failed}`);
      if (Number.isFinite(counts.already_evaluated) && counts.evaluated === 0 && counts.failed === 0) {
        parts.push(`уже было оценено ${counts.already_evaluated}`);
      }
      if (Number.isFinite(counts.rejected_by_filters)) parts.push(`отсеяно фильтрами ${counts.rejected_by_filters}`);
      const statusText = job.state === "done" ? "Готово" : "Завершено с ошибками";
      const when = job.finished_at ? " · " + new Date(job.finished_at).toLocaleString("ru-RU", { hour: "2-digit", minute: "2-digit" }) : "";
      setEvalBadge(job.state === "done" ? "ok" : "error", job.state === "done" ? "готово" : "частично");
      box.className = "eval-status " + (job.state === "done" ? "is-ok" : "is-error");
      box.textContent = `${statusText}${when}: ${parts.join(", ") || "нет кандидатов для оценки"}.`;
      return;
    }
    setEvalBadge("", "готова");
    box.className = "eval-status";
    box.textContent = "Оценка ещё не запускалась в этой сессии. Нажмите «Сохранить и переоценить».";
  }

  function renderYoutubeState(channel) {
    const yt = (channel && channel.youtube) || { url: "", channel_id: "", title: "" };
    const connected = Boolean(yt.url);
    const available = capabilities().youtube !== false;
    $("studioYoutubeBadge").textContent = connected ? "подключён" : "не подключён";
    $("studioYoutubeBadge").className = "status-pill" + (connected ? " is-ok" : "");
    $("studioYoutubeConnected").hidden = !connected;
    if (connected) {
      $("studioYoutubeTitle").textContent = yt.title || yt.channel_id || "YouTube-канал";
      $("studioYoutubeLink").href = yt.url;
    }
    $("studioYoutubeSaveBtn").textContent = connected ? "Обновить видео" : "Подключить канал";
    $("studioYoutubeDisconnectBtn").hidden = !connected;
    const disabled = state.creating || state.youtubeBusy || !available;
    $("studioYoutubeSaveBtn").disabled = disabled;
    $("studioYoutubeDisconnectBtn").disabled = state.youtubeBusy;
    $("studioYoutubeUrl").disabled = state.creating || state.youtubeBusy || !available;
    if (state.creating) {
      $("studioYoutubeSaveBtn").title = "Сначала сохраните канал";
    } else if (!available) {
      $("studioYoutubeSaveBtn").title = "Подключение YouTube не настроено в этой панели";
    } else {
      $("studioYoutubeSaveBtn").title = "";
    }
  }

  function fillStudioForm(channel) {
    const mix = freshMix(channel ? channel.source_mix : DEFAULT_MIX);
    $("studioTitle").value = channel ? channel.title : "";
    $("studioSubtitle").value = channel ? (channel.subtitle || "") : "";
    $("studioDescription").value = channel ? (channel.description || "") : "";
    $("studioInterests").value = channel ? (channel.interests || []).join("\n") : "";
    $("studioAvoid").value = channel ? (channel.avoid || []).join("\n") : "";
    $("studioAge").value = channel && channel.age_max != null ? channel.age_max : "";
    $("studioMinYear").value = channel && channel.min_year != null ? channel.min_year : "";
    $("studioMinRating").value = channel && channel.min_tmdb_rating != null ? channel.min_tmdb_rating : "";
    $("studioThreshold").value = channel ? channel.recommend_threshold : 70;
    $("studioSeries").value = mix.series;
    $("studioMovies").value = mix.movies;
    $("studioYoutube").value = mix.youtube;
    $("studioPrompt").value = channel ? (channel.custom_prompt || "") : "";
    const yt = (channel && channel.youtube) || { url: "" };
    $("studioYoutubeUrl").value = yt.url || "";
    updateMixUI();
    updatePromptCounter();
  }

  function renderStudio(channel) {
    $("studioEyebrow").textContent = state.creating ? "Создание канала" : "Настройка канала";
    $("studioHeading").textContent = state.creating ? "Анкета нового канала" : "Анкета для ИИ";
    $("studioLead").textContent = state.creating
      ? "Опишите канал и задайте баланс контента. Новый канал появится в списке после сохранения."
      : "Ответьте на вопросы — агент будет оценивать контент по вашим правилам. Поля можно менять в любой момент.";
    const formKey = state.creating ? "__new__" : channel.key;
    if (state.studioLoadedKey !== formKey) {
      fillStudioForm(state.creating ? null : channel);
      state.studioLoadedKey = formKey;
    } else {
      updateMixUI();
      updatePromptCounter();
    }
    $("studioSaveBtn").textContent = state.creating ? "Создать канал" : "Сохранить анкету";
    $("studioSaveEvaluateBtn").textContent = state.creating ? "Создать и переоценить" : "Сохранить и переоценить";
    $("studioSaveBtn").disabled = state.saving;
    $("studioSaveHint").textContent = state.creating
      ? "После сохранения канал появится во вкладках и в локальной базе агента."
      : "Изменения сохраняются в локальной базе агента. Смена промпта скрывает старые оценки до переоценки.";
    renderYoutubeState(state.creating ? null : channel);
    renderStudioEvaluation(state.creating ? null : channel);
  }

  function collectSurvey() {
    const title = $("studioTitle").value.trim();
    const description = $("studioDescription").value.trim();
    if (!title) throw new Error("Укажите название канала");
    if (!description) throw new Error("Заполните описание канала — по нему ИИ понимает тему");
    const mix = studioMix();
    for (const [key, label] of [["series", "сериалы"], ["movies", "фильмы"], ["youtube", "YouTube"]]) {
      if (!Number.isInteger(mix[key]) || mix[key] < 0 || mix[key] > 100) {
        throw new Error(`Доля «${label}» должна быть целым числом от 0 до 100`);
      }
    }
    if (mix.series + mix.movies + mix.youtube !== 100) {
      throw new Error("Сумма долей сериалов, фильмов и YouTube должна быть 100%");
    }
    const threshold = Number($("studioThreshold").value);
    if (!Number.isFinite(threshold) || threshold < 0 || threshold > 100) {
      throw new Error("Порог рекомендации должен быть от 0 до 100");
    }
    return {
      title,
      subtitle: $("studioSubtitle").value.trim(),
      description,
      interests: splitList($("studioInterests").value),
      avoid: splitList($("studioAvoid").value),
      age_max: numberOrNull($("studioAge").value),
      min_year: numberOrNull($("studioMinYear").value),
      min_tmdb_rating: numberOrNull($("studioMinRating").value),
      recommend_threshold: Math.round(threshold),
      source_mix: mix,
      custom_prompt: $("studioPrompt").value.trim(),
    };
  }

  async function reloadPanelData() {
    const data = await loadPanelData();
    state.data = data;
    if (state.channelKey && !data.channels.some((channel) => channel.key === state.channelKey)) {
      state.channelKey = data.channels[0] ? data.channels[0].key : null;
    }
    if (!state.channelKey && data.channels.length) state.channelKey = data.channels[0].key;
    for (const channel of data.channels) {
      if (channel.evaluation && channel.evaluation.state !== "idle") {
        state.jobs[channel.key] = channel.evaluation;
      }
    }
    markPanelUpdated();
  }

  async function saveSurvey(withEvaluation) {
    if (state.saving) return;
    let survey;
    try {
      survey = collectSurvey();
    } catch (error) {
      showToast(error instanceof Error ? error.message : "Проверьте анкету", true);
      return;
    }
    state.saving = true;
    renderStudio(state.creating ? null : currentChannel());
    try {
      const creating = state.creating;
      const key = creating ? null : state.channelKey;
      const response = await fetch(
        creating ? "/api/channels" : `/api/channels/${encodeURIComponent(key)}/profile`,
        {
          method: creating ? "POST" : "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(survey),
        },
      );
      const result = await response.json().catch(() => ({}));
      if (!response.ok || !result.ok) throw new Error(result.error || "Не удалось сохранить анкету");
      const savedKey = creating ? result.channel : key;
      if (result.prompt_changed) delete state.jobs[savedKey];
      state.creating = false;
      state.channelKey = savedKey;
      state.studioLoadedKey = null;
      history.replaceState(null, "", "#" + savedKey);
      await reloadPanelData();
      state.saving = false;
      state.studioLoadedKey = null;
      renderAll();
      showToast(creating ? `Канал создан: ${survey.title}` : (result.prompt_changed ? "Анкета и промпт сохранены — старая оценка скрыта до переоценки" : "Анкета сохранена"));
      if (withEvaluation) await startEvaluation(savedKey);
    } catch (error) {
      state.saving = false;
      renderAll();
      showToast(error instanceof Error ? error.message : "Не удалось сохранить анкету", true);
    }
  }

  async function connectYoutube() {
    const channel = currentChannel();
    if (!channel || state.creating || state.youtubeBusy) return;
    const url = $("studioYoutubeUrl").value.trim();
    if (!url) {
      showToast("Укажите ссылку на YouTube-канал или @handle", true);
      return;
    }
    state.youtubeBusy = true;
    renderYoutubeState(channel);
    $("studioYoutubeSaveBtn").textContent = "Подключаю…";
    try {
      const response = await fetch(`/api/channels/${encodeURIComponent(channel.key)}/youtube`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok || !result.ok) throw new Error(result.error || "Не удалось подключить YouTube-канал");
      state.youtubeBusy = false;
      await reloadPanelData();
      state.studioLoadedKey = null;
      state.channelKey = channel.key;
      renderAll();
      const videos = (result.result && result.result.videos) || {};
      showToast(`YouTube подключён: новых роликов ${videos.new || 0}`);
    } catch (error) {
      state.youtubeBusy = false;
      renderAll();
      showToast(error instanceof Error ? error.message : "Не удалось подключить YouTube-канал", true);
    }
  }

  async function disconnectYoutube() {
    const channel = currentChannel();
    if (!channel || state.creating || state.youtubeBusy) return;
    if (!window.confirm("Отключить YouTube-канал? Импортированные ролики останутся в подборке.")) return;
    state.youtubeBusy = true;
    renderYoutubeState(channel);
    try {
      const response = await fetch(`/api/channels/${encodeURIComponent(channel.key)}/youtube`, { method: "DELETE" });
      const result = await response.json().catch(() => ({}));
      if (!response.ok || !result.ok) throw new Error(result.error || "Не удалось отключить YouTube-канал");
      state.youtubeBusy = false;
      await reloadPanelData();
      state.studioLoadedKey = null;
      state.channelKey = channel.key;
      renderAll();
      showToast("YouTube-канал отключён");
    } catch (error) {
      state.youtubeBusy = false;
      renderAll();
      showToast(error instanceof Error ? error.message : "Не удалось отключить YouTube-канал", true);
    }
  }

  function scheduleEvaluationPoll(key) {
    window.clearTimeout(state.pollTimer);
    const tick = async () => {
      try {
        const response = await fetch(`/api/channels/${encodeURIComponent(key)}/evaluate`, { cache: "no-store" });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok || !payload.ok) throw new Error(payload.error || "Не удалось узнать статус оценки");
        const job = payload.job || { state: "idle" };
        state.jobs[key] = job;
        const channel = currentChannel();
        if (state.mode === "studio" && channel && channel.key === key) {
          renderStudioEvaluation(channel);
        }
        if (job.state === "running") {
          state.pollTimer = window.setTimeout(tick, 1500);
        } else {
          await reloadPanelData();
          const current = currentChannel();
          if (state.mode === "studio" && current && current.key === key) renderStudioEvaluation(current);
          if (channel && channel.key === key) renderTabs();
          if (job.state === "done") showToast("Переоценка завершена");
          else if (job.state === "partial") showToast("Переоценка завершена с ошибками", true);
          else if (job.state === "failed") showToast(job.error || "Переоценка не выполнена", true);
        }
      } catch (error) {
        showToast(error instanceof Error ? error.message : "Ошибка опроса статуса оценки", true);
      }
    };
    tick();
  }

  async function startEvaluation(key) {
    if (!capabilities().evaluate) {
      showToast("Переоценка не подключена", true);
      return;
    }
    try {
      const response = await fetch(`/api/channels/${encodeURIComponent(key)}/evaluate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ force: true }),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok || !result.ok) throw new Error(result.error || "Не удалось запустить переоценку");
      state.jobs[key] = result.job || { state: "running" };
      const channel = currentChannel();
      if (channel && channel.key === key) renderStudioEvaluation(channel);
      scheduleEvaluationPoll(key);
    } catch (error) {
      showToast(error instanceof Error ? error.message : "Не удалось запустить переоценку", true);
    }
  }

  function renderModeButtons() {
    const review = state.mode === "review";
    const catalog = state.mode === "catalog";
    const studio = state.mode === "studio";
    $("reviewModeBtn").classList.toggle("is-active", review);
    $("catalogModeBtn").classList.toggle("is-active", catalog);
    $("studioModeBtn").classList.toggle("is-active", studio);
    $("reviewModeBtn").setAttribute("aria-selected", String(review));
    $("catalogModeBtn").setAttribute("aria-selected", String(catalog));
    $("studioModeBtn").setAttribute("aria-selected", String(studio));
  }

  function renderAll() {
    renderTabs();
    renderModeButtons();
    if (state.mode === "studio") {
      $("catalogToolbar").hidden = true;
      $("catalogView").hidden = true;
      $("reviewView").hidden = true;
      $("studioView").hidden = false;
      if (state.creating) {
        renderNewHero();
        renderStudio(null);
        currentReviewAction = null;
        updateRefreshUI();
        return;
      }
      const channel = currentChannel();
      if (!channel) return;
      renderHero(channel);
      renderStudio(channel);
      currentReviewAction = null;
      updateRefreshUI();
      return;
    }
    const channel = currentChannel();
    if (!channel) return;
    $("studioView").hidden = true;
    renderHero(channel);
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
    const next = ["review", "catalog", "studio"].includes(mode) ? mode : "review";
    if (state.creating && next !== "studio") {
      state.creating = false;
      state.channelKey = state.previousChannelKey || (state.data.channels[0] && state.data.channels[0].key) || null;
      state.studioLoadedKey = null;
      if (state.channelKey) history.replaceState(null, "", "#" + state.channelKey);
    }
    if (next === "studio" && !state.creating) state.studioLoadedKey = null;
    state.mode = next;
    renderAll();
  }

  function startNewChannel() {
    if (!state.data) return;
    state.previousChannelKey = state.channelKey;
    state.creating = true;
    state.channelKey = null;
    state.studioLoadedKey = null;
    state.mode = "studio";
    history.replaceState(null, "", "#new");
    window.scrollTo({ top: 0, behavior: "smooth" });
    renderAll();
  }

  function selectChannel(key) {
    if (!state.data || !state.data.channels.some((channel) => channel.key === key)) return;
    state.creating = false;
    state.channelKey = key;
    state.studioLoadedKey = null;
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

  async function pullNewCards() {
    if (state.refreshing || state.creating) return;
    state.refreshing = true;
    updateRefreshUI();
    if (state.mode === "review" && currentChannel() && reviewQueue(currentChannel()).length === 0) renderReview();
    try {
      const response = await fetch("/api/refresh", {
        method: "POST",
        headers: { "X-Refresh-Requested-By": "manual-button" },
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload.ok) throw new Error(payload.error || "Не удалось подтянуть новые карточки");
      const result = payload.result || {};
      await reloadPanelData();
      state.studioLoadedKey = null;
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
      const requestedMode = new URLSearchParams(location.search).get("mode");
      if (["review", "catalog", "studio"].includes(requestedMode)) state.mode = requestedMode;
      const wanted = decodeURIComponent(location.hash.replace(/^#/, ""));
      for (const channel of state.data.channels) {
        if (channel.evaluation && channel.evaluation.state !== "idle") {
          state.jobs[channel.key] = channel.evaluation;
        }
      }
      if (wanted === "new") {
        state.previousChannelKey = state.data.channels[0].key;
        state.creating = true;
        state.channelKey = null;
        state.mode = "studio";
      } else {
        state.channelKey = state.data.channels.some((channel) => channel.key === wanted)
          ? wanted : state.data.channels[0].key;
      }
      state.ratingFilter = state.channelKey === "my" ? "recommended" : "all";
      markPanelUpdated();
      $("loadingState").hidden = true;
      $("sortSelect").value = state.sort;
      renderAll();
      const running = state.data.channels.find((channel) => channel.evaluation && channel.evaluation.state === "running");
      if (running) scheduleEvaluationPoll(running.key);
    } catch (error) {
      $("loadingState").hidden = true;
      $("errorState").hidden = false;
      $("errorState").textContent = "Не удалось загрузить панель: " + (error instanceof Error ? error.message : String(error));
    }
  }

  $("reviewModeBtn").addEventListener("click", () => setMode("review"));
  $("catalogModeBtn").addEventListener("click", () => setMode("catalog"));
  $("studioModeBtn").addEventListener("click", () => setMode("studio"));
  $("refreshBtn").addEventListener("click", () => pullNewCards());
  $("reviewEmptyRefresh").addEventListener("click", () => pullNewCards());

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

  for (const id of ["studioSeries", "studioMovies", "studioYoutube"]) {
    $(id).addEventListener("input", updateMixUI);
  }
  $("studioPrompt").addEventListener("input", updatePromptCounter);
  $("mixPresetBtn").addEventListener("click", () => {
    $("studioSeries").value = DEFAULT_MIX.series;
    $("studioMovies").value = DEFAULT_MIX.movies;
    $("studioYoutube").value = DEFAULT_MIX.youtube;
    updateMixUI();
  });
  $("studioSaveBtn").addEventListener("click", () => saveSurvey(false));
  $("studioSaveEvaluateBtn").addEventListener("click", () => saveSurvey(true));
  $("studioYoutubeSaveBtn").addEventListener("click", connectYoutube);
  $("studioYoutubeDisconnectBtn").addEventListener("click", disconnectYoutube);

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
