(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const MOBILE_KEY_STORAGE = "bilisong_mobile_key";
  const pageParams = new URLSearchParams(window.location.search);
  let mobileKey = "";
  try {
    mobileKey = pageParams.get("key") || localStorage.getItem(MOBILE_KEY_STORAGE) || "";
    if (pageParams.get("key")) {
      localStorage.setItem(MOBILE_KEY_STORAGE, pageParams.get("key"));
      pageParams.delete("key");
      const rest = pageParams.toString();
      window.history.replaceState(null, "", window.location.pathname + (rest ? "?" + rest : "") + window.location.hash);
    }
  } catch (err) {
    mobileKey = pageParams.get("key") || mobileKey;
  }
  const isLocalHost = ["127.0.0.1", "localhost", "::1", "[::1]", ""].includes(window.location.hostname);
  const isStandaloneApp = /BiliSongAndroid\//.test(navigator.userAgent);

  const state = {
    mode: "smart",
    busy: false,
    jobId: null,
    jobToken: 0,
    jobTimer: null,
    jobWatchdog: null,
    result: null,
    source: null,
    songs: [],
    activeTab: "recognize",
    platform: "netease",
    account: { logged_in: false, user_id: null, nickname: null, avatar: "" },
    accounts: {
      netease: { logged_in: false, user_id: null, nickname: null, avatar: "" },
      qq: { logged_in: false, user_id: null, nickname: null, avatar: "" },
      kugou: { logged_in: false, user_id: null, nickname: null, avatar: "" },
    },
    qr: { token: 0, timer: null },
    afterLogin: null,
    pendingSaveMode: null,
    saveMode: "selection",
    saveEntries: [],
    allSaveEntries: [],
    playlists: [],
    playlistsLoading: false,
    playlistSeq: 0,
    playlistSelected: "",
    saving: false,
    saveSeq: 0,
    searchIndex: null,
    searchResults: [],
    searchSeq: 0,
    parseSeq: 0,
    openHistorySeq: 0,
    historyListSeq: 0,
    loginSeq: 0,
    historyLoaded: false,
    historyPlatform: "all",
    mobileUrl: "",
    ready: false,
  };

  const MODE_HINTS = {
    smart: "智能模式：优先解析歌单文字并匹配所选平台；没有文字歌单、或歌单文字在所选平台都匹配不到候选时，会自动改用音频识别兜底，长视频会自动加密。",
    text: "文字歌单：只从简介、置顶评论、热评、分P标题里解析歌单；找不到会提示，不下载音频。",
    audio: "音频识别：按所选扫描强度和识别策略识别视频音频，短/中视频最多 6/12/18 段，长视频会自动加密。适合简介和评论里没有歌单的视频。",
  };

  const STAGE_LABELS = {
    queued: "排队中",
    fetching: "读取视频",
    parsing: "解析歌单",
    recognizing: "音频识别",
    matching: "匹配歌曲",
    fetching_video: "读取视频",
    done: "完成",
    cancelled: "已取消",
    error: "识别失败",
  };

  const PLATFORMS = {
    netease: {
      name: "网易云音乐",
      short: "网易云",
      qrHint: "使用网易云音乐 App 扫码登录",
      cookie: true,
      coverNote: "新歌单会优先按 B 站视频封面设置封面（失败不影响创建）。",
    },
    qq: {
      name: "QQ 音乐",
      short: "QQ 音乐",
      qrHint: "请使用手机 QQ 扫码登录 QQ 音乐",
      cookie: false,
      coverNote: "QQ 音乐歌单暂不支持由本工具设置封面，创建后可在 QQ 音乐里修改。",
    },
    kugou: {
      name: "酷狗概念版",
      short: "酷狗概念版",
      qrHint: "请使用酷狗概念版 App 扫码登录",
      cookie: false,
      coverNote: "酷狗概念版歌单暂不支持由本工具设置封面，创建后可在 App 里修改。",
    },
  };

  function platformInfo(name = state.platform) {
    return PLATFORMS[name] || PLATFORMS.netease;
  }

  function selectedPlatforms() {
    return Array.from(document.querySelectorAll("[data-match-platform]:checked"))
      .map((input) => input.dataset.matchPlatform)
      .filter((platform) => !!PLATFORMS[platform]);
  }

  // -------------------------------------------------------------------------
  // 基础工具
  // -------------------------------------------------------------------------
  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[ch]));
  }

  function trimText(value, max = 60) {
    const text = String(value ?? "");
    return text.length > max ? text.slice(0, max - 1) + "…" : text;
  }

  function fmtDuration(seconds) {
    const s = Number(seconds) || 0;
    if (s <= 0) return "";
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const sec = Math.floor(s % 60);
    if (h > 0) return `${h} 小时 ${m} 分`;
    if (m > 0) return `${m} 分 ${sec} 秒`;
    return `${sec} 秒`;
  }

  function formatWhen(value) {
    if (!value) return "";
    const text = String(value);
    return text.length >= 16 ? text.slice(5, 16) : text;
  }

  function emptyState(icon, title, text, action = "") {
    return `<div class="empty-state"><div class="big">${icon}</div><b>${esc(title)}</b><p>${esc(text)}</p>${action ? `<div class="empty-action">${action}</div>` : ""}</div>`;
  }

  function showToast(message, isError = false) {
    const toast = $("toast");
    toast.textContent = message;
    toast.classList.toggle("error", !!isError);
    toast.classList.add("show");
    clearTimeout(showToast.timer);
    showToast.timer = setTimeout(() => toast.classList.remove("show"), 3200);
  }

  function isTouchDevice() {
    return window.matchMedia("(pointer: coarse)").matches ||
      /Mobi|Android|iPhone|iPad|iPod|HarmonyOS/i.test(navigator.userAgent);
  }

  function showAuthWall(message) {
    if (document.getElementById("authWall")) return;
    const wall = document.createElement("div");
    wall.id = "authWall";
    wall.className = "auth-wall";
    const note = isStandaloneApp
      ? "这是独立版 App，不需要电脑配对。请退出并重新打开应用；若仍异常，可在系统设置中清除应用数据后重试。"
      : "请让电脑上的「B站听歌收藏助手」保持打开，再在电脑端右上角打开「下载手机版」→「用手机浏览器打开电脑版」获取新链接。";
    wall.innerHTML = `<div class="auth-card"><div class="logo">♪</div><h2>${isStandaloneApp ? "本地服务需要刷新" : "手机访问链接已失效"}</h2><p>${esc(message || "手机访问码无效或已过期")}</p><p class="auth-note">${note}</p></div>`;
    document.body.appendChild(wall);
    document.body.classList.add("modal-open");
  }

  async function api(path, { method = "GET", body = null } = {}) {
    const controller = new AbortController();
    const timeoutMs = 45000;
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    const options = { method, headers: {}, signal: controller.signal };
    if (mobileKey) options.headers["X-BiliSong-Key"] = mobileKey;
    if (body !== null) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(path, options);
    } catch (err) {
      if (err && err.name === "AbortError") {
        throw new Error(`请求超时（超过 ${Math.round(timeoutMs / 1000)} 秒），请稍后重试`);
      }
      throw new Error(isStandaloneApp
        ? "无法连接到 App 本地服务，请稍候重试或重新打开应用"
        : isLocalHost
        ? "无法连接到本地服务，请确认 B站听歌收藏助手 仍在运行"
        : "无法连接到电脑端服务，请确认电脑上的 B站听歌收藏助手 仍在运行，且手机与电脑连接同一个 Wi-Fi");
    } finally {
      clearTimeout(timer);
    }
    const text = await response.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch (err) {
      data = null;
    }
    if (!response.ok) {
      let detail = data && (data.detail || data.error || data.message);
      if (Array.isArray(detail)) detail = detail.map((x) => x.msg || JSON.stringify(x)).join("；");
      if (detail && typeof detail === "object") detail = JSON.stringify(detail);
      if (response.status === 401 && !isLocalHost && !isStandaloneApp) {
        showAuthWall(detail || "手机访问码无效或已过期，请在电脑端重新获取访问链接");
      }
      throw new Error(detail || `请求失败（${response.status}）`);
    }
    return data;
  }

  // -------------------------------------------------------------------------
  // 弹窗与导航
  // -------------------------------------------------------------------------
  function openModal(id) {
    const modal = $(id);
    if (!modal) return;
    const opener = document.activeElement;
    modal.classList.add("open");
    modal.setAttribute("aria-hidden", "false");
    document.body.classList.add("modal-open");
    if (!modal.hasAttribute("tabindex")) modal.setAttribute("tabindex", "-1");
    if (opener && opener !== document.body && typeof opener.focus === "function") {
      modal._returnFocus = opener;
    }
    if (typeof modal.focus === "function") {
      try { modal.focus({ preventScroll: true }); } catch (err) { modal.focus(); }
    }
  }

  function closeModal(id) {
    const modal = $(id);
    if (!modal) return;
    const opener = modal._returnFocus;
    modal._returnFocus = null;
    modal.classList.remove("open");
    modal.setAttribute("aria-hidden", "true");
    if (id === "searchModal") state.searchSeq += 1;
    if (id === "textModal") {
      state.parseSeq += 1;
      const parseBtn = $("parseTextBtn");
      if (parseBtn) {
        parseBtn.disabled = false;
        parseBtn.textContent = "解析并匹配";
      }
    }
    if (id === "loginModal") {
      state.loginSeq += 1;
      stopQr();
      state.afterLogin = null;
      state.pendingSaveMode = null;
    }
    if (!document.querySelector(".modal-backdrop.open")) {
      document.body.classList.remove("modal-open");
    }
    if (opener && opener.isConnected !== false && typeof opener.focus === "function") {
      try { opener.focus({ preventScroll: true }); } catch (err) { /* the opener may be gone */ }
    }
  }

  function switchTab(name) {
    state.activeTab = name;
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === name);
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === "tab-" + name);
    });
    if (name === "history") {
      loadHistory();
    }
  }

  function updateStartBtn() {
    const button = $("startBtn");
    const hasInput = $("bvInput").value.trim().length > 0;
    button.disabled = state.busy || !hasInput;
    button.innerHTML = state.busy ? "正在识别…" : '开始识歌 <span>→</span>';
  }

  // -------------------------------------------------------------------------
  // 音乐账号（网易云 / QQ 音乐 / 酷狗概念版）与二维码登录
  // -------------------------------------------------------------------------
  async function refreshAccount(silent = false, platform = state.platform) {
    try {
      const data = await api(`/api/${platform}/status`);
      const account = data || { logged_in: false, user_id: null, nickname: null, avatar: "" };
      state.accounts[platform] = account;
      if (platform === state.platform) state.account = account;
      updateAccountUI();
      return account;
    } catch (err) {
      if (!silent) showToast(err.message, true);
      return state.accounts[platform] || state.account;
    }
  }

  async function refreshAllAccounts(silent = true) {
    await Promise.all(Object.keys(PLATFORMS).map((platform) => refreshAccount(silent, platform)));
    if (state.platform && state.accounts[state.platform]) state.account = state.accounts[state.platform];
    updateAccountUI();
  }

  function updatePlatformChrome() {
    const info = platformInfo();
    $("loginTitle").textContent = `连接${info.name}`;
    $("saveTitle").textContent = `保存到${info.name}`;
    $("accountBtn").title = `${info.name}账号`;
    document.querySelectorAll("[data-login-platform]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.loginPlatform === state.platform);
    });
    document.querySelectorAll("[data-save-platform]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.savePlatform === state.platform);
    });
    $("loginTabs").hidden = !info.cookie;
    if (!info.cookie) $("loginPaneCookie").hidden = true;
    $("saveCoverNote").textContent = info.coverNote;
    $("saveLoginHintText").textContent = `需要先连接${info.name}账号。`;
    if (state.saveEntries.length) {
      $("saveCount").innerHTML = `即将保存 <b>${state.saveEntries.length}</b> 首歌曲到${info.name}。`;
    }
  }

  function updateAccountUI() {
    updatePlatformChrome();
    const info = platformInfo();
    const account = state.accounts[state.platform] || state.account || {};
    state.account = account;
    const logged = !!account.logged_in;
    const dot = $("accountDot");
    dot.className = "account-dot" + (logged ? " online" : "");
    const loggedNames = Object.keys(PLATFORMS)
      .filter((platform) => state.accounts[platform] && state.accounts[platform].logged_in)
      .map((platform) => `${PLATFORMS[platform].short}：${state.accounts[platform].nickname || "已登录"}`);
    $("accountText").textContent = loggedNames.length
      ? loggedNames.join(" · ")
      : (logged ? `${info.short}：${account.nickname || "已连接"}` : "连接音乐账号");
    $("accountBtn").title = loggedNames.length ? loggedNames.join(" · ") : `${info.name}账号`;
    document.querySelectorAll("[data-login-platform]").forEach((btn) => {
      const platform = btn.dataset.loginPlatform;
      const item = state.accounts[platform];
      const short = PLATFORMS[platform] ? PLATFORMS[platform].short : platform;
      const status = item && item.logged_in ? (item.nickname || "已登录") : "未登录";
      btn.textContent = `${short} · ${status}`;
      btn.title = item && item.logged_in ? `${short}已登录：${item.nickname || "已登录"}` : `${short}未登录`;
    });
    $("loginLoggedIn").hidden = !logged;
    $("loginFlow").hidden = logged;
    if (logged) {
      const avatar = $("loginAvatar");
      if (account.avatar) {
        avatar.src = account.avatar;
        avatar.style.visibility = "visible";
      } else {
        avatar.removeAttribute("src");
        avatar.style.visibility = "hidden";
      }
      $("loginNickname").textContent = account.nickname || `${info.name}用户`;
    }
  }

  function stopQr() {
    state.qr.token += 1;
    if (state.qr.timer) {
      clearTimeout(state.qr.timer);
      state.qr.timer = null;
    }
  }

  async function startQrLogin() {
    if (!$("loginModal") || !$("loginModal").classList.contains("open")) {
      stopQr();
      return;
    }
    stopQr();
    const token = state.qr.token;
    const platform = state.platform;
    const info = platformInfo();
    const img = $("qrImg");
    const wait = $("qrWait");
    $("loginError").textContent = "";
    $("qrStatus").textContent = info.qrHint;
    img.removeAttribute("src");
    wait.hidden = false;
    wait.textContent = "正在生成二维码…";
    $("refreshQrBtn").disabled = true;
    try {
      const data = await api(`/api/${platform}/qr`, { method: "POST" });
      if (token !== state.qr.token || platform !== state.platform || !$("loginModal").classList.contains("open")) return;
      const key = data.unikey || data.key;
      if (!data.qr_base64 || !key) throw new Error("登录接口没有返回完整二维码");
      img.src = data.qr_base64;
      wait.hidden = true;
      $("qrStatus").textContent = data.message || info.qrHint;
      state.qr.timer = setTimeout(() => pollQr(key, token, platform), 1600);
    } catch (err) {
      if (token !== state.qr.token || !$("loginModal").classList.contains("open")) return;
      wait.hidden = false;
      wait.textContent = "二维码生成失败，请点击刷新";
      $("loginError").textContent = err.message;
    } finally {
      if (token === state.qr.token) $("refreshQrBtn").disabled = false;
    }
  }

  async function pollQr(unikey, token, platform = state.platform) {
    if (token !== state.qr.token || platform !== state.platform || !$("loginModal").classList.contains("open")) return;
    state.qr.timer = null;
    try {
      const data = await api(`/api/${platform}/qr/${encodeURIComponent(unikey)}`);
      if (token !== state.qr.token || platform !== state.platform || !$("loginModal").classList.contains("open")) return;
      if (data.status === "confirmed") {
        await completeLogin(platform);
        return;
      }
      if (data.status === "expired" || data.status === "refused" || data.status === "error") {
        $("qrWait").hidden = false;
        $("qrWait").textContent = data.status === "expired" ? "二维码已过期" : data.status === "refused" ? "已取消登录" : "登录失败";
        $("qrStatus").textContent = data.message || "请点击下方「刷新二维码」重新获取";
        if (data.status !== "expired") $("loginError").textContent = data.message || "";
        return;
      }
      $("qrStatus").textContent = data.message || platformInfo(platform).qrHint;
      state.qr.timer = setTimeout(() => pollQr(unikey, token, platform), 1800);
    } catch (err) {
      if (token !== state.qr.token || !$("loginModal").classList.contains("open")) return;
      $("loginError").textContent = err.message;
      state.qr.timer = setTimeout(() => pollQr(unikey, token, platform), 3000);
    }
  }

  async function completeLogin(platform = state.platform) {
    const seq = state.loginSeq;
    const next = state.afterLogin;
    const pendingMode = state.pendingSaveMode;
    state.afterLogin = null;
    state.pendingSaveMode = null;
    stopQr();
    if (PLATFORMS[platform]) state.platform = platform;
    await refreshAccount(true, state.platform);
    if (seq !== state.loginSeq || !$("loginModal").classList.contains("open")) return;
    await refreshAllAccounts(true);
    if (seq !== state.loginSeq || !$("loginModal").classList.contains("open")) return;
    updateAccountUI();
    const info = platformInfo();
    if (next === "save") {
      closeModal("loginModal");
      showToast("登录成功，继续保存");
      await openSaveModal(pendingMode || "selection");
    } else {
      closeModal("loginModal");
      showToast(`${info.name}登录成功`);
    }
  }

  async function openLoginModal(platform = null) {
    if (platform && PLATFORMS[platform]) state.platform = platform;
    const seq = ++state.loginSeq;
    openModal("loginModal");
    updatePlatformChrome();
    $("loginError").textContent = "";
    await refreshAllAccounts(true);
    if (seq !== state.loginSeq || !$("loginModal").classList.contains("open")) return;
    updateAccountUI();
    if (!state.account.logged_in) {
      switchLoginTab("qr");
    } else {
      stopQr();
    }
  }

  async function switchLoginPlatform(platform) {
    if (!PLATFORMS[platform]) return;
    state.platform = platform;
    const seq = ++state.loginSeq;
    stopQr();
    $("loginError").textContent = "";
    updateAccountUI();
    await refreshAccount(true);
    if (seq !== state.loginSeq || !$("loginModal").classList.contains("open")) return;
    updateAccountUI();
    if (!$("loginModal").classList.contains("open")) return;
    if (state.account.logged_in) {
      stopQr();
    } else {
      switchLoginTab("qr");
    }
  }

  function switchLoginTab(which) {
    if (which === "cookie" && !platformInfo().cookie) which = "qr";
    document.querySelectorAll("[data-login-tab]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.loginTab === which);
    });
    $("loginPaneQr").hidden = which !== "qr";
    $("loginPaneCookie").hidden = which !== "cookie";
    if (which === "qr") {
      if (!$("loginModal").classList.contains("open")) {
        stopQr();
      } else if (!state.account.logged_in) {
        startQrLogin();
      }
    } else {
      stopQr();
    }
  }

  async function loginWithCookie() {
    if (!platformInfo().cookie) return;
    const raw = $("cookieInput").value.trim();
    if (!raw) {
      $("loginError").textContent = "请先粘贴包含 MUSIC_U 的 Cookie";
      return;
    }
    const button = $("cookieLoginBtn");
    button.disabled = true;
    button.textContent = "登录中…";
    $("loginError").textContent = "";
    try {
      await api("/api/netease/cookie", { method: "POST", body: { cookie: raw } });
      $("cookieInput").value = "";
      await completeLogin("netease");
    } catch (err) {
      $("loginError").textContent = err.message;
    } finally {
      button.disabled = false;
      button.textContent = "用 Cookie 登录";
    }
  }

  async function logoutAccount() {
    const platform = state.platform;
    const info = platformInfo();
    try {
      await api(`/api/${platform}/logout`, { method: "POST" });
      state.accounts[platform] = { logged_in: false, user_id: null, nickname: null, avatar: "" };
      await refreshAllAccounts(true);
      updateAccountUI();
      state.afterLogin = null;
      state.pendingSaveMode = null;
      if ($("loginModal").classList.contains("open")) switchLoginTab("qr");
      showToast(`已退出${info.name}登录`);
    } catch (err) {
      $("loginError").textContent = err.message;
    }
  }

  // -------------------------------------------------------------------------
  // 结果整理辅助
  // -------------------------------------------------------------------------
  function candidateKey(candidate) {
    if (!candidate) return "";
    const platform = candidate.platform || "netease";
    const raw = candidate.track_id !== undefined && candidate.track_id !== null && candidate.track_id !== ""
      ? candidate.track_id
      : candidate.id;
    return `${platform}:${raw === undefined || raw === null ? "" : raw}`;
  }

  function updatePlatformFilters(selector, attribute, active) {
    document.querySelectorAll(selector).forEach((btn) => {
      const value = btn.dataset[attribute];
      btn.classList.toggle("active", value === active);
    });
  }

  function asTrack(candidate) {
    const platform = candidate.platform || "netease";
    const rawId = candidate.track_id !== undefined && candidate.track_id !== null && candidate.track_id !== ""
      ? candidate.track_id
      : candidate.id;
    const track = {
      id: platform === "netease" ? (Number(rawId) || rawId) : rawId,
      platform,
      track_id: String(rawId ?? ""),
      name: candidate.name || "",
      artists: candidate.artists || "",
      album: candidate.album || "",
      duration_ms: Number(candidate.duration_ms) || 0,
      fee: Number(candidate.fee) || 0,
    };
    ["type", "mid", "album_id", "mix_song_id", "hash", "filename", "mv_id", "audio_id"].forEach((field) => {
      if (candidate[field] !== undefined && candidate[field] !== null && candidate[field] !== "") {
        track[field] = candidate[field];
      }
    });
    return track;
  }

  // -------------------------------------------------------------------------
  // 最近记录
  // -------------------------------------------------------------------------
  async function loadHistory() {
    updatePlatformFilters("[data-history-filter]", "historyFilter", state.historyPlatform);
    const seq = ++state.historyListSeq;
    const platform = state.historyPlatform;
    try {
      const suffix = platform && platform !== "all"
        ? "?platform=" + encodeURIComponent(platform)
        : "";
      const data = await api("/api/history" + suffix);
      if (seq !== state.historyListSeq || platform !== state.historyPlatform) return;
      state.historyLoaded = true;
      renderHistory(data.items || []);
    } catch (err) {
      if (seq !== state.historyListSeq || platform !== state.historyPlatform) return;
      const detail = normalizeDiagnosticText(err && err.message);
      $("historyArea").innerHTML = `<div class="job-error">${esc(detail
        ? "加载历史记录失败：" + detail
        : "加载历史记录失败，服务端未返回具体原因，请稍后重试。")}</div>`;
    }
  }

  function renderHistory(items) {
    const area = $("historyArea");
    if (!items.length) {
      area.innerHTML = emptyState(
        "◷",
        "还没有识别记录",
        "识别过的视频会出现在这里，点开可以继续换候选和保存歌单。",
        '<button class="btn primary small" data-action="go-recognize">开始识歌 <span>→</span></button>'
      );
      return;
    }
    area.innerHTML = items.map((item) => {
      const isError = item.status === "error";
      const isCancelled = item.status === "cancelled";
      const cover = item.pic
        ? `<img src="/api/image?url=${encodeURIComponent(item.pic)}" alt="" loading="lazy" onerror="this.remove()">`
        : "♪";
      const preview = (item.songs_preview || []).map((song) => {
        const line = [song.name, song.artists].filter(Boolean).join(" - ");
        return line ? `<span>${esc(trimText(line, 60))}</span>` : "";
      }).join("");
      const platformNames = Array.isArray(item.platform_names) && item.platform_names.length
        ? item.platform_names
        : (Array.isArray(item.platforms) ? item.platforms : ["netease"]).map((platform) => platformInfo(platform).name);
      const platformHtml = `<div class="history-platforms">${platformNames.map((name) => `<span class="chip platform">${esc(name)}</span>`).join("")}</div>`;
      const historyError = isError ? extractJobError(item).reason : "";
      const subtitle = isError
        ? `<div class="history-meta error"><span class="status-dot error"></span><span>失败：${esc(trimText(historyError, 80))}</span></div>`
        : isCancelled
        ? `<div class="history-meta"><span class="status-dot cancelled"></span><span>${esc(item.finished_at || item.created_at || "")} · 已手动取消</span></div>`
        : `<div class="history-meta"><span class="status-dot"></span><span>${esc(item.finished_at || item.created_at || "")}${item.parse_source ? " · " + esc(item.parse_source) : ""}</span></div>`;
      const previewHtml = preview ? `<div class="history-prev">${preview}</div>` : "";
      return `<button class="history-item" data-action="open-history" data-id="${esc(item.id)}">
        <div class="history-cover">${cover}</div>
        <div class="history-main">
          <b>${esc(item.title || "未命名视频")}</b>
          ${platformHtml}
          ${subtitle}
          ${previewHtml}
        </div>
        <div class="history-side">
          <span class="count">${isError ? "失败" : isCancelled ? "已取消" : esc(String(item.count || 0)) + " 首"}</span>
          <span class="date">${esc(item.bvid || "")}</span>
        </div>
      </button>`;
    }).join("");
  }

  async function openHistory(id) {
    if (state.busy) {
      showToast("当前有识别任务正在进行，请等它完成后再查看历史记录", true);
      return;
    }
    const seq = ++state.openHistorySeq;
    const token = state.jobToken;
    try {
      const job = await api("/api/jobs/" + encodeURIComponent(id));
      if (state.busy || token !== state.jobToken || seq !== state.openHistorySeq) return;
      if (job.status === "error") {
        showToast("这条记录识别失败：" + trimText(extractJobError(job).reason, 72), true);
        return;
      }
      if (job.status === "cancelled") {
        showToast("这条识别任务已取消，没有可保存的结果");
        return;
      }
      if (job.status !== "done") {
        showToast("这条记录还在处理中", true);
        return;
      }
      state.jobToken += 1;
      clearJobWatchdog();
      if (state.jobTimer) {
        clearTimeout(state.jobTimer);
        state.jobTimer = null;
      }
      state.jobId = null;
      state.result = job;
      state.source = job.video || {};
      state.songs = initSongs(job.songs || []);
      $("jobArea").innerHTML = "";
      updateStartBtn();
      switchTab("recognize");
      renderResult();
      showToast(`已载入历史记录，共 ${state.songs.length} 首`);
      setTimeout(() => {
        const area = $("resultArea");
        if (area && area.firstChild) area.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 60);
    } catch (err) {
      if (state.busy || token !== state.jobToken || seq !== state.openHistorySeq) return;
      showToast(normalizeDiagnosticText(err && err.message) || "加载历史记录失败，请稍后重试", true);
    }
  }

  // -------------------------------------------------------------------------
  // 识歌主流程
  // -------------------------------------------------------------------------
  function renderJob(job) {
    const area = $("jobArea");
    if (!job) {
      area.innerHTML = "";
      return;
    }
    const progress = Math.max(0, Math.min(100, Number(job.progress) || 0));
    const stage = STAGE_LABELS[job.stage] || "处理中";
    area.innerHTML = `<div class="job-card">
      <div class="job-head">
        <div class="job-title"><span class="spinner"></span><span>正在识歌${job.bvid ? " · " + esc(job.bvid) : ""}</span></div>
        <div class="job-head-actions">
          <span class="job-time">${esc(stage)}${job.created_at ? " · " + esc(formatWhen(job.created_at)) : ""}</span>
          <button class="btn subtle small" data-action="cancel-job">取消任务</button>
        </div>
      </div>
      <div class="job-msg">${esc(normalizeDiagnosticText(job.message) || "处理中…")}</div>
      <div class="progress-track"><div class="progress-bar" style="width:${progress}%"></div></div>
      <div class="job-note">${isStandaloneApp
        ? "文字匹配优先；音频兜底会分段均匀抽样，长视频会自动加密。可随时取消，卡住或超时会自动停止，请不要退出应用或锁屏。"
        : "文字匹配优先；音频兜底会分段均匀抽样，长视频会自动加密。可随时取消，卡住或超时会自动停止。"}</div>
    </div>`;
  }

  function clearJobWatchdog() {
    if (state.jobWatchdog) {
      clearTimeout(state.jobWatchdog);
      state.jobWatchdog = null;
    }
  }

  function armJobWatchdog(token) {
    clearJobWatchdog();
    state.jobWatchdog = setTimeout(() => {
      state.jobWatchdog = null;
      if (token !== state.jobToken || !state.busy) return;
      const jobId = state.jobId;
      if (jobId) {
        api(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }).catch(() => {});
      }
      if (state.jobTimer) {
        clearTimeout(state.jobTimer);
        state.jobTimer = null;
      }
      state.jobToken += 1;
      state.busy = false;
      state.jobId = null;
      updateStartBtn();
      renderJobError("识别任务等待超时，已自动停止。上次输入和设置已保留。", { title: "识别任务超时" });
      showToast("识别任务超时，已自动停止", true);
    }, 500000);
  }

  const ERROR_REASON_PLACEHOLDERS = new Set([
    "识别失败", "未知错误", "错误", "失败", "error", "Error", "null", "undefined", "none", "None", "{}", "[]",
  ]);
  const ERROR_REASON_GENERIC = /^(?:识别|下载|处理|任务)?(?:失败|错误)[:：]?$/;
  const ERROR_REASON_PUNCTUATION = /^[\s:：,，;；.。!！?？、\-]+$/;

  function isPlaceholderReason(text) {
    return !text || ERROR_REASON_PLACEHOLDERS.has(text) || ERROR_REASON_GENERIC.test(text);
  }

  function normalizeReasonText(value) {
    if (value === null || value === undefined) return "";
    if (Array.isArray(value)) {
      return value.map((item) => normalizeReasonText(item)).filter(Boolean).join("；");
    }
    if (typeof value === "object") {
      for (const key of ["msg", "message", "detail", "error", "reason"]) {
        const text = normalizeReasonText(value[key]);
        if (text) return text;
      }
      return "";
    }
    const text = String(value).replace(/\s+/g, " ").trim();
    if (!text || ERROR_REASON_PLACEHOLDERS.has(text)) return "";
    return text;
  }

  // “下载音频失败：”这类末尾只剩冒号的错误没有可读原因，补上明确说明，避免界面出现裸冒号。
  function repairDanglingColons(text) {
    return String(text ?? "").replace(/[:：]\s*(?=$|[；;，,。.、）)\]】])/g, "，未返回具体原因");
  }

  function normalizeDiagnosticText(value) {
    const text = normalizeReasonText(value);
    return text ? repairDanglingColons(text) : "";
  }

  function extractJobError(source) {
    const dangling = /[:：]\s*(?=$|[；;，,。.、）)\]】])/;
    if (source && typeof source === "object" && !Array.isArray(source)) {
      const candidates = [];
      for (const key of ["error", "reason", "detail", "message"]) {
        let text = normalizeReasonText(source[key]);
        if (!text) continue;
        text = text.replace(/^识别失败\s*[:：]\s*/, "").trim();
        if (isPlaceholderReason(text)) continue;
        if (!candidates.includes(text)) candidates.push(text);
      }
      let raw = "";
      for (const text of candidates) {
        if (!raw) {
          raw = text;
          continue;
        }
        const stem = raw.replace(/[:：]\s*$/, "");
        if (dangling.test(raw) && text.startsWith(stem) && text.length > raw.length) raw = text;
      }
      if (raw && ERROR_REASON_PUNCTUATION.test(raw)) raw = "";
      const stage = normalizeReasonText(source.stage);
      if (!raw && stage && stage !== "error") {
        raw = `任务在「${STAGE_LABELS[stage] || stage}」阶段中断`;
      }
      const incomplete = !raw || dangling.test(raw);
      return {
        reason: repairDanglingColons(raw) || "服务端未返回具体失败原因，请稍后重试。",
        incomplete,
        stage,
      };
    }
    let raw = normalizeReasonText(source).replace(/^识别失败\s*[:：]\s*/, "").trim();
    if (isPlaceholderReason(raw) || ERROR_REASON_PUNCTUATION.test(raw)) raw = "";
    const incomplete = !raw || dangling.test(raw);
    return {
      reason: repairDanglingColons(raw) || "服务端未返回具体失败原因，请稍后重试。",
      incomplete,
      stage: "",
    };
  }

  function isLoginRelatedError(text) {
    return /登录|登陆|Cookie|cookie|鉴权|授权|账号|401/.test(String(text || ""));
  }

  function loginPlatformForText(text) {
    const raw = String(text || "");
    if (/QQ\s*音乐|QQ音乐|\bqq\b/i.test(raw)) return "qq";
    if (/酷狗/.test(raw)) return "kugou";
    if (/网易云|网易音乐/.test(raw)) return "netease";
    return PLATFORMS[state.platform] ? state.platform : "netease";
  }

  function errorHintFor(reason, stage) {
    const text = `${reason || ""} ${stage || ""}`;
    if (isLoginRelatedError(text)) {
      return "平台账号可能未登录或登录已失效，可以点「去登录」重新扫码或登录后再试；已识别出的歌曲不受影响。";
    }
    if (/下载音频|音频下载|音轨|音频流/.test(text)) {
      return "音频没有下载成功，通常是 B 站音频节点暂时不可用或网络波动。可以直接重试；仍失败时改用「文字歌单」或提高抽样强度，并确认视频有可用音轨。";
    }
    if (/音频|识别|指纹|听歌识曲|识曲/.test(text)) {
      return "音频识别服务暂时不可用，可以重试；仍失败时改用「文字歌单」或提高抽样强度。";
    }
    if (/超时|timeout|timed out|超过 \d+ 秒/.test(text)) {
      return "任务等待或请求超时，可以稍后重试；也可以改用「文字歌单」避免下载音频。";
    }
    if (/歌单/.test(text) && /没有|未找到|找不到|无法|未解析/.test(text)) {
      return "没有从视频文字里解析到歌单。可以改用「智能」或「音频识别」重试，或手动粘贴歌单文字。";
    }
    return "可以点「重试」按当前输入和设置再试一次；若仍失败，点「调整输入和设置」切换识别方式或匹配平台后再开始识歌。";
  }

  function renderJobError(source, options = {}) {
    const area = $("jobArea");
    if (!area) return;
    const info = extractJobError(source);
    const input = $("bvInput");
    const canRetry = options.canRetry !== false && !state.busy && !!String(input ? input.value : "").trim();
    const context = `${info.reason} ${info.stage}`;
    const buttons = [];
    if (isLoginRelatedError(context)) {
      buttons.push(`<button class="btn subtle small" data-action="open-login" data-platform="${esc(loginPlatformForText(context))}">去登录</button>`);
    }
    if (canRetry) {
      buttons.push('<button class="btn subtle small" data-action="retry-analyze">重试</button>');
      if (options.canSwitch !== false) {
        if (state.mode === "audio") {
          buttons.push('<button class="btn subtle small" data-action="retry-text">改用文字歌单重试</button>');
        } else {
          buttons.push('<button class="btn subtle small" data-action="retry-audio">改用音频识别重试</button>');
        }
      }
    }
    buttons.push('<button class="btn subtle small" data-action="rematch-job">调整输入和设置</button>');
    const toneClass = options.tone === "cancelled" ? " is-cancelled" : "";
    area.innerHTML = `<div class="job-error${toneClass}">
      <div class="job-error-title">${esc(options.title || "识别失败")}</div>
      <div class="job-error-detail">${esc(info.reason)}</div>
      <div class="job-error-hint">${esc(options.hint || errorHintFor(info.reason, info.stage))}</div>
      <div class="job-error-actions">${buttons.join("")}</div>
    </div>`;
    setTimeout(() => {
      if (area.firstChild) area.scrollIntoView({ behavior: "smooth", block: "center" });
    }, 60);
  }

  function prepareRematch() {
    if (state.busy) {
      showToast("当前识别任务还在运行，请等待或先取消任务", true);
      return;
    }
    const result = state.result || {};
    if (result.manual) {
      openTextModal();
      const box = $("manualText");
      if (box) {
        box.focus({ preventScroll: true });
        box.select?.();
        $("textError").textContent = "上次歌单文字与匹配平台已保留，可修改后重新解析并匹配。";
      }
      showToast("已打开预填的歌单文字，可调整后重新匹配");
      return;
    }
    const card = document.querySelector(".search-card");
    if (card) card.scrollIntoView({ behavior: "smooth", block: "center" });
    const input = $("bvInput");
    if (input) input.focus({ preventScroll: true });
    if (state.mode === "audio" || result.mode_used === "audio") {
      $("advancedBox").open = true;
    }
    $("modeHint").textContent = (MODE_HINTS[state.mode] || "") + " 上次输入与设置已保留，可按需调整后点击「开始识歌」重新匹配。";
    showToast("已填入上次输入和设置，确认后可重新开始");
  }

  async function startAnalyze() {
    if (state.busy) return;
    const input = $("bvInput").value.trim();
    if (!input) {
      showToast("请先粘贴 BV 号或视频链接", true);
      return;
    }
    const platforms = selectedPlatforms();
    if (!platforms.length) {
      showToast("请至少勾选一个匹配平台", true);
      return;
    }
    state.busy = true;
    state.openHistorySeq += 1;
    state.jobToken += 1;
    const token = state.jobToken;
    if (state.jobTimer) {
      clearTimeout(state.jobTimer);
      state.jobTimer = null;
    }
    armJobWatchdog(token);
    state.jobId = null;
    state.result = null;
    state.source = null;
    state.songs = [];
    $("resultArea").innerHTML = "";
    $("jobArea").innerHTML = "";
    renderJob({ status: "queued", progress: 0, message: "正在创建识别任务…", stage: "queued" });
    updateStartBtn();
    try {
      const data = await api("/api/analyze", {
        method: "POST",
        body: {
          input,
          mode: state.mode,
          scan: $("scanSelect").value,
          audio_strategy: $("strategySelect").value,
          platforms,
        },
      });
      if (token !== state.jobToken) return;
      state.jobId = data.job_id;
      pollJob(data.job_id, token);
    } catch (err) {
      if (token !== state.jobToken) return;
      clearJobWatchdog();
      state.busy = false;
      updateStartBtn();
      const message = normalizeDiagnosticText(err && err.message) || "创建识别任务失败，请稍后重试。";
      renderJobError(message);
      showToast(message, true);
    }
  }

  async function pollJob(jobId, token, attempt = 0) {
    if (token !== state.jobToken) return;
    let job;
    try {
      job = await api("/api/jobs/" + encodeURIComponent(jobId));
    } catch (err) {
      if (token !== state.jobToken) return;
      // 手机 Wi-Fi 偶尔会瞬断或服务短暂繁忙，轮询出现一两次网络错误不应直接判任务失败。
      if (attempt < 3) {
        state.jobTimer = setTimeout(() => pollJob(jobId, token, attempt + 1), 1200);
        return;
      }
      clearJobWatchdog();
      state.busy = false;
      state.jobId = null;
      updateStartBtn();
      const reason = normalizeDiagnosticText(err && err.message) || "网络异常，请稍后重试";
      renderJobError("获取任务状态失败：" + reason);
      return;
    }
    if (token !== state.jobToken) return;
    if (job.status === "done") {
      clearJobWatchdog();
      state.busy = false;
      state.jobId = null;
      state.jobTimer = null;
      state.result = job;
      state.source = job.video || {};
      state.songs = initSongs(job.songs || []);
      $("jobArea").innerHTML = "";
      updateStartBtn();
      renderResult();
      const saveableCount = state.songs.filter((song) => !!getChosenCandidate(song)).length;
      const fallbackNote = autoAudioFallbackNote(job);
      showToast(fallbackNote
        ? (!state.songs.length
          ? "已自动改用音频识别兜底，但没有识别到歌曲"
          : `文字歌单未匹配到候选，已自动改用音频识别兜底：识别到 ${state.songs.length} 首，其中 ${saveableCount} 首有候选可保存`)
        : (!state.songs.length
          ? "识别完成，但没有识别到歌曲"
          : saveableCount < state.songs.length
            ? `识别完成：识别到 ${state.songs.length} 首，其中 ${saveableCount} 首有候选可保存`
            : `识别完成，共 ${state.songs.length} 首`));
      setTimeout(() => {
        const area = $("resultArea");
        if (area && area.firstChild) area.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 80);
      return;
    }
    if (job.status === "cancelled") {
      clearJobWatchdog();
      state.busy = false;
      state.jobId = null;
      state.jobTimer = null;
      updateStartBtn();
      renderJobError("本次识别任务已取消，可以重新开始识别。", {
        title: "任务已取消",
        tone: "cancelled",
        canSwitch: false,
        hint: "输入和设置已保留，点「重试」可重新开始识别；也可以点「调整输入和设置」更换识别方式或平台。",
      });
      showToast("任务已取消");
      return;
    }
    if (job.status === "error") {
      clearJobWatchdog();
      state.busy = false;
      state.jobId = null;
      state.jobTimer = null;
      updateStartBtn();
      const errorInfo = extractJobError(job);
      renderJobError(job);
      showToast("识别失败：" + trimText(errorInfo.reason, 48), true);
      return;
    }
    renderJob(job);
    state.jobTimer = setTimeout(() => pollJob(jobId, token, 0), 900);
  }

  function initSongs(songs) {
    return (songs || []).map((song) => {
      const candidates = song.candidates || [];
      let chosenKey = song.default_key || "";
      const rawId = song.default_track_id;
      if (!chosenKey && rawId !== null && rawId !== undefined && rawId !== "") {
        const matched = candidates.find((item) => String(item.key || candidateKey(item)) === String(rawId)) ||
          candidates.find((item) => String(item.track_id ?? item.id) === String(rawId) &&
            (!song.default_platform || (item.platform || "netease") === song.default_platform)) ||
          candidates.find((item) => String(item.track_id ?? item.id) === String(rawId));
        chosenKey = matched
          ? (matched.key || candidateKey(matched))
          : candidateKey({ platform: song.default_platform || "netease", id: rawId });
      }
      if (!chosenKey && candidates.length) chosenKey = candidateKey(candidates[0]);
      return { ...song, candidates, chosenKey: chosenKey || null, selected: !!chosenKey };
    });
  }

  function getChosenCandidate(song) {
    if (!song || !song.chosenKey) return null;
    return (song.candidates || []).find((candidate) => (candidate.key || candidateKey(candidate)) === song.chosenKey) || null;
  }

  async function cancelAnalyzeJob() {
    const jobId = state.jobId;
    const token = state.jobToken;
    if (!jobId) {
      showToast("当前没有正在运行的识别任务", true);
      return;
    }
    let job;
    try {
      job = await api(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" });
    } catch (err) {
      showToast("取消任务失败：" + (normalizeDiagnosticText(err && err.message) || "请稍后重试"), true);
      return;
    }
    if (state.jobToken !== token || state.jobId !== jobId) return;
    if (job && job.status && job.status !== "cancelled") {
      if (state.jobTimer) {
        clearTimeout(state.jobTimer);
        state.jobTimer = null;
      }
      state.jobToken += 1;
      pollJob(jobId, state.jobToken, 0);
      return;
    }
    state.jobToken += 1;
    clearJobWatchdog();
    if (state.jobTimer) {
      clearTimeout(state.jobTimer);
      state.jobTimer = null;
    }
    state.busy = false;
    state.jobId = null;
    updateStartBtn();
    renderJobError("已取消本次识别任务。上次输入和设置已保留，可以重新开始识别，或调整输入和设置后再试。", {
      title: "任务已取消",
      tone: "cancelled",
      canSwitch: false,
      hint: "输入和设置已保留，点「重试」可重新开始识别；也可以点「调整输入和设置」更换识别方式或平台。",
    });
    showToast("已取消识别任务");
  }

  // -------------------------------------------------------------------------
  // 识歌结果
  // -------------------------------------------------------------------------
  function badgeHtml(song) {
    const labels = {
      text_playlist: { text: "歌单解析", cls: "text" },
      audio_verified: { text: "波形验真", cls: "verified" },
      audio_match: { text: "音频命中", cls: "audio" },
      audio_fallback: { text: "音频识别", cls: "audio" },
      multi_hit: { text: "多次命中", cls: "multi" },
      single_hit: { text: "单次命中", cls: "single" },
    };
    const item = labels[song.confidence] || { text: song.recognized_by === "text" ? "歌单解析" : "匹配", cls: "single" };
    let html = `<span class="chip ${item.cls}">${esc(item.text)}</span>`;
    if (song.recognized_by === "audio_tracklist") html += '<span class="chip audio">分段扫描</span>';
    else if (song.recognized_by === "audio_single") html += '<span class="chip audio">单曲识别</span>';
    return html;
  }

  function autoAudioFallbackNote(result) {
    if (!result || result.manual || result.mode_used !== "audio") return "";
    const warnings = Array.isArray(result.warnings) ? result.warnings : [];
    return warnings
      .map((text) => String(text || ""))
      .find((text) => /自动改用音频(?:识别)?兜底/.test(text)) || "";
  }

  function audioFallbackFailedText(result) {
    if (!result || result.manual) return "";
    const warnings = Array.isArray(result.warnings) ? result.warnings : [];
    return warnings
      .map((text) => String(text || ""))
      .find((text) => /音频兜底识别失败/.test(text)) || "";
  }

  function describeModeUsage(result) {
    if (!result) return "";
    if (result.manual) return "手动歌单";
    if (result.mode_used === "audio") return autoAudioFallbackNote(result) ? "音频识别（自动兜底）" : "音频识别";
    if (result.mode_used === "text") return audioFallbackFailedText(result) ? "文字歌单（音频兜底失败）" : "文字歌单";
    return "";
  }

  function platformErrorReason(platform, item) {
    const rawValue = item && item.error;
    if (!rawValue) return "";
    const raw = normalizeDiagnosticText(rawValue);
    const info = platformInfo(platform);
    const short = info.short || platform;
    if (!raw) return `${short}：搜索受限（未返回具体原因）`;
    const names = [info.name, info.short].filter(Boolean);
    if (names.some((name) => raw.startsWith(name))) return raw;
    return `${short}：搜索受限（${raw}）`;
  }

  function videoCardHtml() {
    const source = state.source || {};
    const video = state.result && state.result.video ? state.result.video : source;
    const manual = !!(state.result && state.result.manual) || !video.bvid;
    const title = video.title || (manual ? "手动粘贴的歌单" : "未获取到视频信息");
    const cover = video.pic
      ? `<img src="/api/image?url=${encodeURIComponent(video.pic)}" alt="" onerror="this.remove()">`
      : "♪";
    const parseLabel = state.result && state.result.parse_info && state.result.parse_info.source_label;
    const modeLabel = describeModeUsage(state.result);
    const elapsed = state.result.elapsed_seconds;
    const stats = [];
    const saveableCount = state.songs.filter((song) => !!getChosenCandidate(song)).length;
    stats.push(`<span class="stat-chip accent">识别到 <b>${state.songs.length}</b> 首</span>`);
    if (state.songs.length && saveableCount < state.songs.length) {
      stats.push(`<span class="stat-chip${saveableCount ? "" : " warn"}">可保存 <b>${saveableCount}</b> 首</span>`);
    }
    if (parseLabel) stats.push(`<span class="stat-chip">来源 <b>${esc(parseLabel)}</b></span>`);
    if (modeLabel) stats.push(`<span class="stat-chip">方式 <b>${esc(modeLabel)}</b></span>`);
    if (elapsed) stats.push(`<span class="stat-chip">耗时 <b>${esc(String(elapsed))} 秒</b></span>`);
    const platformInfoMap = state.result && state.result.platform_info && typeof state.result.platform_info === "object"
      ? state.result.platform_info
      : {};
    const platformSummary = Object.keys(PLATFORMS)
      .filter((platform) => platformInfoMap[platform])
      .map((platform) => {
        const item = platformInfoMap[platform] || {};
        const warning = item.error ? " ⚠" : "";
        return `${PLATFORMS[platform].short} ${Number(item.count) || 0}${warning}`;
      });
    if (platformSummary.length) {
      const warnings = Object.keys(PLATFORMS)
        .filter((platform) => platformInfoMap[platform] && platformInfoMap[platform].error)
        .map((platform) => platformErrorReason(platform, platformInfoMap[platform]))
        .filter(Boolean)
        .join("\n");
      stats.push(`<span class="stat-chip" title="${esc(warnings)}">各平台版本 <b>${esc(platformSummary.join(" / "))}</b></span>`);
    }
    const meta = [];
    if (video.owner) meta.push(`<span>UP 主：${esc(video.owner)}</span>`);
    if (video.duration) meta.push(`<span>时长 ${esc(fmtDuration(video.duration))}</span>`);
    if (video.bvid) meta.push(`<span>${esc(video.bvid)}</span>`);
    if (video.url) meta.push(`<a href="${esc(video.url)}" target="_blank" rel="noopener">打开 B 站视频 ↗</a>`);
    if (manual) meta.push("<span>手动粘贴的文字歌单</span>");
    return `<div class="video-card">
      <div class="video-cover">${cover}</div>
      <div class="video-info">
        <h2>${esc(title)}</h2>
        <div class="video-meta">${meta.join("")}</div>
        <div class="video-stats">${stats.join("")}</div>
      </div>
    </div>`;
  }

  function noCandidateReason(song) {
    const info = song && song.platform_info && typeof song.platform_info === "object" ? song.platform_info : {};
    return Object.keys(PLATFORMS)
      .filter((platform) => info[platform])
      .map((platform) => {
        const item = info[platform] || {};
        const short = (PLATFORMS[platform] && PLATFORMS[platform].short) || platform;
        if (item.error) return platformErrorReason(platform, item);
        const raw = Number(item.raw_count) || 0;
        if (raw > 0) return `${short}：搜到 ${raw} 条，但歌名/歌手都对不上`;
        if (item.attempted === false) return `${short}：本次未搜索（可点「搜其他版本」重试）`;
        return `${short}：没有搜到结果`;
      })
      .join("；");
  }

  function songCardHtml(song, index) {
    const candidates = song.candidates || [];
    const chosen = getChosenCandidate(song);
    const groups = Object.keys(PLATFORMS).map((platform) => ({
      platform,
      items: candidates.filter((candidate) => (candidate.platform || "netease") === platform),
    })).filter((group) => group.items.length);
    const options = groups.map((group) => {
      const lines = group.items.map((candidate) => {
        const selected = candidateKey(candidate) === song.chosenKey ? " selected" : "";
        const artistText = candidate.artists ? " — " + candidate.artists : "";
        const albumText = candidate.album ? `（${candidate.album}）` : "";
        return `<option value="${esc(candidateKey(candidate))}"${selected}>${esc(trimText(candidate.name + artistText + albumText, 64))}</option>`;
      }).join("");
      return `<optgroup label="${esc(platformInfo(group.platform).name)}（${group.items.length}）">${lines}</optgroup>`;
    }).join("");
    const chosenPlatform = chosen
      ? `<span class="chip platform">${esc(platformInfo(chosen.platform || "netease").name)}</span>`
      : "";
    const noCandidateDetail = candidates.length ? "" : noCandidateReason(song);
    const controls = candidates.length
      ? `<select class="cand-select" data-role="cand-select" data-index="${index}" title="选择歌曲版本（按平台分组）">${options}</select>${chosenPlatform}`
      : `<span class="no-cand">所选平台暂未匹配到候选${noCandidateDetail ? `（${esc(noCandidateDetail)}）` : ""}，点右侧「搜其他版本」手动找</span>`;
    const queryArtist = song.query_artist ? `<span>${esc(song.query_artist)}</span>` : "";
    const occurrences = Array.isArray(song.occurrences) && song.occurrences.length > 1
      ? `<span class="chip multi">出现 ${song.occurrences.length} 次</span>`
      : "";
    return `<article class="song-card${song.selected ? " included" : ""}" data-index="${index}">
      <div class="song-check"><input type="checkbox" data-role="song-check" data-index="${index}" ${song.selected ? "checked" : ""} ${chosen ? "" : "disabled"} title="勾选后才会保存到歌单" /></div>
      <div class="song-main">
        <div class="song-title-row">
          ${song.time ? `<span class="time-badge">${esc(song.time)}</span>` : ""}
          <div class="song-query"><b>${esc(song.query_title || "未知歌曲")}</b>${queryArtist}</div>
          ${badgeHtml(song)}
          ${occurrences}
        </div>
        <div class="song-controls">
          ${controls}
          <button class="icon-btn" data-action="search-song" data-index="${index}">搜其他版本</button>
        </div>
        ${song.evidence ? `<div class="song-evidence">${esc(song.evidence)}</div>` : ""}
      </div>
    </article>`;
  }

  function renderResult() {
    const area = $("resultArea");
    if (!state.result) {
      area.innerHTML = "";
      return;
    }
    const songs = state.songs || [];
    const selectedCount = songs.filter((song) => song.selected && getChosenCandidate(song)).length;
    const selectable = songs.filter((song) => getChosenCandidate(song));
    const allSelected = selectable.length > 0 && selectable.every((song) => song.selected);
    const warnings = (Array.isArray(state.result.warnings) ? state.result.warnings : [])
      .map((text) => normalizeDiagnosticText(text))
      .filter(Boolean);
    const fallbackNote = autoAudioFallbackNote(state.result);
    const fallbackFailed = audioFallbackFailedText(state.result);
    const platformInfoMap = state.result.platform_info && typeof state.result.platform_info === "object"
      ? state.result.platform_info
      : {};
    const platformUnavailable = Object.keys(PLATFORMS).some((platform) => {
      const item = platformInfoMap[platform];
      return item && (item.error || Number(item.count) === 0);
    });
    const canQuickRetryAudio = state.mode !== "audio";
    const retryHint = canQuickRetryAudio
      ? "可以点「改用音频识别重试」，或点「调整设置」勾选更多匹配平台后重新匹配"
      : "可以点「调整设置」勾选更多匹配平台或更换识别方式后再试";
    let rematchReason = "";
    if (!songs.length) {
      rematchReason = canQuickRetryAudio
        ? "这次没有获得可用歌曲。输入和设置已保留，可以点「改用音频识别重试」，或点「调整设置」更换识别方式、平台或扫描强度后再试。"
        : "这次没有获得可用歌曲。输入和设置已保留，可以点「调整设置」更换识别方式、平台或扫描强度后再试。";
    } else if (!selectable.length) {
      rematchReason = fallbackFailed
        ? `已解析出 ${songs.length} 首歌名，但文字歌单没有匹配到候选，自动音频兜底也失败了（原因见上方提示）。${retryHint}，也可逐首点「搜其他版本」手动查找。`
        : `已解析出 ${songs.length} 首歌名，但所选平台都没有匹配到可保存的候选。${retryHint}，也可逐首点「搜其他版本」手动查找。`;
    } else if (fallbackNote) {
      rematchReason = "文字歌单没有匹配到候选，本次已自动改用音频识别兜底，可能漏歌或识别到不同版本。可点「调整设置」改换识别方式或平台后重新匹配。";
    } else if (state.result.mode_used === "audio" && !state.result.manual) {
      rematchReason = "本次使用了音频识别，可能漏歌或识别到不同版本。需要时可点「调整设置」后重新匹配。";
    } else if (platformUnavailable) {
      rematchReason = "本次有平台搜索受限或没有返回候选，其他平台结果已保留。可点「调整设置」改换匹配平台后重新匹配，获取更多版本。";
    } else if (warnings.length) {
      rematchReason = "本次结果有提示需要核对，可以点「调整设置」后重新匹配。";
    }
    const rematchButtons = [];
    rematchButtons.push('<button class="btn subtle small" data-action="rematch-job">调整设置</button>');
    if (!selectable.length && canQuickRetryAudio) {
      rematchButtons.push('<button class="btn primary small" data-action="retry-audio">改用音频识别重试</button>');
    }
    const rematchHtml = rematchReason
      ? `<div class="rematch-prompt">
          <div class="rematch-copy"><b>需要重新匹配？</b><span>${esc(rematchReason)}</span></div>
          <div class="rematch-actions">${rematchButtons.join("")}</div>
        </div>`
      : "";
    const warningHtml = warnings.length
      ? `<div class="warnings">${warnings.map((text) => `<div class="warning-line">${esc(text)}</div>`).join("")}</div>`
      : "";
    const toolbar = `<div class="result-toolbar">
      <label class="check-wrap"><input type="checkbox" data-role="select-all" ${allSelected ? "checked" : ""} ${selectable.length ? "" : "disabled"} /> 全选</label>
      <span class="toolbar-count">已选 <b>${selectedCount}</b> / ${songs.length} 首${songs.length && !selectable.length ? "（暂无可保存候选）" : ""}</span>
      <div class="toolbar-actions">
        <button class="btn subtle" data-action="select-none">取消全选</button>
        <button class="btn primary" data-action="open-save" ${selectedCount ? "" : "disabled"}>保存到歌单</button>
      </div>
    </div>`;
    const list = songs.length
      ? `<div class="song-list">${songs.map((song, index) => songCardHtml(song, index)).join("")}</div>`
      : emptyState("♫", "没有识别到歌曲", "可以检查视频是否有歌单文字，或换「音频识别」并提高扫描强度后重试。");
    area.innerHTML = videoCardHtml() + rematchHtml + warningHtml + toolbar + list;
  }

  // -------------------------------------------------------------------------
  // 保存到音乐平台歌单
  // -------------------------------------------------------------------------
  const PLAYLIST_NAME_MAX = 20;
  const FALLBACK_PLAYLIST_NAME = "B站收藏歌单";
  const MANUAL_PLAYLIST_NAME = "手动歌单收藏";

  // B 站标题可能被截断出孤立代理项，先修复再清洗，避免生成非法/平台不接受的名字。
  function stripLoneSurrogates(value) {
    const text = String(value ?? "");
    let output = "";
    for (let i = 0; i < text.length; i += 1) {
      const code = text.charCodeAt(i);
      if (code >= 0xd800 && code <= 0xdbff) {
        const next = text.charCodeAt(i + 1);
        if (next >= 0xdc00 && next <= 0xdfff) {
          output += text[i] + text[i + 1];
          i += 1;
        }
        continue;
      }
      if (code >= 0xdc00 && code <= 0xdfff) continue;
      output += text[i];
    }
    return output;
  }

  // 只保留各平台/各端都稳妥的字母、数字、空格与连字符；emoji、引号、标点、换行都会被去掉。
  function safePlaylistName(value) {
    const cleaned = stripLoneSurrogates(value)
      .normalize("NFKC")
      .replace(/[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]+/g, " ")
      .replace(/[^\p{L}\p{N} _-]+/gu, " ")
      .replace(/[\s_]+/g, " ")
      .trim();
    const short = Array.from(cleaned).slice(0, PLAYLIST_NAME_MAX).join("").replace(/^[\s_-]+|[\s_-]+$/g, "").trim();
    return short || FALLBACK_PLAYLIST_NAME;
  }

  function defaultPlaylistName() {
    const title = state.source && state.source.title ? state.source.title : "";
    if (state.result && state.result.manual) return MANUAL_PLAYLIST_NAME;
    if (!title) return FALLBACK_PLAYLIST_NAME;
    return safePlaylistName(title);
  }

  const UNSAFE_PLAYLIST_NAME_RE = /[\p{Cc}\p{Cf}\u2028\u2029\ufe00-\ufe0f\u{e0100}-\u{e01ef}]|["'`“”‘’＂＇]|[\u{1f000}-\u{1faff}]|[\u00a9\u00ae\u203c\u2049\u2122\u2139\u24c2\u20d0-\u20ff\u2190-\u21ff\u2300-\u23ff\u25a0-\u27bf\u2900-\u297f\u2b00-\u2bff\u3030\u303d\u3297\u3299]/u;

  // 手动输入不自动改写，只 trim；但 emoji/引号/控制符/超长名会让三平台直接拒绝，保存前明确拦截。
  function validateNewPlaylistName(name) {
    if (stripLoneSurrogates(name) !== name) {
      return "新歌单名称包含不完整或无法识别的字符，请删除后再保存";
    }
    const chars = Array.from(name);
    if (chars.length > PLAYLIST_NAME_MAX) {
      return `新歌单名称最多 ${PLAYLIST_NAME_MAX} 个字符（当前 ${chars.length} 个），请缩短后再保存`;
    }
    const bad = chars.find((ch) => UNSAFE_PLAYLIST_NAME_RE.test(ch));
    if (bad) {
      const code = bad.codePointAt(0).toString(16).toUpperCase().padStart(4, "0");
      return `新歌单名称不能包含 emoji、特殊符号、引号、换行或控制符（发现 U+${code}），请删除后再保存`;
    }
    return "";
  }

  function resetSaveUI() {
    state.saveSeq += 1;
    state.playlistSeq += 1;
    state.playlistSelected = "";
    $("saveSuccess").hidden = true;
    $("saveForm").hidden = false;
    $("saveLoginHint").hidden = true;
    setSaveError("");
    $("saveConfirmBtn").disabled = !!state.saving;
    $("saveConfirmBtn").textContent = state.saving ? "保存中…" : "保存";
    document.querySelectorAll('input[name="saveTarget"]').forEach((radio) => {
      radio.checked = radio.value === "new";
    });
    $("newPlaylistName").value = defaultPlaylistName();
    $("newPlaylistName").disabled = false;
    $("existingPlaylist").innerHTML = `<option value="">连接${platformInfo().name}后加载歌单…</option>`;
    $("existingPlaylist").disabled = true;
    $("savePlaylistLink").href = "#";
    $("savePlaylistLink").hidden = false;
    state.playlists = [];
    state.playlistsLoading = false;
    const actions = document.querySelector("#saveModal .modal-actions");
    if (actions) actions.hidden = false;
    updatePlatformChrome();
  }

  async function openSaveModal() {
    state.saveMode = "selection";
    state.allSaveEntries = state.songs
      .filter((song) => song.selected && getChosenCandidate(song))
      .map((song) => asTrack(getChosenCandidate(song)));
    if (!state.allSaveEntries.length) {
      showToast("请先勾选要保存的歌曲", true);
      return;
    }
    const availablePlatforms = Object.keys(PLATFORMS).filter((platform) =>
      state.allSaveEntries.some((entry) => (entry.platform || "netease") === platform));
    if (!availablePlatforms.includes(state.platform)) {
      state.platform = availablePlatforms[0];
      state.account = state.accounts[state.platform] || { logged_in: false, user_id: null, nickname: null, avatar: "" };
    }
    syncSaveEntries();
    resetSaveUI();
    $("saveConfirmBtn").disabled = true;
    openModal("saveModal");
    updateAccountUI();
    await refreshAccount(true, state.platform);
    applySaveAuthUI();
  }

  function syncSaveEntries() {
    const platform = state.platform;
    state.saveEntries = (state.allSaveEntries || [])
      .filter((entry) => (entry.platform || "netease") === platform);
    const info = platformInfo(platform);
    const count = state.saveEntries.length;
    const total = (state.allSaveEntries || []).length;
    let text = `本次将保存 <b>${count}</b> 首歌曲到${info.name}。`;
    if (!count) {
      text = `当前选中的歌曲没有${info.name}版本，请切换上方平台后再保存。`;
    } else if (total > count) {
      text += `（另有 ${total - count} 首属于其他平台，请切换平台后分别保存）`;
    }
    $("saveCount").innerHTML = text;
  }

  function applySaveAuthUI() {
    if (!$("saveModal").classList.contains("open") || !$("saveSuccess").hidden) return;
    const logged = !!state.account.logged_in;
    const hasSongs = (state.saveEntries || []).length > 0;
    $("saveLoginHint").hidden = logged;
    $("saveForm").hidden = !logged;
    $("saveConfirmBtn").disabled = !!state.saving || !logged || !hasSongs;
    if (logged) {
      loadPlaylists();
    } else {
      state.playlistSeq += 1;
      state.playlistSelected = "";
      state.playlists = [];
      state.playlistsLoading = false;
      $("existingPlaylist").innerHTML = `<option value="">连接${platformInfo().name}后加载歌单…</option>`;
      $("existingPlaylist").disabled = true;
    }
  }

  function fillPlaylistOptions(select, selectedValue = "") {
    if (!state.playlists.length) {
      select.innerHTML = '<option value="">还没有歌单，请选择「新建歌单」</option>';
      return;
    }
    select.innerHTML = '<option value="">选择要加入的歌单…</option>' + state.playlists.map((playlist) => (
      `<option value="${esc(String(playlist.id))}">${esc(playlist.name)}（${Number(playlist.track_count) || 0} 首）${playlist.subscribed ? " · 收藏" : ""}</option>`
    )).join("");
    if (selectedValue && state.playlists.some((playlist) => String(playlist.id) === selectedValue)) {
      select.value = selectedValue;
    }
  }

  async function loadPlaylists(silent = false) {
    const platform = state.platform;
    const info = platformInfo(platform);
    if (!state.account.logged_in || !$("saveModal").classList.contains("open")) return;
    const select = $("existingPlaylist");
    // 并发刷新时 select 已被占位项清空，用 state 记住用户在刷新前选中的歌单。
    if (!state.playlistsLoading) state.playlistSelected = select.value || "";
    const previousValue = state.playlistSelected || "";
    const seq = ++state.playlistSeq;
    state.playlistsLoading = true;
    select.innerHTML = '<option value="">正在加载歌单…</option>';
    select.disabled = true;
    try {
      const data = await api(`/api/${platform}/playlists`);
      if (seq !== state.playlistSeq || platform !== state.platform || !state.account.logged_in || !$("saveModal").classList.contains("open")) return;
      state.playlists = data.playlists || [];
      state.playlistsLoading = false;
      fillPlaylistOptions(select, previousValue);
      state.playlistSelected = select.value || "";
      updateSaveTargetUI();
    } catch (err) {
      if (seq !== state.playlistSeq || platform !== state.platform || !state.account.logged_in || !$("saveModal").classList.contains("open")) return;
      state.playlistsLoading = false;
      if (silent) {
        if (state.playlists.length) {
          fillPlaylistOptions(select, previousValue);
          state.playlistSelected = select.value || "";
        } else {
          select.innerHTML = '<option value="">加载歌单失败，请重新打开弹窗重试</option>';
          state.playlistSelected = "";
        }
        updateSaveTargetUI();
        return;
      }
      select.innerHTML = '<option value="">加载歌单失败，请重试</option>';
      state.playlistSelected = "";
      const message = `加载${info.name}歌单失败：${err.message}`;
      setSaveError(message, message);
    }
  }

  async function switchSavePlatform(platform) {
    if (!PLATFORMS[platform] || platform === state.platform) return;
    if (state.saving) {
      showToast("正在保存，请等待本次保存结束后再切换平台", true);
      return;
    }
    const nameDraft = $("newPlaylistName").value;
    state.platform = platform;
    state.account = state.accounts[platform] || { logged_in: false, user_id: null, nickname: null, avatar: "" };
    syncSaveEntries();
    resetSaveUI();
    $("saveConfirmBtn").disabled = true;
    if (nameDraft.trim()) $("newPlaylistName").value = nameDraft.trim();
    openModal("saveModal");
    updateAccountUI();
    await refreshAccount(true, platform);
    updateAccountUI();
    if (!$("saveModal").classList.contains("open")) return;
    applySaveAuthUI();
  }

  function updateSaveTargetUI() {
    const checked = document.querySelector('input[name="saveTarget"]:checked');
    const target = checked ? checked.value : "new";
    const select = $("existingPlaylist");
    $("newPlaylistName").disabled = target === "existing";
    if (target !== "existing") {
      select.disabled = true;
      return;
    }
    select.disabled = state.playlistsLoading || !state.playlists.length;
  }

  function inferSaveErrorStep(rawMessage, target) {
    const raw = String(rawMessage || "");
    if (/新建歌单|创建歌单|歌单创建|未返回歌单\s*ID|未获取到新歌单|AddPlaylist|PlaylistBaseWrite/i.test(raw)) return "新建歌单";
    if (/写入.*歌单|加入歌曲|加入.*歌单|加入失败|未确认添加|添加成功|AddSonglist|PlaylistDetailWrite|manipulate\/tracks/i.test(raw)) return "加入歌曲";
    if (/匹配|搜索不到|没有搜到|没有找到/.test(raw)) return "匹配歌曲";
    if (/登录|扫码|Cookie|授权|凭据|token/i.test(raw)) return "登录校验";
    if (/没有.*歌曲|没有选中|选中的歌曲/.test(raw)) return "校验歌曲";
    if (/无法连接/.test(raw)) return "连接服务";
    if (/超时|timeout/i.test(raw)) {
      return target === "new" ? "新建歌单/加入歌曲（超时，步骤未确定）" : "加入歌曲";
    }
    if (/酷狗云歌单/.test(raw)) return target === "new" ? "新建歌单" : "加入歌曲";
    return target === "new" ? "新建歌单/加入歌曲（步骤未确定）" : "加入歌曲";
  }

  // 只改 app.js，不改 HTML/CSS：失败时在错误文案下方动态插入复制按钮，方便真机回传原始错误。
  function ensureSaveErrorCopyButton() {
    let button = $("saveErrorCopyBtn");
    if (button) return button;
    button = document.createElement("button");
    button.type = "button";
    button.id = "saveErrorCopyBtn";
    button.className = "btn subtle small";
    button.textContent = "复制错误信息";
    button.style.marginTop = "8px";
    button.hidden = true;
    button.addEventListener("click", async () => {
      const text = button.dataset.copyText || "";
      if (!text) return;
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(text);
          showToast("已复制错误信息");
        } else {
          window.prompt("复制下面的错误信息：", text);
        }
      } catch (err) {
        window.prompt("复制失败，请手动复制错误信息：", text);
      }
    });
    const error = $("saveError");
    if (error) error.insertAdjacentElement("afterend", button);
    return button;
  }

  function setSaveError(message, copyText = "") {
    const error = $("saveError");
    if (error) error.textContent = message;
    const button = $("saveErrorCopyBtn") || (copyText ? ensureSaveErrorCopyButton() : null);
    if (!button) return;
    button.dataset.copyText = copyText;
    button.hidden = !copyText;
  }

  async function confirmSave() {
    if (state.saving) return;
    const platform = state.platform;
    const info = platformInfo();
    const entries = (state.saveEntries || []).filter((entry) => (entry.platform || "netease") === platform);
    if (!entries.length) {
      setSaveError(`当前选中的歌曲没有${info.name}版本，请切换平台后再保存`);
      return;
    }
    if (!state.account.logged_in) {
      setSaveError(`请先连接${info.name}账号`);
      return;
    }
    const checked = document.querySelector('input[name="saveTarget"]:checked');
    const target = checked ? checked.value : "new";
    let playlistId = null;
    let newName = null;
    let targetName = "";
    if (target === "existing") {
      // 保存失败后会在后台刷新歌单列表，刷新期间下拉框暂为加载占位，沿用刷新前的选择。
      const raw = $("existingPlaylist").value || state.playlistSelected || "";
      if (!raw) {
        setSaveError("请选择要加入的歌单");
        return;
      }
      playlistId = raw;
      const playlist = (state.playlists || []).find((item) => String(item.id) === playlistId);
      targetName = playlist ? playlist.name : "已有歌单";
    } else {
      newName = $("newPlaylistName").value.trim();
      if (!newName) {
        setSaveError("请给新歌单起个名字");
        $("newPlaylistName").focus();
        return;
      }
      const nameError = validateNewPlaylistName(newName);
      if (nameError) {
        setSaveError(`保存到${info.name}失败（新建歌单校验）：${nameError}`);
        $("newPlaylistName").focus();
        return;
      }
      targetName = newName;
    }
    const ids = entries.map((entry) => Number(entry.track_id ?? entry.id)).filter(Boolean);
    if (platform === "netease" && !ids.length) {
      setSaveError("没有可保存的歌曲");
      return;
    }
    if (platform !== "netease" && !entries.length) {
      setSaveError("没有可保存的歌曲");
      return;
    }
    const button = $("saveConfirmBtn");
    const saveSeq = ++state.saveSeq;
    state.saving = true;
    button.disabled = true;
    button.textContent = "保存中…";
    setSaveError("");
    try {
      let body;
      if (platform === "netease") {
        body = {
          platform,
          track_ids: ids,
          playlist_id: target === "existing" ? playlistId : null,
          new_playlist_name: target === "new" ? newName : null,
          cover_url: target === "new" ? ((state.source && state.source.pic) || null) : null,
        };
      } else {
        body = {
          platform,
          tracks: entries.map((entry) => ({
            id: entry.id,
            track_id: entry.track_id,
            platform: entry.platform,
            name: entry.name || "",
            artists: entry.artists || "",
            album: entry.album || "",
            ...(entry.type !== undefined ? { type: Number(entry.type) || 0 } : {}),
            ...(entry.mid ? { mid: entry.mid } : {}),
            ...(entry.album_id ? { album_id: entry.album_id } : {}),
            ...(entry.mix_song_id ? { mix_song_id: entry.mix_song_id } : {}),
            ...(entry.hash ? { hash: entry.hash } : {}),
            ...(entry.filename ? { filename: entry.filename } : {}),
            ...(entry.mv_id ? { mv_id: entry.mv_id } : {}),
            ...(entry.audio_id ? { audio_id: entry.audio_id } : {}),
            ...(entry.duration_ms ? { duration_ms: Number(entry.duration_ms) || 0 } : {}),
          })),
          playlist_id: target === "existing" ? playlistId : null,
          new_playlist_name: target === "new" ? newName : null,
          cover_url: null,
        };
      }
      const result = await api(`/api/${platform}/save`, {
        method: "POST",
        body,
      });
      if (!result || typeof result !== "object") {
        throw new Error("服务端未返回保存结果");
      }
      const isCurrent = saveSeq === state.saveSeq && platform === state.platform && $("saveModal").classList.contains("open");
      const total = entries.length;
      const added = Math.max(0, Number(result.added_count) || 0);
      const addError = result.add_error ? String(result.add_error) : "";
      const coverMessage = result.cover_message ? String(result.cover_message) : "";
      const unmatched = Array.isArray(result.unmatched) ? result.unmatched : [];
      const unmatchedNote = unmatched.length
        ? `；另有 ${unmatched.length} 首未在${info.name}匹配到，可到目标 App 手动补全`
        : "";
      const coverNote = coverMessage ? `；${coverMessage}` : "";
      if (added === 0) {
        let message;
        if (target === "new" && addError) {
          message = `保存到${info.name}失败（新建歌单成功，加入歌曲失败，成功加入 0/${total} 首；已新建歌单「${targetName}」）${unmatchedNote}${coverNote}\n服务端原始错误：${addError}\n请改选「加入已有歌单」后重试，避免重复新建`;
        } else if (addError) {
          message = `保存到${info.name}失败（加入歌曲，成功加入 0/${total} 首）${unmatchedNote}${coverNote}\n服务端原始错误：${addError}`;
        } else {
          message = `保存到${info.name}失败（加入歌曲）${target === "new" ? `：歌单「${targetName}」可能已创建，请刷新后确认` : ""}${unmatchedNote}${coverNote}\n服务端返回成功加入 0/${total} 首（未返回 add_error）`;
        }
        if (isCurrent) {
          $("saveSuccess").hidden = true;
          $("saveForm").hidden = false;
          $("saveLoginHint").hidden = true;
          const actions = document.querySelector("#saveModal .modal-actions");
          if (actions) actions.hidden = false;
          setSaveError(message, message);
          loadPlaylists(true);
        }
        showToast(target === "new" && addError
          ? `已新建${info.name}歌单，但加入歌曲失败`
          : `保存到${info.name}失败（加入歌曲）`, true);
        return;
      }
      const partial = !!addError || unmatched.length > 0 || !!coverMessage;
      let message = `已保存 ${added} 首到「${targetName}」`;
      if (addError) message += `；但部分歌曲加入失败：${addError}`;
      if (unmatched.length) message += unmatchedNote;
      if (coverMessage) message += coverNote;
      if (partial) message = `部分成功：${message}`;
      if (isCurrent) {
        $("saveForm").hidden = true;
        $("saveLoginHint").hidden = true;
        const actions = document.querySelector("#saveModal .modal-actions");
        if (actions) actions.hidden = true;
        $("saveSuccess").hidden = false;
        $("saveSuccessText").textContent = message;
        setSaveError("");
        if (result.url) {
          $("savePlaylistLink").href = result.url;
          $("savePlaylistLink").hidden = false;
        } else {
          $("savePlaylistLink").hidden = true;
        }
        loadPlaylists(true);
      }
      showToast(
        partial ? `部分完成：已保存 ${added} 首到${info.name}，请查看提示` : `已保存 ${added} 首到${info.name}歌单`,
        partial
      );
    } catch (err) {
      const raw = err && err.message ? String(err.message) : "服务端未返回错误信息";
      const step = inferSaveErrorStep(raw, target);
      const isCurrent = saveSeq === state.saveSeq && platform === state.platform && $("saveModal").classList.contains("open");
      const rawLabel = /^(无法连接|请求超时|服务端未返回保存结果)/.test(raw) ? "错误详情" : "服务端原始错误";
      let message = `保存到${info.name}失败（${step}）\n${rawLabel}：${raw}`;
      if (target === "new" && step === "加入歌曲") {
        message = `保存到${info.name}失败（新建歌单后加入歌曲失败，歌单「${targetName}」可能已创建）\n${rawLabel}：${raw}`;
      }
      if (isCurrent) {
        $("saveSuccess").hidden = true;
        $("saveForm").hidden = false;
        $("saveLoginHint").hidden = true;
        const actions = document.querySelector("#saveModal .modal-actions");
        if (actions) actions.hidden = false;
        setSaveError(message, message);
        loadPlaylists(true);
      }
      showToast(`保存到${info.name}失败（${step}）`, true);
    } finally {
      state.saving = false;
      button.disabled = !state.account.logged_in || (state.saveEntries || []).length === 0;
      button.textContent = "保存";
    }
  }

  // -------------------------------------------------------------------------
  // 搜索其他版本
  // -------------------------------------------------------------------------
  function updateSearchPlatformsHint(platforms) {
    const hint = $("searchPlatformsHint");
    if (!hint) return;
    const list = Array.isArray(platforms) ? platforms : selectedPlatforms();
    const names = list.map((platform) => platformInfo(platform).short).join("、");
    hint.textContent = names
      ? `本次只搜索：${names}。可在识歌页「匹配平台」调整后重开本窗口；每个结果都会标明所属平台。`
      : "当前没有勾选匹配平台。请先关闭这个窗口，在识歌页「匹配平台」中至少勾选一个平台，再点「搜其他版本」。";
  }

  function openSearchModal(index) {
    const song = state.songs[index];
    if (!song) return;
    state.searchSeq += 1;
    state.searchIndex = index;
    state.searchResults = [];
    $("searchInput").value = `${song.query_title || ""} ${song.query_artist || ""}`.trim();
    const platforms = selectedPlatforms();
    updateSearchPlatformsHint(platforms);
    $("searchResults").innerHTML = `<div class="search-loading">正在搜索${platforms.map((platform) => platformInfo(platform).short).join("、") || "所选平台"}…</div>`;
    openModal("searchModal");
    doSearch();
  }

  async function doSearch() {
    const songIndex = state.searchIndex;
    const seq = ++state.searchSeq;
    const button = $("searchGoBtn");
    const query = $("searchInput").value.trim();
    if (!query) {
      state.searchResults = [];
      button.disabled = false;
      $("searchResults").innerHTML = '<div class="search-empty">请输入歌名或歌手</div>';
      return;
    }
    const platforms = selectedPlatforms();
    if (!platforms.length) {
      state.searchResults = [];
      button.disabled = false;
      updateSearchPlatformsHint([]);
      $("searchResults").innerHTML = '<div class="search-empty">当前没有勾选匹配平台。请先关闭这个窗口，在识歌页「匹配平台」中至少勾选一个平台，再点「搜其他版本」。</div>';
      return;
    }
    const platformNames = platforms.map((platform) => platformInfo(platform).short).join("、");
    button.disabled = true;
    state.searchResults = [];
    $("searchResults").innerHTML = `<div class="search-loading">正在搜索${platformNames}…</div>`;
    try {
      const data = await api("/api/search?q=" + encodeURIComponent(query) + "&limit=8&platforms=" +
        encodeURIComponent(platforms.join(",")));
      if (seq !== state.searchSeq || songIndex !== state.searchIndex || !$("searchModal").classList.contains("open")) return;
      state.searchResults = data.results || [];
      const warnings = (Array.isArray(data.warnings) ? data.warnings : [])
        .map((text) => normalizeDiagnosticText(text))
        .filter(Boolean);
      const warningHtml = warnings.length
        ? `<div class="warnings search-warnings">${warnings.map((text) => `<div class="warning-line">${esc(text)}</div>`).join("")}</div>`
        : "";
      if (!state.searchResults.length) {
        $("searchResults").innerHTML = warningHtml +
          `<div class="search-empty">${esc(platformNames)} 都没有搜到结果。可以换个关键词（例如只保留歌名），或在识歌页勾选更多匹配平台后重试。</div>`;
        return;
      }
      $("searchResults").innerHTML = warningHtml + state.searchResults.map((candidate, index) => {
        const platformName = platformInfo(candidate.platform || "netease").name;
        const extra = [platformName, candidate.artists, candidate.album].filter(Boolean).join(" · ");
        return `<button class="search-item" data-action="pick-search" data-index="${index}">
          <span class="s-index">${index + 1}</span>
          <span class="s-main"><b>${esc(candidate.name || "未知歌曲")}</b><span>${esc(extra)}</span></span>
          <span class="chip platform">${esc(platformInfo(candidate.platform || "netease").short)}</span>
        </button>`;
      }).join("");
    } catch (err) {
      if (seq !== state.searchSeq || songIndex !== state.searchIndex || !$("searchModal").classList.contains("open")) return;
      const message = normalizeDiagnosticText(err && err.message) || "搜索失败，请稍后重试";
      $("searchResults").innerHTML = `<div class="search-empty">${esc(message)}</div>`;
    } finally {
      if (seq === state.searchSeq) button.disabled = false;
    }
  }

  function pickSearchResult(index) {
    const candidate = state.searchResults[index];
    const song = state.songs[state.searchIndex];
    if (!candidate || !song) return;
    const track = asTrack(candidate);
    const key = candidateKey(track);
    song.candidates = [track, ...(song.candidates || []).filter((item) => candidateKey(item) !== key)];
    song.chosenKey = key;
    song.selected = true;
    closeModal("searchModal");
    renderResult();
    showToast(`已更换候选：${track.name}（${platformInfo(track.platform).name}）`);
  }

  // -------------------------------------------------------------------------
  // 手动粘贴歌单文字
  // -------------------------------------------------------------------------
  function openTextModal() {
    if (state.busy) {
      showToast("当前有识别任务正在进行，请等它完成后再解析文字歌单", true);
      return;
    }
    state.parseSeq += 1;
    const parseBtn = $("parseTextBtn");
    if (parseBtn) {
      parseBtn.disabled = false;
      parseBtn.textContent = "解析并匹配";
    }
    $("textError").textContent = "";
    openModal("textModal");
    setTimeout(() => $("manualText").focus(), 60);
  }

  async function parseManualText() {
    if (state.busy) {
      $("textError").textContent = "当前有识别任务正在进行，请等它完成后再解析";
      return;
    }
    const text = $("manualText").value.trim();
    if (!text) {
      $("textError").textContent = "请先粘贴歌单文字（每行一首，可带时间戳）";
      return;
    }
    const seq = ++state.parseSeq;
    const token = state.jobToken;
    const button = $("parseTextBtn");
    button.disabled = true;
    button.textContent = "解析中…";
    $("textError").textContent = "";
    try {
      const platforms = selectedPlatforms();
      if (!platforms.length) {
        $("textError").textContent = "请先在识歌页勾选至少一个匹配平台";
        return;
      }
      const data = await api("/api/parse-text", { method: "POST", body: { text, platforms } });
      if (seq !== state.parseSeq || !$("textModal").classList.contains("open") || state.busy || token !== state.jobToken) return;
      if (!data.songs || !data.songs.length) {
        $("textError").textContent = data.warnings && data.warnings.length
          ? "歌曲解析成功，但所选平台搜索暂时受限：" + data.warnings.join("；")
          : "没有解析出歌曲，请检查格式：每行一首，可带 0:00 这样的时间戳。";
        return;
      }
      closeModal("textModal");
      clearJobWatchdog();
      if (state.jobTimer) {
        clearTimeout(state.jobTimer);
        state.jobTimer = null;
      }
      state.jobId = null;
      state.result = {
        manual: true,
        songs: data.songs,
        warnings: Array.isArray(data.warnings) ? data.warnings : [],
        platform_info: data.platform_info || {},
        platforms: data.platforms || platforms,
        parse_info: { source_label: "手动粘贴的歌单" },
        elapsed_seconds: null,
        video: null,
        mode_used: "text",
      };
      state.source = { bvid: "", title: "手动粘贴的歌单", pic: "", owner: "", duration: 0, url: null };
      state.songs = initSongs(data.songs);
      $("jobArea").innerHTML = "";
      renderResult();
      switchTab("recognize");
      showToast(`已解析 ${state.songs.length} 首歌，并匹配 ${platforms.length} 个平台`);
      setTimeout(() => {
        const area = $("resultArea");
        if (area && area.firstChild) area.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 60);
    } catch (err) {
      if (seq === state.parseSeq && $("textModal").classList.contains("open") && !state.busy && token === state.jobToken) {
        $("textError").textContent = err.message;
      }
    } finally {
      if (seq === state.parseSeq || !$("textModal").classList.contains("open")) {
        button.disabled = false;
        button.textContent = "解析并匹配";
      }
    }
  }

  // -------------------------------------------------------------------------
  // 事件
  // -------------------------------------------------------------------------
  async function handlePaste() {
    try {
      const text = await navigator.clipboard.readText();
      if (!text || !text.trim()) {
        showToast("剪贴板是空的", true);
        return;
      }
      $("bvInput").value = text.trim();
      updateStartBtn();
      showToast("已从剪贴板粘贴");
    } catch (err) {
      $("bvInput").focus();
      showToast(isTouchDevice() ? "请长按输入框，选择「粘贴」" : "浏览器不允许读取剪贴板，请直接按 Ctrl+V 粘贴", true);
    }
  }

  // -------------------------------------------------------------------------
  // 下载手机版（电脑端推荐最新独立版 APK）
  // -------------------------------------------------------------------------
  async function openMobileModal() {
    if (!$("mobileModal")) return;
    openModal("mobileModal");
    await loadMobileRelease();
  }

  async function loadMobileRelease() {
    const version = $("mobileApkVersion");
    const name = $("mobileApkName");
    const size = $("mobileApkSize");
    const button = $("mobileApkDownloadBtn");
    const errorText = $("mobileApkError");
    const qrWrap = $("mobileDownloadQr");
    const qrImg = $("mobileDownloadQrImg");
    const qrWait = $("mobileDownloadQrWait");
    const qrLabel = $("mobileDownloadQrLabel");
    const hint = $("mobileReleaseHint");
    const publicRow = $("mobilePublicRow");
    const publicLink = $("mobilePublicLink");
    const publicCopyBtn = $("mobilePublicCopyBtn");
    if (!version || !name || !size || !button || !errorText || !qrWrap || !qrImg || !qrWait) return;
    errorText.textContent = "";
    qrWrap.hidden = false;
    qrImg.hidden = true;
    qrImg.removeAttribute("src");
    qrWait.textContent = "正在生成下载二维码…";
    qrWait.classList.remove("hidden");
    const card = $("mobileReleaseCard");
    if (card) card.classList.remove("no-qr");
    state.mobileDownloadUrl = "";
    if (publicRow) publicRow.hidden = true;
    if (publicLink) {
      publicLink.removeAttribute("href");
      publicLink.textContent = "";
    }
    if (publicCopyBtn) publicCopyBtn.disabled = true;
    try {
      const info = await api("/api/mobile/apk");
      if (!info.ok) throw new Error(info.message || "最新安卓安装包尚未准备好");
      if (info.version) version.textContent = `版本 ${info.version}`;
      if (info.name) name.textContent = info.name;
      if (info.size_label) size.textContent = info.size_label;
      if (info.url) button.setAttribute("href", info.url);
      const isPublic = info.qr_mode === "public" && !!info.public_url;
      if (qrLabel) qrLabel.textContent = isPublic ? "手机扫码打开下载页" : "手机扫码直接下载";
      if (hint) {
        hint.textContent = isPublic
          ? "扫码打开下载页，按页面提示下载最新版到手机安装；手机与电脑的收藏、登录状态各自保存。"
          : "手机和电脑连接同一个 Wi-Fi 时可直接扫码；也可以先下载到电脑，把 APK 发送到手机安装。";
      }
      if (info.public_url) {
        state.mobileDownloadUrl = info.public_url;
        if (publicRow) publicRow.hidden = false;
        if (publicLink) {
          publicLink.href = info.public_url;
          publicLink.textContent = info.public_url;
        }
        if (publicCopyBtn) publicCopyBtn.disabled = false;
      }
      if (info.download_qr) {
        qrImg.onload = () => qrWait.classList.add("hidden");
        qrImg.onerror = () => {
          qrWait.textContent = "二维码加载失败";
          qrWait.classList.remove("hidden");
        };
        qrImg.hidden = false;
        qrImg.src = info.download_qr;
      } else {
        qrWrap.hidden = true;
        if (card) card.classList.add("no-qr");
      }
    } catch (error) {
      if (version.textContent.startsWith("正在")) version.textContent = "最新版";
      errorText.textContent = error.message || "无法读取最新安装包信息，请稍后重试";
      qrWait.textContent = "暂时无法读取";
      qrWait.classList.remove("hidden");
    }
  }

  async function loadMobileInfo() {
    const img = $("mobileQrImg");
    const wait = $("mobileQrWait");
    const urlText = $("mobileUrlText");
    const copyBtn = $("mobileCopyBtn");
    const errorText = $("mobileError");
    const hint = $("mobileHint");
    if (!img || !wait || !urlText || !copyBtn || !errorText || !hint) return;
    img.hidden = true;
    img.removeAttribute("src");
    wait.classList.remove("hidden");
    wait.textContent = "正在生成二维码…";
    urlText.textContent = "";
    errorText.textContent = "";
    copyBtn.disabled = true;
    state.mobileUrl = "";
    try {
      const info = await api("/api/mobile/info");
      if (!info.ok) throw new Error(info.message || "未检测到局域网地址");
      state.mobileUrl = info.url || "";
      urlText.textContent = info.url || "";
      copyBtn.disabled = !info.url;
      img.hidden = false;
      img.onload = () => wait.classList.add("hidden");
      img.onerror = () => {
        wait.textContent = "二维码加载失败";
        wait.classList.remove("hidden");
      };
      img.src = info.qr;
      const ips = Array.isArray(info.ips) ? info.ips : [];
      hint.textContent = ips.length > 1
        ? `检测到多个网络地址，当前优先使用 ${info.ips[0]}。如果手机打不开，请确认手机和电脑连接同一个 Wi-Fi，或检查电脑防火墙。`
        : "手机和电脑需要连接同一个 Wi-Fi；如果打不开，请检查 Windows 防火墙是否允许此程序。";
    } catch (error) {
      wait.textContent = "二维码生成失败";
      errorText.textContent = error.message || "无法获取手机访问地址";
    }
  }

  async function copyMobileUrl() {
    const text = state.mobileUrl || ($("mobileUrlText") ? $("mobileUrlText").textContent : "");
    if (!text) return;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        showToast("已复制手机浏览器访问链接");
      } else {
        window.prompt("复制下面的链接发送到手机：", text);
      }
    } catch (error) {
      showToast("复制失败，请手动选择链接复制", true);
    }
  }

  async function copyMobileDownloadUrl() {
    const text = state.mobileDownloadUrl || "";
    if (!text) return;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        showToast("已复制手机下载页链接");
      } else {
        window.prompt("复制下面的下载页链接发送到手机：", text);
      }
    } catch (error) {
      showToast("复制失败，请手动选择链接复制", true);
    }
  }

  function applyMode(mode) {
    if (!MODE_HINTS[mode]) return;
    state.mode = mode;
    document.querySelectorAll("#modeSeg button").forEach((item) => {
      item.classList.toggle("active", item.dataset.mode === mode);
    });
    const hint = $("modeHint");
    if (hint) hint.textContent = MODE_HINTS[mode] || "";
    if (mode === "audio") {
      const advanced = $("advancedBox");
      if (advanced) advanced.open = true;
    }
  }

  function handleDelegatedClick(event) {
    const el = event.target.closest("[data-action]");
    if (!el) return;
    const action = el.dataset.action;
    if (action === "rematch-job" || action === "retry-job") {
      prepareRematch();
    } else if (action === "retry-analyze") {
      startAnalyze();
    } else if (action === "retry-audio") {
      applyMode("audio");
      startAnalyze();
    } else if (action === "retry-text") {
      applyMode("text");
      startAnalyze();
    } else if (action === "open-login") {
      const platform = el.dataset.platform;
      openLoginModal(PLATFORMS[platform] ? platform : null);
    } else if (action === "cancel-job") {
      cancelAnalyzeJob();
    } else if (action === "history-filter") {
      const platform = el.dataset.historyFilter;
      state.historyPlatform = platform === "all" || PLATFORMS[platform] ? platform : "all";
      loadHistory();
    } else if (action === "select-none") {
      state.songs.forEach((song) => { song.selected = false; });
      renderResult();
    } else if (action === "open-save") {
      openSaveModal();
    } else if (action === "search-song") {
      openSearchModal(Number(el.dataset.index));
    } else if (action === "pick-search") {
      pickSearchResult(Number(el.dataset.index));
    } else if (action === "open-history") {
      openHistory(el.dataset.id);
    } else if (action === "go-recognize") {
      switchTab("recognize");
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  }

  function handleDelegatedChange(event) {
    const target = event.target;
    if (target.matches('[data-role="song-check"]')) {
      const index = Number(target.dataset.index);
      const song = state.songs[index];
      if (!song) return;
      song.selected = !!target.checked && !!song.chosenKey;
      renderResult();
    } else if (target.matches('[data-role="cand-select"]')) {
      const index = Number(target.dataset.index);
      const song = state.songs[index];
      if (!song) return;
      const raw = target.value;
      song.chosenKey = raw || null;
      song.selected = !!song.chosenKey;
      renderResult();
    } else if (target.matches('[data-role="select-all"]')) {
      const checked = !!target.checked;
      state.songs.forEach((song) => {
        if (song.chosenKey) song.selected = checked;
      });
      renderResult();
    }
  }

  function bindEvents() {
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    $("accountBtn").addEventListener("click", openLoginModal);
    $("modeSeg").addEventListener("click", (event) => {
      const btn = event.target.closest("button[data-mode]");
      if (!btn) return;
      applyMode(btn.dataset.mode);
    });
    $("bvInput").addEventListener("input", updateStartBtn);
    $("bvInput").addEventListener("keydown", (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === "Enter") startAnalyze();
    });
    $("pasteBtn").addEventListener("click", handlePaste);
    $("startBtn").addEventListener("click", startAnalyze);
    $("openTextBtn").addEventListener("click", openTextModal);
    $("refreshHistoryBtn").addEventListener("click", loadHistory);
    if ($("mobileBtn")) $("mobileBtn").addEventListener("click", openMobileModal);
    if ($("mobileRefreshBtn")) $("mobileRefreshBtn").addEventListener("click", loadMobileInfo);
    if ($("mobileCopyBtn")) $("mobileCopyBtn").addEventListener("click", copyMobileUrl);
    if ($("mobilePublicCopyBtn")) $("mobilePublicCopyBtn").addEventListener("click", copyMobileDownloadUrl);
    if ($("mobileBrowserDetails")) {
      $("mobileBrowserDetails").addEventListener("toggle", () => {
        if ($("mobileBrowserDetails").open) loadMobileInfo();
      });
    }

    document.querySelectorAll("[data-login-tab]").forEach((btn) => {
      btn.addEventListener("click", () => switchLoginTab(btn.dataset.loginTab));
    });
    document.querySelectorAll("[data-login-platform]").forEach((btn) => {
      btn.addEventListener("click", () => switchLoginPlatform(btn.dataset.loginPlatform));
    });
    $("refreshQrBtn").addEventListener("click", startQrLogin);
    $("cookieLoginBtn").addEventListener("click", loginWithCookie);
    $("logoutBtn").addEventListener("click", logoutAccount);

    $("saveOpenLoginBtn").addEventListener("click", () => {
      state.pendingSaveMode = state.saveMode;
      closeModal("saveModal");
      state.afterLogin = "save";
      openLoginModal(state.platform);
    });
    $("saveConfirmBtn").addEventListener("click", confirmSave);
    document.querySelectorAll("[data-save-platform]").forEach((btn) => {
      btn.addEventListener("click", () => switchSavePlatform(btn.dataset.savePlatform));
    });
    document.querySelectorAll('input[name="saveTarget"]').forEach((radio) => {
      radio.addEventListener("change", updateSaveTargetUI);
    });

    $("searchGoBtn").addEventListener("click", doSearch);
    $("searchInput").addEventListener("keydown", (event) => {
      if (event.key === "Enter") doSearch();
    });
    $("parseTextBtn").addEventListener("click", parseManualText);

    document.querySelectorAll("[data-close]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.close));
    });
    document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
      backdrop.addEventListener("mousedown", (event) => {
        if (event.target === backdrop) closeModal(backdrop.id);
      });
    });
    document.addEventListener("keydown", (event) => {
      const opened = Array.from(document.querySelectorAll(".modal-backdrop.open"));
      if (event.key === "Tab" && opened.length) {
        const top = opened[opened.length - 1];
        const focusables = Array.from(top.querySelectorAll(
          'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])'
        )).filter((el) => !el.closest("[hidden]") && (!el.getClientRects || el.getClientRects().length > 0));
        if (!focusables.length) {
          event.preventDefault();
          if (typeof top.focus === "function") top.focus();
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement;
        if (event.shiftKey && (active === first || !top.contains(active) || active === top)) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && (active === last || !top.contains(active) || active === top)) {
          event.preventDefault();
          first.focus();
        }
        return;
      }
      if (event.key !== "Escape") return;
      if (opened.length) closeModal(opened[opened.length - 1].id);
    });

    document.addEventListener("click", handleDelegatedClick);
    document.addEventListener("change", handleDelegatedChange);
  }

  async function init() {
    bindEvents();
    updateStartBtn();
    hydrateAppVersion();
    if (mobileKey && !isLocalHost) {
      try {
        await api("/api/session", { method: "POST" });
      } catch (err) {
        state.ready = false;
        if (!document.getElementById("authWall")) showToast(err.message, true);
        return;
      }
    }
    await refreshAllAccounts(true);
    state.ready = true;
  }

  async function hydrateAppVersion() {
    try {
      const response = await fetch("/api/health", { cache: "no-store" });
      if (!response.ok) return;
      const info = await response.json();
      if (!info || !info.version) return;
      document.querySelectorAll("[data-app-version]").forEach((node) => {
        node.textContent = String(info.version);
      });
    } catch (error) {
      // 保留页面上的静态版本号作为兜底。
    }
  }

  // -------------------------------------------------------------------------
  // Android 外壳桥接：分享识歌、返回键、亮屏恢复
  // -------------------------------------------------------------------------
  window.BiliSongApp = {
    fillAndAnalyze(text) {
      if (!state.ready) return false;
      const value = String(text ?? "").trim();
      if (!value) return true;
      document.querySelectorAll(".modal-backdrop.open").forEach((modal) => closeModal(modal.id));
      switchTab("recognize");
      $("bvInput").value = value;
      updateStartBtn();
      $("bvInput").blur();
      if (state.busy) {
        showToast("当前有识别任务，分享内容已填入输入框", true);
        return true;
      }
      startAnalyze();
      return true;
    },
    handleBack() {
      const opened = Array.from(document.querySelectorAll(".modal-backdrop.open"));
      if (opened.length) {
        closeModal(opened[opened.length - 1].id);
        return true;
      }
      if (state.activeTab !== "recognize") {
        switchTab("recognize");
        window.scrollTo({ top: 0 });
        return true;
      }
      return false;
    },
    refreshFromResume() {
      if (!state.ready) return;
      refreshAllAccounts(true);
      if (state.activeTab === "history") {
        loadHistory();
      }
    },
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
