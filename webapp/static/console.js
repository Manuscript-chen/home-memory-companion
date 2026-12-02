"use strict";
/* 家庭记忆库 · 本机只读控制台（T23）
   原生 JavaScript，无依赖、无构建；所有库内容用 textContent 写入，不拼 HTML。 */

(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const VIEWS = ["overview", "history", "cameras", "whitelist", "maintenance"];
  const ACTION = {
    placed: { label: "放下", cls: "ok", glyph: "放" },
    removed: { label: "拿走", cls: "bad", glyph: "拿" },
    occluded: { label: "被挡住", cls: "warn", glyph: "挡" },
    unseparated: { label: "尚未分开", cls: "warn", glyph: "未" },
    conflict: { label: "冲突", cls: "info", glyph: "冲" },
  };
  const SOURCE = { visual: "摄像头", user_speech: "口述" };
  const EVIDENCE_LABEL = {
    disabled: "照片未开启",
    not_stored: "该动作不存图",
    missing: "照片缺失",
    available: "证据图",
  };
  const WEEK = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
  const state = {
    view: "overview",
    overview: null,
    events: {
      items: [],
      total: 0,
      offset: 0,
      hasMore: false,
      loading: false,
      loaded: false,
      filters: { object_id: "", action: "", date: "" },
      limit: 30,
    },
    cameras: null,
    whitelist: null,
    evidenceEnabled: false,
    lightbox: { items: [], index: 0, trigger: null },
    toastTimer: 0,
  };

  // ---------- 基础工具 ----------
  function node(tag, className, text) {
    const item = document.createElement(tag);
    if (className) item.className = className;
    if (text !== undefined && text !== null) item.textContent = String(text);
    return item;
  }

  function clear(target) {
    if (target) target.replaceChildren();
  }

  function number(value) {
    return typeof value === "number" && Number.isFinite(value)
      ? value.toLocaleString("zh-CN")
      : "—";
  }

  function sizeText(bytes) {
    if (typeof bytes !== "number" || !Number.isFinite(bytes)) return "—";
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / 1024 / 1024).toFixed(2)} MB`;
  }

  function dateParts(ts) {
    const text = String(ts || "");
    const match = text.match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/);
    if (!match) return null;
    return {
      year: match[1],
      month: match[2],
      day: match[3],
      hour: match[4] || "",
      minute: match[5] || "",
      dayKey: `${match[1]}-${match[2]}-${match[3]}`,
    };
  }

  function dayLabel(ts) {
    const parts = dateParts(ts);
    return parts ? `${parts.month} 月 ${parts.day} 日` : "日期未知";
  }

  function weekday(ts) {
    const parts = dateParts(ts);
    if (!parts) return "";
    const date = new Date(Number(parts.year), Number(parts.month) - 1, Number(parts.day));
    return Number.isNaN(date.getTime()) ? "" : WEEK[date.getDay()];
  }

  function timeText(ts) {
    const parts = dateParts(ts);
    if (!parts) return "—";
    return parts.hour ? `${parts.hour}:${parts.minute}` : "—";
  }

  function shortTime(ts) {
    const parts = dateParts(ts);
    if (!parts) return "—";
    return parts.hour ? `${parts.month}-${parts.day} ${parts.hour}:${parts.minute}` : `${parts.month}-${parts.day}`;
  }

  function confidenceText(value) {
    return typeof value === "number" && Number.isFinite(value) ? value.toFixed(2) : "—";
  }

  function badge(text, cls) {
    return node("span", `badge ${cls || "plain"}`, text);
  }

  function actionBadge(action) {
    const meta = ACTION[action];
    return meta ? badge(meta.label, meta.cls) : badge(action || "未知", "plain");
  }

  function sourceBadge(source) {
    return badge(SOURCE[source] || source || "未知", source === "user_speech" ? "info" : "plain");
  }

  function statusBadge(status) {
    const map = {
      placeholder: ["占位 · 未配置", "warn"],
      offline: ["离线 · 配置不可用", "bad"],
      ready: ["就绪 · 未验证在线", "ok"],
    };
    const pair = map[status] || ["未知状态", "plain"];
    return badge(pair[0], pair[1]);
  }

  function emptyState(title, detail) {
    const wrap = node("div", "empty-state");
    wrap.append(node("strong", "", title));
    if (detail) wrap.append(node("p", "", detail));
    return wrap;
  }

  function toast(message) {
    const box = $("#toast");
    if (!box) return;
    box.textContent = message;
    box.hidden = false;
    window.clearTimeout(state.toastTimer);
    state.toastTimer = window.setTimeout(() => {
      box.hidden = true;
    }, 4200);
  }

  async function api(path) {
    const response = await fetch(path, {
      headers: { Accept: "application/json" },
      cache: "no-store",
      credentials: "same-origin",
    });
    let payload = null;
    try {
      payload = await response.json();
    } catch (error) {
      payload = null;
    }
    if (!response.ok) {
      const message = payload && payload.error && payload.error.message
        ? payload.error.message
        : `请求失败（HTTP ${response.status}）`;
      throw new Error(message);
    }
    return payload;
  }

  // ---------- 动画 ----------
  function animateNumber(target, value) {
    if (typeof value !== "number" || !Number.isFinite(value)) {
      target.textContent = "—";
      return;
    }
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      target.textContent = number(value);
      return;
    }
    const started = performance.now();
    const duration = Math.min(820, 260 + value * 8);
    function tick(now) {
      const progress = Math.min(1, (now - started) / duration);
      const eased = 1 - Math.pow(1 - progress, 3);
      target.textContent = number(Math.round(value * eased));
      if (progress < 1) window.requestAnimationFrame(tick);
    }
    window.requestAnimationFrame(tick);
  }

  // ---------- 证据缩略图 / 大图 ----------
  function evidenceThumb(event, large) {
    if (event && event.evidence_url) {
      const button = node("button", "thumb");
      button.type = "button";
      button.title = `查看证据图：${event.evidence_name || ""}`;
      const image = node("img");
      image.src = event.evidence_url;
      image.alt = `证据照片 ${event.evidence_name || ""}`;
      image.loading = "lazy";
      image.addEventListener("error", () => {
        button.replaceChildren(node("span", "", "读取失败"));
        button.classList.add("empty");
      });
      button.append(image);
      button.addEventListener("click", () => openLightbox(event, large ? large : null));
      return button;
    }
    const fallback = node("span", "thumb empty", EVIDENCE_LABEL[event.evidence_state] || "无图");
    fallback.title = event.evidence_state === "disabled"
      ? "照片默认不显示；加 --evidence 启动后可看"
      : EVIDENCE_LABEL[event.evidence_state] || "没有证据照片";
    return fallback;
  }

  function evidenceItems(events) {
    return (events || [])
      .filter((event) => event.evidence_url)
      .map((event) => ({
        url: event.evidence_url,
        caption: `${event.object_id || "未知物品"} · ${(ACTION[event.action] || {}).label || event.action || ""} · ${event.ts || ""}${event.slot_id ? " · " + event.slot_id : ""}`,
      }));
  }

  function openLightbox(event, list) {
    const items = list && list.length ? list : evidenceItems(state.events.items);
    const found = items.findIndex((item) => item.url === event.evidence_url);
    state.lightbox.items = items;
    state.lightbox.index = found >= 0 ? found : 0;
    state.lightbox.trigger = document.activeElement;
    renderLightbox();
    const box = $("#lightbox");
    box.hidden = false;
    document.body.style.overflow = "hidden";
    const close = $("[data-close]", box);
    if (close) close.focus();
  }

  function renderLightbox() {
    const box = $("#lightbox");
    const item = state.lightbox.items[state.lightbox.index];
    if (!box || !item) return;
    const image = $("#lightbox-image");
    image.src = item.url;
    image.alt = item.caption;
    image.classList.remove("zoomed");
    $("#lightbox-caption").textContent = item.caption;
    const zoom = $("[data-zoom]", box);
    if (zoom) zoom.textContent = "放大";
    const counter = $("#lightbox-caption");
    if (counter && state.lightbox.items.length > 1) {
      counter.textContent = `${item.caption} · ${state.lightbox.index + 1}/${state.lightbox.items.length}`;
    }
  }

  function closeLightbox() {
    const box = $("#lightbox");
    if (!box || box.hidden) return;
    box.hidden = true;
    const image = $("#lightbox-image");
    if (image) {
      image.src = "";
      image.classList.remove("zoomed");
    }
    document.body.style.overflow = "";
    if (state.lightbox.trigger && typeof state.lightbox.trigger.focus === "function") {
      state.lightbox.trigger.focus();
    }
    state.lightbox.trigger = null;
  }

  function stepLightbox(delta) {
    if (state.lightbox.items.length < 2) return;
    state.lightbox.index =
      (state.lightbox.index + delta + state.lightbox.items.length) % state.lightbox.items.length;
    renderLightbox();
  }

  // ---------- 概览 ----------
  function renderOverview(data) {
    state.overview = data;
    state.evidenceEnabled = Boolean(data.evidence_enabled);
    renderHeroMeta(data);
    renderStats(data);
    renderCategories(data);
    renderStates(data.states || []);
    renderFeed(data.recent_events || []);
    renderHealth(data);
    renderActivity(data.activity || []);
    const foot = $("#foot-time");
    if (foot) foot.textContent = `生成于 ${data.generated_at || "—"}（Asia/Shanghai）`;
  }

  function renderHeroMeta(data) {
    const wrap = $("#hero-meta");
    if (!wrap) return;
    clear(wrap);
    const db = data.db || {};
    const chips = [
      ["库", db.path || "—"],
      ["大小", sizeText(db.size_bytes)],
      ["SQLite", db.sqlite_version || "—"],
      ["结构", data.schema_version || "—"],
    ];
    chips.forEach(([label, value]) => {
      const chip = node("span", "meta-chip");
      chip.append(node("strong", "", `${label} · `), document.createTextNode(value));
      if (label === "库") chip.title = value;
      wrap.append(chip);
    });
  }

  function renderStats(data) {
    const wrap = $("#hero-stats");
    if (!wrap) return;
    const counts = data.counts || {};
    const defs = [
      ["当前状态", counts.states, "条 object_states"],
      ["事件", counts.events, "条视觉与口述"],
      ["位置", counts.positions, "表 36 记录"],
      ["待梳理用药", counts.medications_due, "按下次复核日期"],
    ];
    clear(wrap);
    defs.forEach(([label, value, hint], index) => {
      const card = node("div", "stat");
      card.style.setProperty("--i", index);
      card.append(node("span", "stat-label", label));
      const strong = node("strong", "", "—");
      card.append(strong);
      card.append(node("small", "", hint));
      wrap.append(card);
      animateNumber(strong, value);
    });
  }

  function renderCategories(data) {
    const wrap = $("#category-grid");
    if (!wrap) return;
    clear(wrap);
    const glyphs = { objects: "物", positions: "位", medications: "药", open_close: "开", deletions: "删", vectors: "向", events: "事" };
    (data.categories || []).forEach((category, index) => {
      const isEvent = category.key === "objects" || category.key === "events";
      const element = node(isEvent ? "a" : "a", "cat-card");
      element.dataset.key = category.key;
      element.style.setProperty("--i", index);
      const links = {
        objects: "#history",
        events: "#history",
        positions: "/positions",
        medications: "/medications",
        open_close: "/open-close",
        deletions: "/deletions",
        vectors: "/vectors",
      };
      element.href = links[category.key] || "#history";
      if (isEvent) element.dataset.goto = "history";
      element.append(node("div", "cat-icon", glyphs[category.key] || "记"));
      const body = node("div", "cat-body");
      body.append(node("span", "cat-label", category.label || category.key));
      body.append(node("span", "cat-value", number(category.count)));
      body.append(node("span", "cat-hint", `${category.hint || ""}${category.unit ? " · " + category.unit : ""}`));
      element.append(body);
      wrap.append(element);
    });
  }

  function renderStates(states) {
    const body = $("#states-body");
    const note = $("#states-note");
    if (!body) return;
    clear(body);
    if (note) note.textContent = states.length ? `${states.length} 条` : "暂无记录";
    if (!states.length) {
      const row = node("tr");
      const cell = node("td", "muted", "暂无记录：object_states 还没有行，或当前库尚未建该表。");
      cell.colSpan = 11;
      row.append(cell);
      body.append(row);
      return;
    }
    states.forEach((stateRow) => {
      const row = node("tr");
      row.append(node("td", "", stateRow.object_id || "—"));
      row.append(node("td", "mono", stateRow.instance_id == null ? "—" : stateRow.instance_id));
      row.append(node("td", "mono", stateRow.slot_id_visual || "—"));
      const actionCell = node("td");
      actionCell.append(actionBadge(stateRow.action_visual));
      row.append(actionCell);
      row.append(node("td", "mono", stateRow.ts_visual || "—"));
      row.append(node("td", "mono", confidenceText(stateRow.confidence_visual)));
      const evidenceCell = node("td", "evidence-cell");
      if (stateRow.evidence_path) {
        const name = String(stateRow.evidence_path).split(/[\\/]/).pop() || "证据文件";
        const file = node("span", "evidence-file", name);
        file.title = stateRow.evidence_path;
        evidenceCell.append(file);
      } else {
        evidenceCell.append(node("span", "muted", "—"));
      }
      row.append(evidenceCell);
      const speechActionCell = node("td", "speech");
      if (stateRow.action_speech) {
        speechActionCell.append(actionBadge(stateRow.action_speech));
      } else {
        speechActionCell.append(node("span", "muted", "—"));
      }
      row.append(speechActionCell);
      row.append(node("td", "mono speech", stateRow.ts_speech || "—"));
      const utteranceCell = node("td", "speech utterance");
      if (stateRow.utterance) {
        utteranceCell.textContent = String(stateRow.utterance);
        utteranceCell.title = String(stateRow.utterance);
      } else {
        utteranceCell.append(node("span", "muted", "—"));
      }
      row.append(utteranceCell);
      const fine = stateRow.fine_location_text
        ? `${stateRow.fine_location_text}${stateRow.fine_location_confirmed_by ? " · " + stateRow.fine_location_confirmed_by : ""}`
        : "未确认";
      row.append(node("td", "fine", fine));
      body.append(row);
    });
  }

  function renderFeed(events) {
    const feed = $("#recent-feed");
    if (!feed) return;
    clear(feed);
    if (!events.length) {
      feed.append(emptyState("暂无事件", "events 表为空，或当前库还是空的。"));
      return;
    }
    events.forEach((event, index) => {
      const row = node("div", "feed-row");
      row.style.setProperty("--i", index);
      const meta = ACTION[event.action] || { glyph: "记", cls: "" };
      row.append(node("div", `event-glyph ${meta.cls}`, meta.glyph));
      const main = node("div", "feed-main");
      const title = node("div", "feed-title");
      title.append(node("strong", "", event.object_id || "未知物品"));
      if (event.instance_id != null) title.append(node("span", "mono", `分记 #${event.instance_id}`));
      title.append(actionBadge(event.action));
      title.append(sourceBadge(event.source));
      main.append(title);
      main.append(node("div", "feed-sub", `${shortTime(event.ts)} · ${event.slot_id || "位置未知"} · 置信 ${confidenceText(event.confidence)} · ${event.cam_id || "无摄像头"}`));
      row.append(main);
      const side = node("div", "feed-side");
      side.append(evidenceThumb(event, evidenceItems(events)));
      row.append(side);
      feed.append(row);
    });
  }

  function renderHealth(data) {
    const notes = (data.health && data.health.notes) || [];
    const badgeWrap = $("#health-badge");
    if (badgeWrap) {
      clear(badgeWrap);
      const ok = data.health && data.health.status === "ok";
      badgeWrap.className = `chip ${ok ? "ok" : ""}`;
      badgeWrap.textContent = ok ? "未发现结构问题" : "需要留意";
    }
    const wrap = $("#health-notes");
    if (!wrap) return;
    clear(wrap);
    if (!notes.length) {
      const item = node("div", "health-note ok", "未发现需要提示的结构问题。");
      wrap.append(item);
      return;
    }
    notes.forEach((text) => wrap.append(node("div", "health-note", text)));
  }

  function renderActivity(activity) {
    const wrap = $("#activity-chart");
    const total = $("#activity-total");
    if (!wrap) return;
    clear(wrap);
    const sum = activity.reduce((acc, item) => acc + (Number(item.count) || 0), 0);
    if (total) total.textContent = activity.length ? `${activity.length} 天 · ${sum} 条` : "—";
    if (!activity.length) {
      wrap.append(node("div", "activity-empty", "暂无事件日期"));
      return;
    }
    const max = Math.max(...activity.map((item) => Number(item.count) || 0), 1);
    activity.forEach((item) => {
      const bar = node("div", "activity-bar");
      bar.title = `${item.day}：${item.count} 条`;
      const inner = node("i");
      inner.style.height = `${Math.max(4, Math.round((Number(item.count) / max) * 52))}px`;
      bar.append(inner);
      bar.append(node("small", "", String(item.day || "").slice(5)));
      wrap.append(bar);
    });
  }

  // ---------- 历史 ----------
  function renderTimeline(events) {
    const wrap = $("#timeline");
    if (!wrap) return;
    clear(wrap);
    if (!events.length) {
      wrap.append(emptyState("没有符合条件的事件", "可以清空筛选，或换一个日期/动作再试。"));
      return;
    }
    const groups = new Map();
    events.forEach((event) => {
      const key = (dateParts(event.ts) || {}).dayKey || "日期未知";
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(event);
    });
    let index = 0;
    groups.forEach((items) => {
      const group = node("div", "day-group");
      const rail = node("div", "day-rail");
      rail.append(node("strong", "", dayLabel(items[0].ts)));
      rail.append(node("span", "", `${weekday(items[0].ts)} · ${items.length} 条`));
      group.append(rail);
      const list = node("div", "day-events");
      const listEvidence = evidenceItems(items);
      items.forEach((event) => {
        const card = node("div", "event-card");
        card.style.setProperty("--i", index++);
        card.append(node("div", "time", timeText(event.ts)));
        const main = node("div", "event-main");
        const title = node("div", "event-title");
        title.append(node("strong", "", event.object_id || "未知物品"));
        if (event.instance_id != null) title.append(node("span", "badge accent", `分记 #${event.instance_id}`));
        title.append(actionBadge(event.action));
        title.append(sourceBadge(event.source));
        main.append(title);
        const meta = node("div", "event-meta");
        meta.append(node("span", "", event.ts || "—"));
        meta.append(node("span", "", `位置 ${event.slot_id || "—"}`));
        meta.append(node("span", "", `摄像头 ${event.cam_id || "—"}`));
        meta.append(node("span", "", `置信 ${confidenceText(event.confidence)}`));
        if (event.evidence_name) meta.append(node("code", "", event.evidence_name));
        main.append(meta);
        card.append(main);
        const side = node("div", "event-evidence");
        side.append(evidenceThumb(event, listEvidence));
        if (event.evidence_url) side.append(node("small", "", "点击查看证据图"));
        card.append(side);
        list.append(card);
      });
      group.append(list);
      wrap.append(group);
    });
  }

  async function loadEvents(reset) {
    if (state.events.loading) return;
    state.events.loading = true;
    const status = $("#history-status");
    if (reset) {
      state.events.offset = 0;
      state.events.items = [];
      if (status) status.textContent = "正在读取事件…";
    }
    const filters = state.events.filters;
    const query = new URLSearchParams();
    if (filters.object_id) query.set("object_id", filters.object_id);
    if (filters.action) query.set("action", filters.action);
    if (filters.date) query.set("date", filters.date);
    query.set("limit", String(state.events.limit));
    query.set("offset", String(state.events.offset));
    try {
      const data = await api(`/api/events?${query.toString()}`);
      state.evidenceEnabled = Boolean(data.evidence_enabled);
      if (reset) state.events.items = data.items || [];
      else state.events.items = state.events.items.concat(data.items || []);
      state.events.total = Number(data.total) || 0;
      state.events.offset = (Number(data.offset) || 0) + (data.items || []).length;
      state.events.hasMore = Boolean(data.has_more);
      state.events.loaded = true;
      renderTimeline(state.events.items);
      if (status) {
        status.textContent = `共 ${number(state.events.total)} 条 · 当前显示 ${number(state.events.items.length)} 条${data.note ? " · " + data.note : ""} · ${state.evidenceEnabled ? "证据图已开启" : "照片默认不显示"}`;
      }
      const more = $("#load-more");
      if (more) more.hidden = !state.events.hasMore;
    } catch (error) {
      if (status) status.textContent = `读取失败：${error.message}`;
      toast(`事件读取失败：${error.message}`);
    } finally {
      state.events.loading = false;
    }
  }

  function syncFiltersFromForm() {
    const form = $("#event-filters");
    if (!form) return;
    const data = new FormData(form);
    state.events.filters = {
      object_id: String(data.get("object_id") || "").trim(),
      action: String(data.get("action") || "").trim(),
      date: String(data.get("date") || "").trim(),
    };
  }

  // ---------- 摄像头 ----------
  function renderCameras(payload) {
    state.cameras = payload;
    const wrap = $("#camera-grid");
    if (!wrap) return;
    clear(wrap);
    (payload.cameras || []).forEach((camera) => {
      const card = node("div", "camera-card");
      card.dataset.cameraId = camera.id;
      card.append(cameraPreview(camera));
      const body = node("div", "camera-body");
      const title = node("div", "camera-title");
      title.append(node("h3", "", camera.area_name || camera.id));
      title.append(node("code", "", camera.id));
      body.append(title);
      body.append(node("p", "camera-detail", camera.status_detail || ""));
      const specs = node("dl", "camera-specs");
      [
        ["槽位", camera.slot_id || "—"],
        ["分辨率", camera.resolution || "—"],
        ["帧率", camera.fps == null ? "—" : `${camera.fps} fps`],
        ["距离", camera.distance_label || "—"],
        ["检测", (camera.objects || []).join("、") || "—"],
        ["RTSP", camera.rtsp && camera.rtsp.masked ? camera.rtsp.masked : "未配置"],
      ].forEach(([key, value]) => {
        const row = node("div");
        row.append(node("dt", "", key));
        row.append(node("dd", "", value));
        specs.append(row);
      });
      body.append(specs);
      const actions = node("div", "camera-actions");
      if (camera.snapshot_available) {
        const button = node("button", "ghost-button", "抓一帧试试");
        button.type = "button";
        button.addEventListener("click", () => grabSnapshot(camera.id, button, actions));
        actions.append(button);
      } else {
        actions.append(node("span", "status-text", "未配置真实账号 / 未接线，不能抓帧，也不显示假画面。"));
      }
      actions.append(node("span", "status-text", camera.online_note || "未探测；ready 不等于在线。"));
      body.append(actions);
      if (camera.trigger_image) {
        const trigger = node("div", "trigger-row");
        trigger.append(evidenceThumb(camera.trigger_image, evidenceItems([camera.trigger_image])));
        trigger.append(node("span", "", `最近触发图：${camera.trigger_image.evidence_name || ""}`));
        body.append(trigger);
      }
      const events = node("div", "camera-events");
      events.append(node("h4", "", "最近事件"));
      if (!camera.recent_events || !camera.recent_events.length) {
        events.append(node("p", "muted", "暂无记录"));
      } else {
        camera.recent_events.forEach((event) => {
          const row = node("div", "camera-event");
          row.append(node("span", "", `${event.object_id || "未知"} · ${(ACTION[event.action] || {}).label || event.action || ""}`));
          row.append(node("time", "", shortTime(event.ts)));
          events.append(row);
        });
      }
      body.append(events);
      card.append(body);
      wrap.append(card);
    });
    if (!(payload.cameras || []).length) {
      wrap.append(emptyState("没有摄像头配置", "config/sites.yaml 里没有 cameras 列表。"));
    }
  }

  function cameraPreview(camera) {
    const preview = node("div", "camera-preview");
    preview.append(node("span", "preview-corner", camera.id || "CAM"));
    preview.append(node("span", "preview-time", "RTSP · snapshot"));
    const label = node("span", "preview-label", camera.status === "placeholder" ? "未配置真实画面" : camera.status === "offline" ? "配置不可用" : "尚未抓帧");
    preview.append(label);
    const status = node("span", "camera-status");
    status.append(statusBadge(camera.status));
    preview.append(status);
    return preview;
  }

  async function grabSnapshot(cameraId, button, actions) {
    if (!button || button.disabled) return;
    button.disabled = true;
    const original = button.textContent;
    button.textContent = "抓帧中…";
    const statusText = $(".status-text", actions);
    try {
      const response = await fetch(`/api/cameras/${encodeURIComponent(cameraId)}/snapshot`, {
        cache: "no-store",
        credentials: "same-origin",
      });
      let message = "";
      if (!response.ok) {
        try {
          const payload = await response.json();
          message = payload && payload.error && payload.error.message ? payload.error.message : "";
        } catch (error) {
          message = "";
        }
        throw new Error(message || `抓帧失败（HTTP ${response.status}）`);
      }
      const blob = await response.blob();
      if (!blob.type.startsWith("image/")) throw new Error("返回内容不是图片，已拒绝显示。");
      const url = URL.createObjectURL(blob);
      const card = button.closest(".camera-card");
      const preview = card ? $(".camera-preview", card) : null;
      if (preview) {
        const oldImage = $("img", preview);
        if (oldImage) {
          URL.revokeObjectURL(oldImage.src);
          oldImage.remove();
        }
        const image = node("img");
        image.src = url;
        image.alt = `${cameraId} 抓帧`;
        preview.append(image);
        const label = $(".preview-label", preview);
        if (label) label.hidden = true;
      }
      if (statusText) statusText.textContent = `已抓取一帧；只证明这次连接可读，不代表持续在线。`;
      toast("已抓取一帧（不写入库，不保存文件）。");
    } catch (error) {
      if (statusText) statusText.textContent = `抓帧失败：${error.message}`;
      toast(`抓帧失败：${error.message}`);
    } finally {
      button.disabled = false;
      button.textContent = original;
    }
  }

  async function loadCameras() {
    const wrap = $("#camera-grid");
    if (wrap) {
      clear(wrap);
      wrap.append(node("div", "empty-state", "正在读取摄像头配置…"));
    }
    try {
      const payload = await api("/api/cameras");
      renderCameras(payload);
    } catch (error) {
      if (wrap) {
        clear(wrap);
        wrap.append(emptyState("摄像头读取失败", error.message));
      }
      toast(`摄像头读取失败：${error.message}`);
    }
  }

  // ---------- 白名单 ----------
  function renderWhitelist(payload) {
    state.whitelist = payload;
    const wrap = $("#whitelist-cameras");
    if (!wrap) return;
    clear(wrap);
    (payload.cameras || []).forEach((camera) => {
      const card = node("section", "whitelist-card");
      const header = node("header");
      const heading = node("div");
      heading.append(node("h3", "", camera.area_name || camera.id));
      heading.append(node("code", "", `${camera.id} · ${camera.slot_id || "—"}`));
      header.append(heading);
      header.append(statusBadge(camera.status));
      card.append(header);
      const objects = node("div");
      if (!camera.objects || !camera.objects.length) {
        objects.append(node("p", "panel-note", "该路没有配置检测物品。"));
      } else {
        camera.objects.forEach((object) => {
          const chip = node("div", "object-chip");
          const left = node("div");
          left.append(node("strong", "", object.canonical_name || object.id));
          const aliases = (object.aliases || []).length ? `别名：${object.aliases.join("、")}` : (object.known ? "无别名" : "词表里没有这项");
          left.append(node("div", "aliases", aliases));
          chip.append(left);
          chip.append(node("code", "", object.id));
          objects.append(chip);
        });
      }
      card.append(objects);
      wrap.append(card);
    });
    const vocab = $("#vocab-list");
    if (vocab) {
      clear(vocab);
      const objects = payload.vocab_objects || [];
      if (!objects.length) {
        vocab.append(emptyState("词表为空", "config/vocab.yaml 未加载或没有 objects。"));
      } else {
        objects.forEach((object) => {
          const row = node("div", "vocab-row");
          row.append(node("strong", "", object.canonical_name || object.id));
          row.append(node("span", "alias", (object.aliases || []).join("、") || "无别名"));
          row.append(node("code", "", object.id));
          vocab.append(row);
        });
      }
    }
    const vocabCount = $("#vocab-count");
    if (vocabCount) vocabCount.textContent = `${(payload.vocab_objects || []).length} 项`;
    const tables = $("#viewer-tables");
    if (tables) {
      clear(tables);
      (payload.viewer_tables || []).forEach((name) => tables.append(node("code", "", name)));
    }
    const config = payload.config || {};
    if (config.error) toast(`配置读取提示：${config.error}`);
  }

  async function loadWhitelist() {
    try {
      renderWhitelist(await api("/api/whitelist"));
    } catch (error) {
      toast(`白名单读取失败：${error.message}`);
    }
  }

  // ---------- 视图切换 ----------
  function setView(name, updateHash = true) {
    const target = VIEWS.includes(name) ? name : "overview";
    state.view = target;
    $$(".tab").forEach((tab) => {
      const active = tab.dataset.view === target;
      tab.classList.toggle("is-active", active);
      if (active) tab.setAttribute("aria-current", "page");
      else tab.removeAttribute("aria-current");
    });
    $$("[data-view-panel]").forEach((panel) => {
      const active = panel.dataset.viewPanel === target;
      panel.hidden = !active;
      panel.classList.toggle("is-active", active);
    });
    if (updateHash && window.location.hash !== `#${target}`) {
      window.history.replaceState(null, "", `#${target}`);
    }
    window.scrollTo({ top: 0, behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    if (target === "overview") loadOverview();
    if (target === "history" && !state.events.loaded) loadEvents(true);
    if (target === "history" && state.events.loaded && !state.events.items.length) loadEvents(true);
    if (target === "cameras") loadCameras();
    if (target === "whitelist") loadWhitelist();
  }

  async function loadOverview() {
    try {
      renderOverview(await api("/api/overview"));
    } catch (error) {
      toast(`概览读取失败：${error.message}`);
      const meta = $("#hero-meta");
      if (meta) {
        clear(meta);
        meta.append(node("span", "meta-chip", `读取失败：${error.message}`));
      }
    }
  }

  // ---------- 主题 ----------
  function applyTheme(theme) {
    const next = theme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    const label = $(".theme-label");
    if (label) label.textContent = next === "dark" ? "浅色" : "深色";
    const button = $("#theme-toggle");
    if (button) button.setAttribute("aria-label", next === "dark" ? "切换为浅色" : "切换为深色");
    try {
      window.localStorage.setItem("hm-theme", next);
    } catch (error) {
      /* 隐私模式下忽略 */
    }
  }

  function initTheme() {
    let stored = "";
    try {
      stored = window.localStorage.getItem("hm-theme") || "";
    } catch (error) {
      stored = "";
    }
    /* 默认纸色/墨色；深色只由用户手动切换，保持交付截图与设计一致。 */
    if (stored !== "dark" && stored !== "light") stored = "light";
    applyTheme(stored);
    const button = $("#theme-toggle");
    if (button) {
      button.addEventListener("click", () => {
        applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
      });
    }
  }

  // ---------- 事件绑定 ----------
  function bind() {
    document.addEventListener("click", (event) => {
      const tab = event.target.closest(".tab[data-view]");
      if (tab) {
        setView(tab.dataset.view);
        return;
      }
      const goto = event.target.closest("[data-goto]");
      if (goto) {
        event.preventDefault();
        setView(goto.dataset.goto);
        return;
      }
      if (!event.target.closest(".legacy-menu")) {
        $$(".legacy-menu[open]").forEach((menu) => menu.removeAttribute("open"));
      }
    });

    const form = $("#event-filters");
    if (form) {
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        syncFiltersFromForm();
        loadEvents(true);
      });
      form.addEventListener("reset", () => {
        window.setTimeout(() => {
          syncFiltersFromForm();
          loadEvents(true);
        }, 0);
      });
    }
    const more = $("#load-more");
    if (more) {
      more.addEventListener("click", () => loadEvents(false));
    }
    const box = $("#lightbox");
    if (box) {
      box.addEventListener("click", (event) => {
        if (event.target.closest("[data-close]")) closeLightbox();
        else if (event.target.closest("[data-prev]")) stepLightbox(-1);
        else if (event.target.closest("[data-next]")) stepLightbox(1);
        else if (event.target.closest("[data-zoom]")) {
          const image = $("#lightbox-image");
          const zoomed = image.classList.toggle("zoomed");
          const zoom = $("[data-zoom]", box);
          if (zoom) zoom.textContent = zoomed ? "还原" : "放大";
        }
      });
      $("#lightbox-image").addEventListener("click", () => {
        const image = $("#lightbox-image");
        const zoomed = image.classList.toggle("zoomed");
        const zoom = $("[data-zoom]", box);
        if (zoom) zoom.textContent = zoomed ? "还原" : "放大";
      });
    }
    document.addEventListener("keydown", (event) => {
      if (!box || box.hidden) return;
      if (event.key === "Escape") {
        event.preventDefault();
        closeLightbox();
      } else if (event.key === "ArrowLeft") {
        event.preventDefault();
        stepLightbox(-1);
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        stepLightbox(1);
      }
    });
    window.addEventListener("hashchange", () => {
      const name = window.location.hash.replace(/^#/, "");
      if (VIEWS.includes(name) && name !== state.view) setView(name, false);
    });
  }

  function init() {
    initTheme();
    bind();
    const initial = window.location.hash.replace(/^#/, "");
    setView(VIEWS.includes(initial) ? initial : "overview", false);
  }

  init();
})();