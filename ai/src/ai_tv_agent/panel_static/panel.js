(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const LABEL_BY_RATING = { like: "like", neutral: "skip", dislike: "dislike" };
  const RATING_TEXT = { like: "Нравится", neutral: "Нейтрально", dislike: "Не нравится" };
  const ICON_BY_KIND = { movie: "🎬", series: "📺", show: "🎭", gaming: "🎮", youtube: "▶" };

  const state = {
    data: null,
    channelKey: null,
    typeFilter: "all",
    ratingFilter: "all",
    search: "",
    sort: "score-desc",
    pending: new Set(),
  };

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

  function recalcCounts(channel) {
    const counts = { like: 0, neutral: 0, dislike: 0, unrated: 0 };
    for (const item of channel.items) {
      if (item.feedback === "skip") counts.neutral += 1;
      else if (item.feedback === "like" || item.feedback === "dislike") counts[item.feedback] += 1;
      else counts.unrated += 1;
    }
    channel.counts = counts;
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
      stat("Средний score", channel.avg_score),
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
        renderFilters(channel);
        renderResults();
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
        renderFilters(channel);
        renderResults();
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
    if (state.sort === "score-asc") items.sort((a, b) => a.score - b.score);
    else if (state.sort === "title") items.sort((a, b) => a.title.localeCompare(b.title, "ru"));
    else items.sort((a, b) => b.score - a.score);
    return items;
  }

  function mediaPlaceholder(item) {
    const placeholder = el("div", "placeholder");
    placeholder.append(el("div", "placeholder-mark", ICON_BY_KIND[item.kind] || "▣"), el("span", "", "Нет изображения"));
    return placeholder;
  }

  async function saveRating(channel, item, rating, buttons) {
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
      showToast(`Сохранено: ${RATING_TEXT[rating]}`);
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
    if (item.image) {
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
    } else {
      media.append(mediaPlaceholder(item));
    }
    const badges = el("div", "badges");
    badges.append(el("span", "badge", item.type_label));
    if (item.group_label) badges.append(el("span", "badge group", item.group_label));
    const score = el("div", "score-badge");
    score.title = "Оценка ИИ: " + item.score + " из 100, уверенность " + item.confidence;
    score.append(el("b", "", String(item.score)), el("span", "", "из 100"));
    media.append(badges, score);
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

  function renderAll() {
    const channel = currentChannel();
    if (!channel) return;
    renderTabs();
    renderHero(channel);
    renderFilters(channel);
    renderResults();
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
    toastTimer = window.setTimeout(() => { toast.className = "toast"; }, 2600);
  }

  async function init() {
    try {
      const response = await fetch("/api/panel");
      if (!response.ok) throw new Error("Сервер вернул " + response.status);
      state.data = await response.json();
      if (!state.data.channels || !state.data.channels.length) throw new Error("Нет каналов");
      const wanted = decodeURIComponent(location.hash.replace(/^#/, ""));
      state.channelKey = state.data.channels.some((channel) => channel.key === wanted)
        ? wanted : state.data.channels[0].key;
      state.ratingFilter = state.channelKey === "my" ? "recommended" : "all";
      $("generatedAt").textContent = "Обновлено " + new Date(state.data.generated_at).toLocaleString("ru-RU", {
        day: "numeric", month: "long", hour: "2-digit", minute: "2-digit",
      });
      $("loadingState").hidden = true;
      $("sortSelect").value = state.sort;
      renderAll();
    } catch (error) {
      $("loadingState").hidden = true;
      $("errorState").hidden = false;
      $("errorState").textContent = "Не удалось загрузить панель: " + (error instanceof Error ? error.message : String(error));
    }
  }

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
    renderFilters(currentChannel());
    renderResults();
  });
  init();
})();
