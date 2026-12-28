/* resona Iceberg macOS Mini Music App — Full-Width Blue/Green Pro Waveform, A-B Segment Loop, Unified Context Sidebar */

(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const DICT = window.RESONA_I18N || {};

  let currentLang = "en";
  let currentTheme = document.documentElement.getAttribute("data-theme") || "light";
  let activeVizMode = localStorage.getItem("resona_viz_mode") === "spectrogram" ? "spectrogram" : "waveform";
  let activeInputSource = "upload"; // "upload" | "system" | "mic"
  let activeMode = "identify"; // "identify" | "tracklist" (sub-config of upload)
  let activeScope = "all"; // "all" | "range" (sub-config of upload)
  let activeJobId = null;
  let activeLiveId = null;
  let activeJobData = null;
  let activeBatchData = null;
  let activeSSE = null;
  let activeBatchTimer = null;
  let pendingBatchTargets = [];
  let pendingAutoplayJobId = null;
  let libraryJobs = [];
  let liveSidebarItems = []; // Every recording, imported file, previewed URL, submitting/resolving audio
  const liveProgressByJob = new Map();
  const waveformCache = new Map(); // URL -> { pos, neg, rms, speech, duration, ... }
  let apiKey = localStorage.getItem("resona_api_key") || "";

  // Homepage Live Music Sources Rail state (toggleable cloud/clue/local-folder sources + live race states)
  let disabledSources = new Set(
    (() => {
      try {
        const raw = JSON.parse(localStorage.getItem("resona_disabled_sources") || "[]");
        return Array.isArray(raw) ? raw : [];
      } catch (_) {
        return [];
      }
    })()
  );
  const liveSourceStates = new Map(); // source_id -> { state, title, artist, match_pct, match_start, detail }
  const indexingDirs = new Set(); // dir_path currently indexing
  let poppedHitSourceId = null; // Prevents re-triggering pop animation on unrelated sibling state updates

  // Top Input Audio Waveform state (Fixed GREEN, whole-clip playback only, no internal seek/drag)
  let waveData = null; // { pos, neg, rms, speech, duration }
  let waveSilenceGaps = [];
  let waveBaseOffset = 0;
  let waveSampleRate = 0;
  let waveChannels = 0;
  let waveRmsDb = null;
  let waveSpeechRatio = null;
  let wavePlayheadRaf = null;
  let waveHasStarted = false;

  // Live Recording state (Playback audio & Microphone)
  const REC_MAX_SEC = 12;
  let recActive = false;
  let recKind = null; // "tab" | "mic"
  let recRawStream = null;
  let recMediaRecorder = null;
  let recChunks = [];
  let recAudioCtx = null;
  let recAnalyser = null;
  let recRaf = null;
  let recTimerInterval = null;
  let recStartMs = 0;
  let recShouldSubmit = false;
  let recHistoryLevels = [];

  // Bottom Full-Width Music Player Dock state (BLUE full track + GREEN matched span + Draw-to-Loop Segment)
  const dockAudio = new Audio();
  dockAudio.preload = "metadata";
  dockAudio.volume = 0.88;
  let dockWaveData = null;
  let dockWaveHoverRatio = -1;
  let dockWaveRaf = null;
  let dockCutStart = null; // Active A-B segment start (sec), null = full song
  let dockCutEnd = null;   // Active A-B segment end (sec), null = full song
  let dockDragActive = false;
  let dockDragMoved = false;
  let dockDragStartX = 0;
  let dockDragAnchorSec = 0;
  let dockDraftStart = null;
  let dockDraftEnd = null;
  let dockState = {
    jobId: null,
    title: "",
    artist: "",
    artworkUrl: null,
    sourceMode: "track", // "track" | "clip"
    trackUrl: "",
    clipUrl: "",
    trackWaveUrl: "",
    clipWaveUrl: "",
    downloadTrackUrl: "",
    downloadClipUrl: "",
    matchStart: null,
    matchEnd: null,
    durationHint: 0,
    clipDurationHint: 0,
    loading: false,
    loop: false,
    pendingSeek: null,
  };

  const PLAY_SVG = `<svg class="ic" style="width:13px;height:13px;fill:currentColor;stroke:none;margin-left:1.5px;" viewBox="0 0 24 24"><polygon points="6 4 20 12 6 20 6 4"/></svg>`;
  const PAUSE_SVG = `<svg class="ic" style="width:13px;height:13px;fill:currentColor;stroke:none;" viewBox="0 0 24 24"><rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/></svg>`;
  const NOTE_SVG = `<svg class="ic" viewBox="0 0 24 24"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>`;

  // --- Localization ---
  function normalizeLang(raw) {
    const candidate = (!raw || raw === "auto") ? (navigator.language || "en") : String(raw).trim();
    if (DICT[candidate]) return candidate;
    const low = candidate.toLowerCase();
    if (low.startsWith("zh-tw") || low.startsWith("zh-hk") || low.startsWith("zh-mo") || low.startsWith("zh-hant")) {
      return "zh-TW";
    }
    if (low.startsWith("zh")) return "zh-CN";
    const base = low.split("-")[0];
    if (DICT[base]) return base;
    return "en";
  }

  function t(key) {
    if (DICT[currentLang] && DICT[currentLang][key] !== undefined) return DICT[currentLang][key];
    if (DICT.en && DICT.en[key] !== undefined) return DICT.en[key];
    return key;
  }

  function syncModeCopy() {
    const isSong = activeMode === "identify";
    $("targetInput").placeholder = t(isSong ? "placeholderSong" : "placeholderTracklist");
    if (!isSong) clearPendingBatch();
    if (isSong && pendingBatchTargets.length >= 2) {
      $("startActionBtn").textContent = `${t("btnQueueBatch")} (${pendingBatchTargets.length})`;
    } else {
      $("startActionBtn").textContent = t(isSong ? "btnIdentify" : "btnScan");
    }
  }

  function syncScopeUI() {
    const isRange = activeScope === "range";
    $("scopeAllBtn").classList.toggle("active", !isRange);
    $("scopeRangeBtn").classList.toggle("active", isRange);
    $("rangeInput").classList.toggle("hidden", !isRange);
  }

  function applyI18n(lang, persist = false) {
    currentLang = normalizeLang(lang);
    document.documentElement.lang = currentLang;
    $("langSelect").value = currentLang;
    if (persist) {
      localStorage.setItem("resona_lang", currentLang);
      fetch("/api/v1/config", {
        method: "PUT",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ lang: currentLang }),
      }).catch(() => {});
    }

    document.querySelectorAll("[data-i18n]").forEach((el) => {
      el.textContent = t(el.dataset.i18n);
    });
    document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
      el.placeholder = t(el.dataset.i18nPlaceholder);
    });
    document.querySelectorAll("[data-i18n-title]").forEach((el) => {
      el.title = t(el.dataset.i18nTitle);
    });

    // Synchronize both Top-Left Sidebar Logo and Center Title Logo with the active locale
    const logoMain = t("logoMain");
    const logoSub = t("logoSub");
    const logoScript = t("logoScript") === "latin" ? "latin" : "cjk";
    const hasSub = Boolean(logoSub);
    $("heroLogoMain").textContent = logoMain;
    $("heroLogoSub").textContent = logoSub;
    $("heroLogoSub").classList.toggle("hidden", !hasSub);
    $("brandMain").textContent = logoMain;
    $("brandSub").textContent = logoSub;
    $("brandSub").classList.toggle("hidden", !hasSub);
    $("heroLogoLockup").setAttribute("data-script", logoScript);
    $("brandMark").setAttribute("data-script", logoScript);
    const ariaBrand = hasSub ? `${logoMain} ${logoSub}` : logoMain;
    $("heroLogoLockup").setAttribute("aria-label", ariaBrand);
    $("brandMark").setAttribute("aria-label", ariaBrand);
    document.title = t("pageTitle");

    syncModeCopy();
    renderSourceRail();
    renderWaveAnalysisPills();
    updateDockUI();
    if (pendingBatchTargets.length >= 2) {
      showChip(`${t("batchReadyPrefix")} ${pendingBatchTargets.length} ${t("batchReadySuffix")}`);
    }
    if (activeBatchData) renderBatch(activeBatchData);
    else if (activeJobData) renderJob(activeJobData);
    refreshHealth();
    refreshHistory();
  }

  $("langSelect").addEventListener("change", (e) => applyI18n(e.target.value, true));

  // --- Theme (Light / Dark) ---
  function applyTheme(theme, persist = false) {
    currentTheme = theme === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", currentTheme);
    $("themeIconSun").classList.toggle("hidden", currentTheme === "dark");
    $("themeIconMoon").classList.toggle("hidden", currentTheme === "light");
    if (persist) {
      localStorage.setItem("resona_theme", currentTheme);
      fetch("/api/v1/config", {
        method: "PUT",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ theme: currentTheme }),
      }).catch(() => {});
    }
    drawMainWaveform();
    drawDockWaveform();
  }

  $("themeToggleBtn").addEventListener("click", () => {
    applyTheme(currentTheme === "dark" ? "light" : "dark", true);
  });

  // --- API & Formatting Helpers ---
  function authHeaders(extra = {}) {
    const h = { ...extra };
    if (apiKey) h["Authorization"] = `Bearer ${apiKey}`;
    return h;
  }

  function withKeyQuery(url) {
    if (!apiKey || !url) return url;
    return `${url}${url.includes("?") ? "&" : "?"}api_key=${encodeURIComponent(apiKey)}`;
  }

  async function apiFetch(url, opts = {}) {
    const res = await fetch(url, { ...opts, headers: authHeaders(opts.headers || {}) });
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const j = await res.json();
        detail = j.detail || detail;
      } catch (_) {}
      throw new Error(detail);
    }
    return res.json();
  }

  function fmtTime(sec) {
    const s = Math.max(0, Number(sec) || 0);
    const m = Math.floor(s / 60);
    const rem = (s - m * 60).toFixed(2).padStart(5, "0");
    return `${String(m).padStart(2, "0")}:${rem}`;
  }

  function fmtShort(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function deriveArtworkUrl(url) {
    if (!url) return null;
    const m = String(url).match(/(?:youtube\.com\/watch\?[^#]*v=|youtu\.be\/|youtube\.com\/shorts\/)([A-Za-z0-9_-]{11})/);
    // WHY: mqdefault.jpg (320x180) is native 16:9 with zero black letterbox bars, unlike hqdefault.jpg (4:3).
    return m ? `https://i.ytimg.com/vi/${m[1]}/mqdefault.jpg` : null;
  }

  function showChip(text) {
    const chip = $("uploadChip");
    chip.textContent = text;
    chip.classList.remove("hidden");
  }

  function hideChip() {
    $("uploadChip").classList.add("hidden");
  }

  function updateStageLayout() {
    const hasResult = !$("resultCard").classList.contains("hidden");
    const waveOpen = !$("waveBox").classList.contains("hidden");
    const active = hasResult || waveOpen;
    $("stageInner").classList.toggle("centered", !active);
    $("heroHead").classList.toggle("compact", active);
  }

  // --- Primary 3-Way Input Source Tabs (Upload File | System Audio | Microphone) ---
  function setInputSource(src) {
    if (!["upload", "system", "mic"].includes(src)) src = "upload";
    activeInputSource = src;
    document.querySelectorAll("[data-input-source]").forEach((btn) => {
      const isAct = btn.dataset.inputSource === src;
      btn.classList.toggle("active", isAct);
      btn.setAttribute("aria-selected", isAct ? "true" : "false");
    });
    $("panelUpload").classList.toggle("hidden", src !== "upload");
    $("panelSystem").classList.toggle("hidden", src !== "system");
    $("panelMic").classList.toggle("hidden", src !== "mic");
  }

  document.querySelectorAll("[data-input-source]").forEach((btn) => {
    btn.addEventListener("click", () => setInputSource(btn.dataset.inputSource));
  });

  // --- Mode & Scope Switching (Sub-configs of Upload File) ---
  document.querySelectorAll("[data-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeMode = btn.dataset.mode;
      document.querySelectorAll("[data-mode]").forEach((b) => b.classList.toggle("active", b === btn));
      syncModeCopy();
      updateStageLayout();
    });
  });

  document.querySelectorAll("[data-scope]").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeScope = btn.dataset.scope;
      syncScopeUI();
      if (activeScope === "range") {
        $("rangeInput").focus();
      }
    });
  });

  // --- Auto-Batch Detection on Multi-Line Paste ---
  const TARGET_LINE_RE = /(https?:\/\/\S+|\bBV[0-9A-Za-z]{10}\b|^upload:[a-f0-9]{8,32}$)/i;

  function extractMultiTargets(rawText) {
    return String(rawText || "")
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter((l) => l && TARGET_LINE_RE.test(l));
  }

  function clearPendingBatch() {
    if (!pendingBatchTargets.length) return;
    pendingBatchTargets = [];
    hideChip();
  }

  $("targetInput").addEventListener("paste", (e) => {
    if (activeMode !== "identify") return;
    const raw = (e.clipboardData || window.clipboardData)?.getData("text") || "";
    const targets = extractMultiTargets(raw);
    if (targets.length >= 2) {
      e.preventDefault();
      pendingBatchTargets = targets;
      $("targetInput").value = `${targets[0]} (+${targets.length - 1})`;
      showChip(`${t("batchReadyPrefix")} ${targets.length} ${t("batchReadySuffix")}`);
      syncModeCopy();
    }
  });

  $("targetInput").addEventListener("input", () => {
    if (pendingBatchTargets.length) {
      clearPendingBatch();
      syncModeCopy();
    }
    if (liveSourceStates.size && !activeSSE) {
      clearLiveSourceStates();
    }
  });

  // --- API Key Modal ---
  $("apiKeyBtn").addEventListener("click", () => {
    $("apiKeyInput").value = apiKey;
    $("apiKeyModal").classList.remove("hidden");
  });
  $("apiKeyCancel").addEventListener("click", () => $("apiKeyModal").classList.add("hidden"));
  $("apiKeySave").addEventListener("click", () => {
    apiKey = $("apiKeyInput").value.trim();
    if (apiKey) localStorage.setItem("resona_api_key", apiKey);
    else localStorage.removeItem("resona_api_key");
    $("apiKeyModal").classList.add("hidden");
    refreshHealth();
    refreshHistory();
  });

  // --- Settings Sheet (Local Reference Library & ACRCloud Engine) ---
  let settingsState = {
    allowLocalPaths: true,
    localLibrary: { configured_dirs: [], total_tracks: 0, counts_by_dir: {} },
    acrcloud: { configured: false, host: "", has_key: false, has_secret: false, via_env: false },
  };

  function persistDisabledSources() {
    try {
      localStorage.setItem("resona_disabled_sources", JSON.stringify(Array.from(disabledSources)));
    } catch (_) {}
  }

  function clearLiveSourceStates() {
    liveSourceStates.clear();
    poppedHitSourceId = null;
    renderSourceRail();
  }

  function folderDisplayName(dirPath) {
    const clean = String(dirPath || "").replace(/[\\/]+$/, "");
    const parts = clean.split(/[\\/]/).filter(Boolean);
    return parts.length ? parts[parts.length - 1] : clean || "Folder";
  }

  function getEnabledSourceSelection() {
    const cloudOrder = ["shazam", "ncm", "audd"];
    if (settingsState.acrcloud && settingsState.acrcloud.configured) {
      cloudOrder.push("acrcloud");
    }
    const engines = cloudOrder.filter((id) => !disabledSources.has(id));
    const clues = !disabledSources.has("clues");
    const dirs = settingsState.allowLocalPaths
      ? ((settingsState.localLibrary && settingsState.localLibrary.configured_dirs) || []).filter(
          (d) => !disabledSources.has(`local:${d}`)
        )
      : [];
    return {
      engines,
      clues,
      libraryDirs: dirs,
      offline: engines.length === 0 && !clues,
    };
  }

  function seedLiveSourceStatesForSearch(targetStr) {
    liveSourceStates.clear();
    poppedHitSourceId = null;
    const sel = getEnabledSourceSelection();
    const looksUrl = /https?:\/\/|\bBV[0-9A-Za-z]{10}\b/i.test(String(targetStr || ""));
    for (const eng of sel.engines) {
      liveSourceStates.set(eng, { source_id: eng, kind: "engine", state: "searching" });
    }
    if (sel.clues) {
      liveSourceStates.set("clues", {
        source_id: "clues",
        kind: "clues",
        state: looksUrl ? "searching" : "skipped",
        detail: looksUrl ? "" : "url_only",
      });
    }
    for (const d of sel.libraryDirs) {
      const sid = `local:${d}`;
      liveSourceStates.set(sid, { source_id: sid, kind: "local", state: "searching" });
    }
    renderSourceRail();
  }

  async function indexAndMountLocalFolder(dirPath) {
    if (!dirPath) return;
    disabledSources.delete(`local:${dirPath}`);
    persistDisabledSources();
    indexingDirs.add(dirPath);
    renderSourceRail();
    try {
      const idxRes = await apiFetch("/api/v1/library/index", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ dir_path: dirPath }),
      });
      if (idxRes.library) settingsState.localLibrary = idxRes.library;
    } catch (err) {
      alert(err.message);
    } finally {
      indexingDirs.delete(dirPath);
      renderSourceRail();
    }
  }

  async function pickAndAddLocalFolder() {
    if (!settingsState.allowLocalPaths) return;
    const addBtn = $("addFolderSourceBtn");
    if (addBtn) addBtn.disabled = true;
    try {
      const res = await apiFetch("/api/v1/library/pick-folder", { method: "POST" });
      if (res.unsupported) {
        // Fallback on non-desktop/headless hosts without native picker: show inline path input right under the rail
        const row = $("inlineAddLibRow");
        if (row) {
          row.classList.remove("hidden");
          setTimeout(() => $("inlineLibDirInput") && $("inlineLibDirInput").focus(), 40);
        }
        return;
      }
      if (res.cancelled || !res.dir_path) return;
      if (res.library) settingsState.localLibrary = res.library;
      await indexAndMountLocalFolder(res.dir_path);
    } catch (err) {
      alert(err.message);
    } finally {
      if (addBtn) addBtn.disabled = false;
    }
  }

  async function reindexLocalFolderSource(dirPath) {
    if (!dirPath || indexingDirs.has(dirPath)) return;
    indexingDirs.add(dirPath);
    renderSourceRail();
    try {
      const res = await apiFetch("/api/v1/library/index", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ dir_path: dirPath }),
      });
      if (res.library) settingsState.localLibrary = res.library;
    } catch (err) {
      alert(err.message);
    } finally {
      indexingDirs.delete(dirPath);
      renderSourceRail();
    }
  }

  async function removeLocalFolderSource(dirPath) {
    try {
      const res = await apiFetch("/api/v1/library/remove", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ dir_path: dirPath }),
      });
      settingsState.localLibrary = res.library || settingsState.localLibrary;
      disabledSources.delete(`local:${dirPath}`);
      liveSourceStates.delete(`local:${dirPath}`);
      persistDisabledSources();
      renderSourceRail();
    } catch (err) {
      alert(err.message);
    }
  }

  async function submitInlineLocalFolder() {
    const inp = $("inlineLibDirInput");
    const btn = $("inlineLibAddBtn");
    const dirPath = inp ? inp.value.trim() : "";
    if (!dirPath) return;
    if (btn) btn.disabled = true;
    try {
      await indexAndMountLocalFolder(dirPath);
      if (inp) inp.value = "";
      if ($("inlineAddLibRow")) $("inlineAddLibRow").classList.add("hidden");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  if ($("inlineLibAddBtn")) $("inlineLibAddBtn").addEventListener("click", submitInlineLocalFolder);
  if ($("inlineLibDirInput")) {
    $("inlineLibDirInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") submitInlineLocalFolder();
      if (e.key === "Escape" && $("inlineAddLibRow")) $("inlineAddLibRow").classList.add("hidden");
    });
  }
  if ($("inlineLibCloseBtn")) {
    $("inlineLibCloseBtn").addEventListener("click", () => {
      if ($("inlineAddLibRow")) $("inlineAddLibRow").classList.add("hidden");
    });
  }

  function renderSourceRail() {
    const rail = $("sourceRail");
    if (!rail) return;

    const acrReady = Boolean(settingsState.acrcloud && settingsState.acrcloud.configured);
    const lib = settingsState.localLibrary || {};
    const dirs = settingsState.allowLocalPaths ? (lib.configured_dirs || []) : [];
    const counts = lib.counts_by_dir || {};

    const builtinDefs = [
      { id: "shazam", label: t("srcShazam"), kind: "engine", configured: true },
      { id: "ncm", label: t("srcNcm"), kind: "engine", configured: true },
      { id: "audd", label: t("srcAudd"), kind: "engine", configured: true },
      { id: "acrcloud", label: t("srcAcrcloud"), kind: "engine", configured: acrReady },
      { id: "clues", label: t("srcClues"), kind: "clues", configured: true },
    ];

    const folderIcon = `<svg class="ic src-pill-ic" viewBox="0 0 24 24"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>`;
    const plusIcon = `<svg class="ic src-pill-ic" viewBox="0 0 24 24"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>`;

    function buildPillHtml(item) {
      const live = liveSourceStates.get(item.id);
      const isIndexing = item.dirPath && indexingDirs.has(item.dirPath);
      const isDisabled = disabledSources.has(item.id);
      let cls = "src-pill";
      let resultHtml = "";
      let tooltip = item.dirPath ? `${item.dirPath}\n${t("srcToggleHint")}` : t("srcToggleHint");

      if (isIndexing) {
        cls += " is-indexing";
        resultHtml = `<span class="src-pill-result">${esc(t("localLibScanning"))}</span>`;
      } else if (!item.configured) {
        cls += " is-unconfigured";
        tooltip = t("srcClickConfig");
      } else if (live) {
        const st = live.state;
        if (st === "searching") {
          cls += " is-searching";
          tooltip = t("srcSearching");
        } else if (st === "verifying") {
          cls += " is-verifying";
          const candTxt = live.title || t("srcVerifying");
          resultHtml = `<span class="src-pill-result">${esc(candTxt)}</span>`;
          tooltip = `${t("srcVerifying")} ${live.title || ""}`.trim();
        } else if (st === "hit") {
          cls += " is-hit";
          const pctStr = live.match_pct != null ? ` ${live.match_pct}%` : "";
          const hitTxt = `${live.title || ""}${pctStr}`.trim();
          if (hitTxt) resultHtml = `<span class="src-pill-result">${esc(hitTxt)}</span>`;
          tooltip = live.artist ? `${live.title} — ${live.artist}` : (live.title || "");
        } else if (st === "miss") {
          cls += " is-miss";
          tooltip = t("srcMissed");
        } else if (st === "skipped") {
          cls += " is-skipped";
          tooltip = live.detail === "url_only" ? t("srcUrlOnly") : t("srcSkipped");
        } else if (st === "error") {
          cls += " is-error";
          tooltip = live.detail || t("statusFailed");
        }
      } else if (isDisabled) {
        cls += " is-disabled";
      }

      const countHtml =
        item.dirPath && !isIndexing && (!live || live.state !== "hit")
          ? `<span class="src-pill-count mono">${counts[item.dirPath] || 0}</span>`
          : "";
      const reindexHtml =
        item.dirPath && !isIndexing
          ? `<span class="src-pill-act" role="button" tabindex="-1" data-reindex-folder="${esc(item.dirPath)}" title="${esc(t("srcReindexTitle"))}">↻</span>`
          : "";
      const rmHtml = item.dirPath
        ? `<span class="src-pill-rm" role="button" tabindex="-1" data-rm-folder="${esc(item.dirPath)}" title="Remove">✕</span>`
        : "";
      const popStyle =
        live && live.state === "hit" && poppedHitSourceId === item.id ? "" : (live && live.state === "hit" ? "animation:none;" : "");

      return `
        <button type="button" class="${cls}" data-source-id="${esc(item.id)}" ${item.dirPath ? `data-dir-path="${esc(item.dirPath)}"` : ""} data-configured="${item.configured ? "1" : "0"}" title="${esc(tooltip)}" ${popStyle ? `style="${popStyle}"` : ""}>
          <span class="src-indicator" aria-hidden="true"></span>
          ${item.dirPath ? folderIcon : ""}
          <span class="src-pill-name">${esc(item.label)}</span>
          ${countHtml}
          ${resultHtml}
          ${reindexHtml}
          ${rmHtml}
        </button>
      `;
    }

    const parts = builtinDefs.map(buildPillHtml);
    if (settingsState.allowLocalPaths) {
      parts.push(`<span class="src-divider" aria-hidden="true"></span>`);
      for (const d of dirs) {
        parts.push(
          buildPillHtml({
            id: `local:${d}`,
            label: folderDisplayName(d),
            kind: "local",
            configured: true,
            dirPath: d,
          })
        );
      }
      parts.push(`
        <button type="button" class="src-pill src-pill-add" id="addFolderSourceBtn" title="${esc(t("srcAddFolderTitle"))}">
          ${plusIcon}
          <span>${esc(t("srcAddFolder"))}</span>
        </button>
      `);
    }

    rail.innerHTML = parts.join("");

    // Bind toggle / configure / hit-play on each source pill
    rail.querySelectorAll("[data-source-id]").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        if (ev.target && ev.target.closest && (ev.target.closest("[data-rm-folder]") || ev.target.closest("[data-reindex-folder]"))) return;
        const sid = btn.dataset.sourceId;
        const configured = btn.dataset.configured === "1";
        if (!configured && sid === "acrcloud") {
          openSettingsModal().then(() => {
            setTimeout(() => $("acrHostInput") && $("acrHostInput").focus(), 60);
          });
          return;
        }
        const live = liveSourceStates.get(sid);
        // Clicking the green winning source jumps/plays its verified match directly in the dock!
        if (live && live.state === "hit" && activeJobData && activeJobData.status === "succeeded") {
          const seekTo = live.match_start != null ? Number(live.match_start) : 0;
          prepareDockForJob(activeJobData, true, seekTo, "track");
          return;
        }
        // Otherwise toggle source on/off for next search
        if (disabledSources.has(sid)) disabledSources.delete(sid);
        else disabledSources.add(sid);
        liveSourceStates.delete(sid);
        persistDisabledSources();
        renderSourceRail();
      });
    });

    rail.querySelectorAll("[data-reindex-folder]").forEach((reEl) => {
      reEl.addEventListener("click", (ev) => {
        ev.stopPropagation();
        ev.preventDefault();
        const dp = reEl.dataset.reindexFolder;
        if (dp) reindexLocalFolderSource(dp);
      });
    });

    rail.querySelectorAll("[data-rm-folder]").forEach((rmEl) => {
      rmEl.addEventListener("click", (ev) => {
        ev.stopPropagation();
        ev.preventDefault();
        const dp = rmEl.dataset.rmFolder;
        if (dp) removeLocalFolderSource(dp);
      });
    });

    const addBtn = $("addFolderSourceBtn");
    if (addBtn) {
      addBtn.addEventListener("click", () => pickAndAddLocalFolder());
    }
  }

  function renderSettingsSheet() {
    const acr = settingsState.acrcloud || {};
    const badge = $("acrStatusBadge");
    badge.textContent = acr.configured ? t("acrReady") : t("acrNotSet");
    badge.classList.toggle("active", Boolean(acr.configured));
    if (acr.host && !$("acrHostInput").value) {
      $("acrHostInput").value = acr.host;
    }
    $("acrKeyInput").placeholder = acr.has_key ? t("acrSavedPh") : t("acrKeyPh");
    $("acrSecretInput").placeholder = acr.has_secret ? t("acrSavedPh") : t("acrSecretPh");
  }

  async function openSettingsModal() {
    $("acrMsg").textContent = "";
    $("acrKeyInput").value = "";
    $("acrSecretInput").value = "";
    $("settingsModal").classList.remove("hidden");
    try {
      const cfg = await apiFetch("/api/v1/config");
      settingsState.allowLocalPaths = cfg.allow_local_paths !== false;
      settingsState.localLibrary = cfg.local_library || settingsState.localLibrary;
      settingsState.acrcloud = (cfg.config && cfg.config.acrcloud) || settingsState.acrcloud;
      $("acrHostInput").value = settingsState.acrcloud.host || "";
      renderSettingsSheet();
      renderSourceRail();
    } catch (err) {
      $("acrMsg").textContent = err.message;
    }
  }

  $("settingsBtn").addEventListener("click", openSettingsModal);
  $("settingsCloseBtn").addEventListener("click", () => $("settingsModal").classList.add("hidden"));
  $("settingsModal").addEventListener("click", (e) => {
    if (e.target === $("settingsModal")) $("settingsModal").classList.add("hidden");
  });

  $("acrSaveBtn").addEventListener("click", async () => {
    const host = $("acrHostInput").value.trim();
    const key = $("acrKeyInput").value.trim();
    const secret = $("acrSecretInput").value.trim();
    if (!host && !key && !secret) return;
    $("acrSaveBtn").disabled = true;
    try {
      const res = await apiFetch("/api/v1/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          acrcloud_host: host || null,
          acrcloud_access_key: key || null,
          acrcloud_access_secret: secret || null,
        }),
      });
      settingsState.acrcloud = (res.config && res.config.acrcloud) || settingsState.acrcloud;
      disabledSources.delete("acrcloud");
      persistDisabledSources();
      $("acrKeyInput").value = "";
      $("acrSecretInput").value = "";
      $("acrMsg").textContent = t("acrSavedMsg");
      renderSettingsSheet();
      renderSourceRail();
      refreshHealth();
    } catch (err) {
      $("acrMsg").textContent = err.message;
    } finally {
      $("acrSaveBtn").disabled = false;
    }
  });

  $("acrClearBtn").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/v1/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clear_acrcloud: true }),
      });
      settingsState.acrcloud = (res.config && res.config.acrcloud) || settingsState.acrcloud;
      $("acrHostInput").value = "";
      $("acrKeyInput").value = "";
      $("acrSecretInput").value = "";
      $("acrMsg").textContent = t("acrClearedMsg");
      renderSettingsSheet();
      renderSourceRail();
      refreshHealth();
    } catch (err) {
      $("acrMsg").textContent = err.message;
    }
  });

  // --- Left Context Sidebar (Unified Record of EVERY Imported, Processing & Played Audio) ---
  function upsertLiveItem(item) {
    const idx = liveSidebarItems.findIndex((x) => x.id === item.id);
    if (idx >= 0) liveSidebarItems[idx] = { ...liveSidebarItems[idx], ...item };
    else liveSidebarItems.unshift(item);
    renderSidebar();
  }

  function removeLiveItem(id) {
    const target = liveSidebarItems.find((x) => x.id === id);
    if (target && target.objectUrl) {
      URL.revokeObjectURL(target.objectUrl);
    }
    const prev = liveSidebarItems.length;
    liveSidebarItems = liveSidebarItems.filter((x) => x.id !== id);
    if (activeLiveId === id) activeLiveId = null;
    if (liveSidebarItems.length !== prev) renderSidebar();
  }

  function kindLabel(kind) {
    if (kind === "identify") return t("kindIdentify");
    if (kind === "tracklist") return t("kindTracklist");
    if (kind === "verify") return t("kindVerify");
    if (kind === "track") return t("kindTrack");
    if (kind === "imported") return t("kindImported");
    return t("kindLive");
  }

  function renderSidebar() {
    const total = liveSidebarItems.length + libraryJobs.length;
    $("queueCounter").textContent = String(total);
    const list = $("historyList");
    if (!total) {
      list.innerHTML = `<div class="history-empty">${esc(t("historyEmpty"))}</div>`;
      return;
    }

    const liveHtml = liveSidebarItems
      .map((it) => {
        const isActive = it.id === activeLiveId;
        const canPlay = Boolean(it.audioUrl);
        return `
          <div class="history-item ${isActive ? "active" : ""}" data-live-id="${esc(it.id)}">
            <div class="history-row">
              <span class="dot ${esc(it.dot || "running")}"></span>
              <span class="history-title" title="${esc(it.title)}">${esc(it.title)}</span>
              ${canPlay ? `<button class="history-play" data-play-live="${esc(it.id)}" title="Play">▶</button>` : ""}
              ${it.removable !== false ? `<button class="history-del" data-del-live="${esc(it.id)}">✕</button>` : ""}
            </div>
            <div class="history-sub">
              <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:140px;">${esc(it.subtitle || "")}</span>
              <span>${esc(it.tag || t("kindLive"))}</span>
            </div>
          </div>
        `;
      })
      .join("");

    const jobsHtml = libraryJobs
      .map((j) => {
        const title = j.title || j.source_title || j.target;
        const active = j.id === activeJobId && !activeLiveId ? "active" : "";
        const isPlaying = j.id === dockState.jobId && !dockAudio.paused;
        const liveMsg = j.status === "running" ? liveProgressByJob.get(j.id) : null;
        const badge = liveMsg || verdictLabel(j.verdict) || statusLabel(j.status);
        const playable = (j.status === "succeeded" && (j.title || j.has_clip || j.has_track)) || (j.kind === "imported" && j.has_clip);
        return `
          <div class="history-item ${active} ${isPlaying ? "playing" : ""}" data-job-id="${esc(j.id)}">
            <div class="history-row">
              <span class="dot ${esc(j.status)}"></span>
              <span class="history-title" title="${esc(title)}">${esc(title)}</span>
              ${playable ? `<button class="history-play" data-play-id="${esc(j.id)}" title="Play">${isPlaying ? "❚❚" : "▶"}</button>` : ""}
              <button class="history-del" data-del-id="${esc(j.id)}">✕</button>
            </div>
            <div class="history-sub">
              <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:145px;">${esc(badge)}</span>
              <span>${esc(kindLabel(j.kind))}</span>
            </div>
          </div>
        `;
      })
      .join("");

    list.innerHTML = liveHtml + jobsHtml;

    // Bind imported / live context items
    list.querySelectorAll("[data-live-id]").forEach((el) => {
      el.addEventListener("click", (ev) => {
        if (ev.target.dataset.delLive || ev.target.dataset.playLive) return;
        const item = liveSidebarItems.find((x) => x.id === el.dataset.liveId);
        if (item && typeof item.onClick === "function") item.onClick();
      });
    });
    list.querySelectorAll("[data-play-live]").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        const item = liveSidebarItems.find((x) => x.id === btn.dataset.playLive);
        if (item && typeof item.onPlay === "function") item.onPlay();
      });
    });
    list.querySelectorAll("[data-del-live]").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        const id = btn.dataset.delLive;
        const item = liveSidebarItems.find((x) => x.id === id);
        if (item && typeof item.onRemove === "function") item.onRemove();
        removeLiveItem(id);
      });
    });

    // Bind persisted SQLite context jobs
    list.querySelectorAll("[data-job-id]").forEach((el) => {
      el.addEventListener("click", (ev) => {
        if (ev.target.dataset.delId || ev.target.dataset.playId) return;
        openJob(el.dataset.jobId);
      });
    });
    list.querySelectorAll("[data-play-id]").forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const id = btn.dataset.playId;
        const rowJob = libraryJobs.find((x) => x.id === id);
        if (rowJob && rowJob.kind === "imported") {
          await openJob(id);
          toggleMainWavePlayback(true);
          return;
        }
        if (dockState.jobId === id && !dockAudio.paused) {
          dockAudio.pause();
          updateDockUI();
          return;
        }
        const job = await apiFetch(`/api/v1/jobs/${id}`);
        prepareDockForJob(job, true, null);
      });
    });
    list.querySelectorAll("[data-del-id]").forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const id = btn.dataset.delId;
        await apiFetch(`/api/v1/jobs/${id}`, { method: "DELETE" });
        liveProgressByJob.delete(id);
        if (activeJobId === id) {
          activeJobId = null;
          activeJobData = null;
          $("resultCard").classList.add("hidden");
          $("waveBox").classList.add("hidden");
          updateStageLayout();
        }
        if (dockState.jobId === id) {
          stopAndHideDock();
        }
        refreshHistory();
      });
    });
  }

  function stopAndHideDock() {
    dockAudio.pause();
    dockAudio.removeAttribute("src");
    dockAudio.removeAttribute("data-src-key");
    dockState.jobId = null;
    dockWaveData = null;
    dockCutStart = null;
    dockCutEnd = null;
    $("musicDock").classList.add("hidden");
  }

  async function refreshHealth() {
    try {
      const data = await apiFetch("/api/v1/health");
      $("healthDot").className = "dot succeeded";
      $("healthText").textContent = `${data.auth_required ? t("authOn") : t("ready")} · v${data.version}`;
      $("apiKeyBtn").classList.toggle("hidden", !data.auth_required);
      settingsState.allowLocalPaths = data.allow_local_paths !== false;
      if (data.local_library) settingsState.localLibrary = data.local_library;
      if (data.config && data.config.acrcloud) settingsState.acrcloud = data.config.acrcloud;
      renderSourceRail();
    } catch (_) {
      $("healthDot").className = "dot failed";
      $("healthText").textContent = t("offline");
    }
  }

  async function refreshHistory() {
    try {
      const data = await apiFetch("/api/v1/jobs?limit=50");
      libraryJobs = data.jobs || [];
      renderSidebar();
    } catch (_) {}
  }

  $("refreshHistoryBtn").addEventListener("click", refreshHistory);

  // --- Studio-Grade Dual-Layer Pro Waveform & 2D Log-Mel Spectrogram Renderer ---
  // Color contract:
  //   palette="green" -> Fixed GREEN waveform / emerald 2D spectrogram (top input clip / source clip)
  //   palette="blue"  -> BLUE full-song waveform / sapphire 2D spectrogram with matched region in GREEN
  //   cutStartRatio..cutEndRatio -> Custom user-drawn loop segment on the bottom player
  function setVizMode(mode, persist = true) {
    activeVizMode = mode === "spectrogram" ? "spectrogram" : "waveform";
    if (persist) {
      try {
        localStorage.setItem("resona_viz_mode", activeVizMode);
      } catch (_) {}
    }
    document.querySelectorAll("[data-viz-mode]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.vizMode === activeVizMode);
    });
    drawMainWaveform();
    drawDockWaveform();
  }

  document.querySelectorAll("[data-viz-mode]").forEach((btn) => {
    btn.addEventListener("click", () => setVizMode(btn.dataset.vizMode, true));
  });

  function buildColorLut(stops) {
    const lut = new Uint8Array(256 * 3);
    for (let i = 0; i < 256; i++) {
      const tNorm = i / 255;
      let seg = 0;
      while (seg < stops.length - 2 && tNorm > stops[seg + 1][0]) seg++;
      const [t0, c0] = stops[seg];
      const [t1, c1] = stops[seg + 1];
      const f = t1 > t0 ? Math.max(0, Math.min(1, (tNorm - t0) / (t1 - t0))) : 0;
      lut[i * 3] = Math.round(c0[0] + (c1[0] - c0[0]) * f);
      lut[i * 3 + 1] = Math.round(c0[1] + (c1[1] - c0[1]) * f);
      lut[i * 3 + 2] = Math.round(c0[2] + (c1[2] - c0[2]) * f);
    }
    return lut;
  }

  const SPEC_LUTS = {
    dark_green: buildColorLut([
      [0.0, [13, 16, 22]],
      [0.2, [13, 38, 32]],
      [0.46, [18, 107, 66]],
      [0.72, [48, 209, 88]],
      [0.9, [142, 242, 168]],
      [1.0, [238, 254, 242]],
    ]),
    dark_blue: buildColorLut([
      [0.0, [13, 16, 22]],
      [0.2, [15, 29, 56]],
      [0.46, [17, 75, 153]],
      [0.72, [10, 132, 255]],
      [0.9, [108, 196, 255]],
      [1.0, [236, 247, 255]],
    ]),
    light_green: buildColorLut([
      [0.0, [245, 247, 249]],
      [0.2, [223, 242, 229]],
      [0.46, [118, 212, 148]],
      [0.72, [31, 168, 71]],
      [0.9, [14, 107, 46]],
      [1.0, [6, 61, 27]],
    ]),
    light_blue: buildColorLut([
      [0.0, [245, 247, 249]],
      [0.2, [223, 234, 250]],
      [0.46, [122, 179, 245]],
      [0.72, [0, 113, 227]],
      [0.9, [0, 68, 153]],
      [1.0, [0, 36, 89]],
    ]),
  };

  function decodeSpecBytes(spec) {
    if (!spec || !spec.data_b64 || !spec.rows || !spec.cols) return null;
    if (spec._bytes) return spec._bytes;
    try {
      const bin = atob(spec.data_b64);
      const arr = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
      spec._bytes = arr;
      return arr;
    } catch (_) {
      return null;
    }
  }

  function getSpecBitmap(spec, { theme, isGreen, hasMatch, m0, m1 }) {
    const bytes = decodeSpecBytes(spec);
    if (!bytes) return null;
    const rows = spec.rows;
    const cols = spec.cols;
    if (bytes.length < rows * cols) return null;

    const m0q = hasMatch ? Math.round(m0 * 1000) : -1;
    const m1q = hasMatch ? Math.round(m1 * 1000) : -1;
    const key = `${theme}|${isGreen ? "g" : "b"}|${m0q}|${m1q}`;
    if (!spec._bitmaps) spec._bitmaps = Object.create(null);
    if (spec._bitmaps[key]) return spec._bitmaps[key];

    const off = document.createElement("canvas");
    off.width = cols;
    off.height = rows;
    const octx = off.getContext("2d");
    const img = octx.createImageData(cols, rows);
    const out = img.data;

    const greenLut = SPEC_LUTS[`${theme}_green`];
    const blueLut = SPEC_LUTS[`${theme}_blue`];
    const mCol0 = hasMatch ? Math.floor(m0 * cols) : -1;
    const mCol1 = hasMatch ? Math.ceil(m1 * cols) : -1;

    for (let r = 0; r < rows; r++) {
      const rowOff = r * cols;
      for (let c = 0; c < cols; c++) {
        const val = bytes[rowOff + c];
        const useGreen = isGreen || (hasMatch && c >= mCol0 && c <= mCol1);
        const lut = useGreen ? greenLut : blueLut;
        const lIdx = val * 3;
        const pIdx = (rowOff + c) * 4;
        out[pIdx] = lut[lIdx];
        out[pIdx + 1] = lut[lIdx + 1];
        out[pIdx + 2] = lut[lIdx + 2];
        out[pIdx + 3] = 255;
      }
    }
    octx.putImageData(img, 0, 0);
    spec._bitmaps[key] = off;
    return off;
  }

  function pickRulerStep(dur) {
    if (dur <= 8) return 1;
    if (dur <= 20) return 2;
    if (dur <= 60) return 10;
    if (dur <= 180) return 30;
    return 60;
  }

  function renderProWaveform(canvas, data, opts = {}) {
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;

    const dpr = window.devicePixelRatio || 1;
    const targetW = Math.max(1, Math.floor(rect.width * dpr));
    const targetH = Math.max(1, Math.floor(rect.height * dpr));
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }

    const ctx = canvas.getContext("2d");
    ctx.save();
    ctx.scale(dpr, dpr);

    const w = rect.width;
    const h = rect.height;
    const st = getComputedStyle(document.documentElement);

    const blueCore = st.getPropertyValue("--wave-active").trim();
    const bluePeak = st.getPropertyValue("--wave-active-peak").trim();
    const blueUnplayed = st.getPropertyValue("--wave-blue-unplayed").trim();
    const blueUnplayedRms = st.getPropertyValue("--wave-blue-unplayed-rms").trim();

    const greenCore = st.getPropertyValue("--wave-green-core").trim();
    const greenPeak = st.getPropertyValue("--wave-green-peak").trim();
    const greenUnplayed = st.getPropertyValue("--wave-green-unplayed").trim();
    const greenUnplayedRms = st.getPropertyValue("--wave-green-unplayed-rms").trim();

    const gridColor = st.getPropertyValue("--wave-grid").trim();
    const regionColor = st.getPropertyValue("--wave-region").trim();
    const matchBg = st.getPropertyValue("--wave-match").trim();
    const matchEdge = st.getPropertyValue("--wave-match-edge").trim();
    const textMuted = st.getPropertyValue("--text-tertiary").trim();
    const textPrimary = st.getPropertyValue("--text-primary").trim();

    ctx.clearRect(0, 0, w, h);

    const isGreen = opts.palette === "green";
    const showRuler = Boolean(opts.showRuler);
    const topPad = showRuler ? 16 : 3;
    const botPad = 4;
    const waveH = Math.max(14, h - topPad - botPad);
    const midY = topPad + waveH / 2;
    const halfH = waveH * 0.46;

    const dur = (data && data.duration) || opts.durationHint || 0;
    const baseOffset = Number(opts.baseOffset || 0);

    const useSpectrogram =
      activeVizMode === "spectrogram" &&
      Boolean(data && data.spec && data.spec.rows > 0 && data.spec.cols > 0 && data.spec.data_b64);

    // 1. Time Ruler & ±6 dB Reference Grid
    if (showRuler) {
      ctx.fillStyle = gridColor;
      ctx.fillRect(0, topPad - 1, w, 1);
      if (dur > 0) {
        const step = pickRulerStep(dur);
        ctx.font = '10px ui-monospace, "SF Mono", Menlo, monospace';
        ctx.textBaseline = "top";
        for (let sec = 0; sec <= dur; sec += step) {
          const x = (sec / dur) * w;
          if (x > w - 28 && sec > 0) continue;
          ctx.fillStyle = gridColor;
          ctx.fillRect(x, 0, 1, topPad);
          ctx.fillStyle = textMuted;
          ctx.fillText(fmtShort(baseOffset + sec), x + 4, 2);
        }
      }
      if (!useSpectrogram) {
        ctx.save();
        ctx.strokeStyle = gridColor;
        ctx.setLineDash([2, 4]);
        ctx.lineWidth = 1;
        for (const frac of [-0.5, 0.5]) {
          const gy = Math.round(midY + frac * halfH) + 0.5;
          ctx.beginPath();
          ctx.moveTo(0, gy);
          ctx.lineTo(w, gy);
          ctx.stroke();
        }
        ctx.restore();
      }
    }

    if (!useSpectrogram) {
      // 0 dB center axis
      ctx.fillStyle = gridColor;
      ctx.fillRect(0, Math.round(midY), w, 1);
    }

    // Shimmer wave while loading
    if (!data || !data.pos || !data.pos.length) {
      const cols = Math.floor(w / 3);
      ctx.fillStyle = isGreen ? greenUnplayed : blueUnplayed;
      for (let i = 0; i < cols; i++) {
        const amp = 0.14 + 0.11 * Math.sin(i * 0.35);
        const bh = amp * halfH;
        ctx.fillRect(i * 3, midY - bh, 1.5, bh * 2);
      }
      ctx.restore();
      return;
    }

    // 2. Matched corresponding section bounds (on full blue song)
    const hasMatch = !isGreen && opts.matchStartRatio != null && opts.matchEndRatio != null;
    const m0 = hasMatch ? Math.max(0, Math.min(1, opts.matchStartRatio)) : -1;
    const m1 = hasMatch ? Math.max(m0 + 0.005, Math.min(1, opts.matchEndRatio)) : -1;

    // 3. Custom User-Drawn Loop Segment bounds (bottom player)
    const hasCut = opts.cutStartRatio != null && opts.cutEndRatio != null;
    const c0 = hasCut ? Math.max(0, Math.min(1, Math.min(opts.cutStartRatio, opts.cutEndRatio))) : 0;
    const c1 = hasCut ? Math.max(0, Math.min(1, Math.max(opts.cutStartRatio, opts.cutEndRatio))) : 1;
    const playRatio = typeof opts.playRatio === "number" ? opts.playRatio : -1;
    const hasPlayhead = playRatio >= 0;

    if (useSpectrogram) {
      // 2D Log-Mel Spectrogram View (Hardware-accelerated bilinear draw from cached offscreen bitmap)
      const bmp = getSpecBitmap(data.spec, {
        theme: currentTheme === "dark" ? "dark" : "light",
        isGreen,
        hasMatch,
        m0,
        m1,
      });
      if (bmp) {
        ctx.save();
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = "high";
        ctx.drawImage(bmp, 0, topPad, w, waveH);
        ctx.restore();
      }

      // Highlight matched green window edges cleanly on full-track 2D spectrogram
      if (hasMatch) {
        const mx0 = m0 * w;
        const mx1 = Math.max(mx0 + 5, m1 * w);
        ctx.fillStyle = matchEdge;
        ctx.fillRect(mx0, topPad, mx1 - mx0, 2);
        ctx.globalAlpha = 0.45;
        ctx.fillRect(mx0, topPad, 1, waveH);
        ctx.fillRect(mx1 - 1, topPad, 1, waveH);
        ctx.globalAlpha = 1;
      }

      // Subtle dim veil outside custom A-B loop segment
      if (hasCut) {
        const veil = currentTheme === "dark" ? "rgba(8, 10, 14, 0.56)" : "rgba(245, 247, 249, 0.68)";
        ctx.fillStyle = veil;
        if (c0 > 0) ctx.fillRect(0, topPad, c0 * w, waveH);
        if (c1 < 1) ctx.fillRect(c1 * w, topPad, (1 - c1) * w, waveH);
      }

      // Crisp left-edge Log-Mel frequency reference ticks (4k / 1k / 250 Hz)
      ctx.save();
      ctx.font = '9px ui-monospace, "SF Mono", Menlo, monospace';
      ctx.textBaseline = "middle";
      const freqTicks = [
        { label: "4k", frac: 0.21 },
        { label: "1k", frac: 0.54 },
        { label: "250", frac: 0.82 },
      ];
      for (const tk of freqTicks) {
        const ty = topPad + tk.frac * waveH;
        ctx.fillStyle = currentTheme === "dark" ? "rgba(255,255,255,0.12)" : "rgba(0,0,0,0.10)";
        ctx.fillRect(0, Math.round(ty), 24, 1);
        ctx.fillStyle = currentTheme === "dark" ? "rgba(235,240,248,0.52)" : "rgba(30,40,54,0.48)";
        ctx.fillText(tk.label, 4, ty - 5);
      }
      ctx.restore();
    } else {
      // 1D Dual-Layer Pro Waveform View
      if (hasMatch) {
        const mx0 = m0 * w;
        const mx1 = Math.max(mx0 + 5, m1 * w);
        ctx.fillStyle = matchBg;
        ctx.fillRect(mx0, topPad, mx1 - mx0, waveH);
        ctx.fillStyle = matchEdge;
        ctx.fillRect(mx0, topPad, mx1 - mx0, 2);
      }

      if (hasCut) {
        ctx.fillStyle = regionColor;
        ctx.fillRect(c0 * w, topPad, (c1 - c0) * w, waveH);
      }

      // 4. High-Density Dual-Layer Waveform (Outer Peak Envelope + Inner RMS Core)
      const nBins = data.pos.length;
      const stepPx = 2.0;
      const colW = 1.45;
      const nCols = Math.max(48, Math.floor(w / stepPx));

      for (let c = 0; c < nCols; c++) {
        const f = c / nCols;
        const bIdx = Math.min(nBins - 1, Math.floor(f * nBins));
        const posV = Math.max(0.03, data.pos[bIdx] || 0);
        const negV = Math.max(0.03, data.neg[bIdx] != null ? data.neg[bIdx] : posV);
        const rmsV = Math.max(0.02, Math.min(Math.min(posV, negV), data.rms[bIdx] || posV * 0.55));
        const x = c * stepPx;

        const inMatch = hasMatch && f >= m0 && f <= m1;
        const inCut = !hasCut || (f >= c0 && f <= c1);
        const isActivated = hasPlayhead && f <= playRatio && (!hasCut || f >= c0);

        let outerCol;
        let innerCol;
        if (isGreen || inMatch) {
          if (isActivated || (!hasPlayhead && isGreen)) {
            outerCol = greenPeak;
            innerCol = greenCore;
          } else if (inMatch) {
            outerCol = greenPeak;
            innerCol = greenCore;
          } else {
            outerCol = greenUnplayed;
            innerCol = greenUnplayedRms;
          }
        } else {
          if (isActivated) {
            outerCol = bluePeak;
            innerCol = blueCore;
          } else {
            outerCol = blueUnplayed;
            innerCol = blueUnplayedRms;
          }
        }

        const dimFactor = inCut ? 1.0 : 0.25;
        const upH = Math.max(1.5, posV * halfH);
        const dnH = Math.max(1.5, negV * halfH);
        const rmsH = Math.max(1.0, rmsV * halfH);

        // Outer asymmetric Peak silhouette
        ctx.fillStyle = outerCol;
        ctx.globalAlpha = (isActivated ? 0.96 : (inMatch ? 0.88 : 0.78)) * dimFactor;
        ctx.fillRect(x, midY - upH, colW, upH + dnH);

        // Inner bright RMS core
        ctx.fillStyle = innerCol;
        ctx.globalAlpha = (isActivated ? 1.0 : (inMatch ? 0.92 : 0.76)) * dimFactor;
        ctx.fillRect(x, midY - rmsH, colW, rmsH * 2);
      }
      ctx.globalAlpha = 1;
    }

    // 5. Custom Loop Segment Handles (crisp DAW loop brackets)
    if (hasCut) {
      const lx = c0 * w;
      const rx = c1 * w;
      ctx.fillStyle = blueCore;
      ctx.fillRect(lx, topPad, 2, waveH);
      ctx.fillRect(Math.max(lx + 2, rx - 2), topPad, 2, waveH);
      // Top loop bar connecting A to B
      ctx.fillRect(lx, topPad, Math.max(2, rx - lx), 2.5);
    }

    // 6. Hover cursor + time pill (only when interactive — never on top read-only input waveform!)
    if (typeof opts.hoverRatio === "number" && opts.hoverRatio >= 0 && opts.hoverRatio <= 1 && dur > 0) {
      const hx = opts.hoverRatio * w;
      ctx.fillStyle = textPrimary;
      ctx.globalAlpha = 0.35;
      ctx.fillRect(hx, topPad, 1, waveH);
      ctx.globalAlpha = 1;

      const label = fmtShort(baseOffset + opts.hoverRatio * dur);
      ctx.font = '10px ui-monospace, "SF Mono", Menlo, monospace';
      const tw = ctx.measureText(label).width + 10;
      const bx = Math.max(2, Math.min(w - tw - 2, hx - tw / 2));
      const by = topPad + 4;
      ctx.fillStyle = st.getPropertyValue("--bg-elevated").trim();
      ctx.beginPath();
      ctx.roundRect(bx, by, tw, 16, 4);
      ctx.fill();
      ctx.strokeStyle = st.getPropertyValue("--border-subtle").trim();
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.fillStyle = textPrimary;
      ctx.textBaseline = "middle";
      ctx.fillText(label, bx + 5, by + 8.5);
    }

    // 7. Live Playhead Needle
    if (hasPlayhead) {
      const px = Math.max(0, Math.min(w - 1.8, playRatio * w));
      ctx.fillStyle = isGreen ? greenCore : blueCore;
      ctx.fillRect(px, topPad, 1.8, waveH);
      ctx.beginPath();
      ctx.moveTo(px - 3.5, topPad);
      ctx.lineTo(px + 5.3, topPad);
      ctx.lineTo(px + 0.9, topPad + 5);
      ctx.closePath();
      ctx.fill();
    }

    ctx.restore();
  }

  // --- Client-Side Pro Dual-Layer Audio Analyzer ---
  function analyzeAudioBufferPro(decoded, binCount = 420) {
    const sr = decoded.sampleRate;
    const ch = decoded.numberOfChannels;
    const raw = decoded.getChannelData(0);
    const effectiveBins = Math.min(binCount, Math.max(64, raw.length));
    const step = Math.max(1, Math.floor(raw.length / effectiveBins));

    const dt = 1 / sr;
    const hpAlpha = (1 / (2 * Math.PI * 300)) / (1 / (2 * Math.PI * 300) + dt);
    const lpAlpha = dt / (1 / (2 * Math.PI * 3400) + dt);

    const posArr = [];
    const negArr = [];
    const rmsArr = [];
    const speechArr = [];
    let globalPeak = 1e-4;
    let totalSq = 0;
    let totalVocalSq = 0;
    let totalCount = 0;
    let hpPrev = 0;
    let xPrev = 0;
    let bpPrev = 0;

    for (let i = 0; i < effectiveBins; i++) {
      let maxPos = 0;
      let maxNeg = 0;
      let bTotal = 0;
      let bVocal = 0;
      let bCount = 0;
      const base = i * step;
      const end = Math.min(raw.length, base + step);
      const stride = Math.max(1, Math.floor((end - base) / 240));
      for (let j = base; j < end; j += stride) {
        const x = raw[j];
        if (x > maxPos) maxPos = x;
        if (-x > maxNeg) maxNeg = -x;
        const ax = Math.abs(x);
        if (ax > globalPeak) globalPeak = ax;
        const hp = hpAlpha * (hpPrev + x - xPrev);
        xPrev = x;
        hpPrev = hp;
        const bp = bpPrev + lpAlpha * (hp - bpPrev);
        bpPrev = bp;
        const e = x * x;
        const ve = bp * bp;
        bTotal += e;
        bVocal += ve;
        bCount++;
      }
      totalSq += bTotal;
      totalVocalSq += bVocal;
      totalCount += bCount;
      posArr.push(maxPos);
      negArr.push(maxNeg);
      rmsArr.push(Math.sqrt(bTotal / Math.max(1, bCount)));
      speechArr.push(bTotal > 1e-9 ? Math.min(1, bVocal / bTotal) : 0);
    }

    const pos = posArr.map((v) => Math.min(1, v / globalPeak));
    const neg = negArr.map((v) => Math.min(1, v / globalPeak));
    const rms = rmsArr.map((v) => Math.min(1, v / globalPeak));
    const globalRms = Math.sqrt(totalSq / Math.max(1, totalCount));
    const rmsDb = globalRms > 1e-7 ? Math.round(20 * Math.log10(globalRms) * 10) / 10 : -60;
    const speechRatio = totalSq > 1e-9 ? Math.min(1, totalVocalSq / totalSq) : 0;

    return {
      pos,
      neg,
      rms,
      speech: speechArr,
      duration: decoded.duration,
      sampleRate: sr,
      channels: ch,
      rmsDb,
      speechRatio,
    };
  }

  // --- One-Click Audio Recording (Playback & Microphone) ---
  function pickRecorderMime() {
    const candidates = [
      { mime: "audio/webm;codecs=opus", ext: ".webm" },
      { mime: "audio/webm", ext: ".webm" },
      { mime: "audio/mp4", ext: ".m4a" },
      { mime: "audio/ogg;codecs=opus", ext: ".ogg" },
    ];
    if (typeof MediaRecorder !== "undefined" && typeof MediaRecorder.isTypeSupported === "function") {
      for (const c of candidates) {
        if (MediaRecorder.isTypeSupported(c.mime)) return c;
      }
    }
    return { mime: "", ext: ".webm" };
  }

  async function startRecording(kind) {
    if (recActive) {
      stopRecording(true);
      return;
    }

    $("previewAudio").pause();
    if (!dockAudio.paused) dockAudio.pause();

    let rawStream = null;
    try {
      if (kind === "tab") {
        if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia) {
          alert(t("errNoDisplayMedia"));
          return;
        }
        // WHY: Disabling speech DSP (AEC/NS/AGC) preserves music harmonics for acoustic fingerprinting.
        rawStream = await navigator.mediaDevices.getDisplayMedia({
          video: true,
          audio: {
            echoCancellation: false,
            noiseSuppression: false,
            autoGainControl: false,
          },
        });
        if (!rawStream.getAudioTracks().length) {
          rawStream.getTracks().forEach((tr) => tr.stop());
          alert(t("errNoTabAudio"));
          return;
        }
      } else {
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
          alert(t("errNoMic"));
          return;
        }
        rawStream = await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: false,
            noiseSuppression: false,
            autoGainControl: false,
          },
        });
      }
    } catch (err) {
      if (err && (err.name === "NotAllowedError" || err.name === "AbortError")) return;
      alert(kind === "tab" ? t("errNoTabAudio") : t("errNoMic"));
      return;
    }

    // WHY: Keep rawStream's video track alive until recording finishes; stopping it early on
    // macOS Chromium can tear down the associated getDisplayMedia audio track prematurely.
    const audioOnlyStream = new MediaStream(rawStream.getAudioTracks());
    const fmt = pickRecorderMime();

    recActive = true;
    recKind = kind;
    recRawStream = rawStream;
    recChunks = [];
    recShouldSubmit = false;
    recHistoryLevels = new Array(96).fill({ peak: 0.04, rms: 0.02 });
    recStartMs = Date.now();

    $("recordTabBtn").classList.toggle("recording-active", kind === "tab");
    $("recordMicBtn").classList.toggle("recording-active", kind === "mic");
    $("recordTabBtn").querySelector("span").textContent = t(kind === "tab" ? "btnStopIdentify" : "btnStartRec");
    $("recordMicBtn").querySelector("span").textContent = t(kind === "mic" ? "btnStopIdentify" : "btnStartRec");
    $("recModeLabel").textContent = t(kind === "tab" ? "recLabelPlayback" : "recLabelMic");
    $("recHintLabel").textContent = t(kind === "tab" ? "recHintPlayback" : "recHintMic");
    $("recTimerLabel").textContent = `00:00 / 00:${String(REC_MAX_SEC).padStart(2, "0")}`;

    $("waveBox").classList.remove("hidden");
    $("waveAnalyzeView").classList.add("hidden");
    $("recLiveView").classList.remove("hidden");
    updateStageLayout();

    activeLiveId = "live-rec";
    upsertLiveItem({
      id: "live-rec",
      dot: "recording",
      title: t(kind === "tab" ? "recLabelPlayback" : "recLabelMic"),
      subtitle: `00:00 / 00:${String(REC_MAX_SEC).padStart(2, "0")}`,
      tag: t("kindLive"),
      onRemove: () => stopRecording(false),
    });

    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      recAudioCtx = new AC();
      const src = recAudioCtx.createMediaStreamSource(audioOnlyStream);
      recAnalyser = recAudioCtx.createAnalyser();
      recAnalyser.fftSize = 256;
      recAnalyser.smoothingTimeConstant = 0.78;
      src.connect(recAnalyser);
      drawLiveVisualizer();
    } catch (_) {}

    const recOpts = fmt.mime ? { mimeType: fmt.mime } : {};
    recMediaRecorder = new MediaRecorder(audioOnlyStream, recOpts);
    recMediaRecorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) recChunks.push(ev.data);
    };
    recMediaRecorder.onstop = async () => {
      const elapsedSec = (Date.now() - recStartMs) / 1000;
      const shouldSubmit = recShouldSubmit;
      const usedKind = recKind;
      const blob = new Blob(recChunks, { type: fmt.mime || "audio/webm" });
      cleanupRecordingResources();
      removeLiveItem("live-rec");

      if (!shouldSubmit) {
        $("recLiveView").classList.add("hidden");
        if (!waveData) $("waveBox").classList.add("hidden");
        else $("waveAnalyzeView").classList.remove("hidden");
        updateStageLayout();
        return;
      }
      if (elapsedSec < 2.0 || blob.size < 1024) {
        $("recLiveView").classList.add("hidden");
        $("waveBox").classList.add("hidden");
        updateStageLayout();
        alert(t("errRecTooShort"));
        return;
      }

      const filename = `resona_${usedKind}_${Date.now()}${fmt.ext}`;
      const file = new File([blob], filename, { type: blob.type || "audio/webm" });
      $("recLiveView").classList.add("hidden");
      await uploadLocalFile(file, { autoIdentify: true });
    };

    rawStream.getAudioTracks()[0].addEventListener("ended", () => {
      if (recActive) stopRecording(true);
    });

    recMediaRecorder.start(250);
    recTimerInterval = setInterval(() => {
      const sec = Math.min(REC_MAX_SEC, Math.floor((Date.now() - recStartMs) / 1000));
      const label = `00:${String(sec).padStart(2, "0")} / 00:${String(REC_MAX_SEC).padStart(2, "0")}`;
      $("recTimerLabel").textContent = label;
      upsertLiveItem({ id: "live-rec", subtitle: label });
      if (sec >= REC_MAX_SEC) stopRecording(true);
    }, 200);
  }

  function stopRecording(submit) {
    if (!recActive) return;
    recShouldSubmit = Boolean(submit);
    if (recMediaRecorder && recMediaRecorder.state !== "inactive") {
      recMediaRecorder.stop();
    } else {
      cleanupRecordingResources();
      removeLiveItem("live-rec");
    }
  }

  function cleanupRecordingResources() {
    recActive = false;
    recKind = null;
    $("recordTabBtn").classList.remove("recording-active");
    $("recordMicBtn").classList.remove("recording-active");
    $("recordTabBtn").querySelector("span").textContent = t("btnStartRec");
    $("recordMicBtn").querySelector("span").textContent = t("btnStartRec");
    if (recTimerInterval) {
      clearInterval(recTimerInterval);
      recTimerInterval = null;
    }
    if (recRaf) {
      cancelAnimationFrame(recRaf);
      recRaf = null;
    }
    if (recAudioCtx) {
      recAudioCtx.close().catch(() => {});
      recAudioCtx = null;
      recAnalyser = null;
    }
    if (recRawStream) {
      recRawStream.getTracks().forEach((tr) => tr.stop());
      recRawStream = null;
    }
    recMediaRecorder = null;
  }

  function drawLiveVisualizer() {
    if (!recActive || !recAnalyser) return;
    const canvas = $("liveVizCanvas");
    const rect = canvas.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      const dpr = window.devicePixelRatio || 1;
      if (canvas.width !== Math.floor(rect.width * dpr) || canvas.height !== Math.floor(rect.height * dpr)) {
        canvas.width = Math.floor(rect.width * dpr);
        canvas.height = Math.floor(rect.height * dpr);
      }
      const ctx = canvas.getContext("2d");
      ctx.save();
      ctx.scale(dpr, dpr);
      const w = rect.width;
      const h = rect.height;
      const st = getComputedStyle(document.documentElement);
      const greenCore = st.getPropertyValue("--wave-green-core").trim();
      const greenPeak = st.getPropertyValue("--wave-green-peak").trim();
      const red = st.getPropertyValue("--red").trim();
      const grid = st.getPropertyValue("--wave-grid").trim();

      const time = new Uint8Array(recAnalyser.frequencyBinCount);
      recAnalyser.getByteTimeDomainData(time);

      let peak = 0;
      let sumSq = 0;
      for (let i = 0; i < time.length; i++) {
        const v = (time[i] - 128) / 128;
        if (Math.abs(v) > peak) peak = Math.abs(v);
        sumSq += v * v;
      }
      const rms = Math.min(1, Math.sqrt(sumSq / time.length) * 3.4);
      recHistoryLevels.push({ peak: Math.max(0.05, Math.min(1, peak * 1.4)), rms: Math.max(0.03, rms) });
      if (recHistoryLevels.length > 100) recHistoryLevels.shift();

      ctx.clearRect(0, 0, w, h);
      ctx.fillStyle = grid;
      ctx.fillRect(0, Math.round(h / 2), w, 1);

      const gap = w / recHistoryLevels.length;
      const barW = Math.max(1.8, gap * 0.56);
      const midY = h / 2;
      for (let i = 0; i < recHistoryLevels.length; i++) {
        const item = recHistoryLevels[i];
        const pH = Math.max(2, (item.peak || 0.05) * (h * 0.44));
        const rH = Math.max(1.5, (item.rms || 0.03) * (h * 0.42));
        const isFresh = i > recHistoryLevels.length - 10;
        ctx.fillStyle = isFresh ? "rgba(255, 59, 48, 0.35)" : greenPeak;
        ctx.fillRect(i * gap, midY - pH, barW, pH * 2);
        ctx.fillStyle = isFresh ? red : greenCore;
        ctx.fillRect(i * gap, midY - rH, barW, rH * 2);
      }
      ctx.restore();
    }
    recRaf = requestAnimationFrame(drawLiveVisualizer);
  }

  $("recordTabBtn").addEventListener("click", () => startRecording("tab"));
  $("recordMicBtn").addEventListener("click", () => startRecording("mic"));
  $("recStopBtn").addEventListener("click", () => stopRecording(true));
  $("recCancelBtn").addEventListener("click", () => stopRecording(false));

  // --- Global Drag & Drop / File Import (Every Imported Audio Gets Its Own Left Context Record!) ---
  let dragDepth = 0;
  window.addEventListener("dragenter", (e) => {
    e.preventDefault();
    dragDepth++;
    $("dragCurtain").classList.remove("hidden");
  });
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("dragleave", (e) => {
    e.preventDefault();
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) $("dragCurtain").classList.add("hidden");
  });
  window.addEventListener("drop", (e) => {
    e.preventDefault();
    dragDepth = 0;
    $("dragCurtain").classList.add("hidden");
    if (e.dataTransfer.files && e.dataTransfer.files[0]) {
      setInputSource("upload");
      uploadLocalFile(e.dataTransfer.files[0]);
    }
  });

  $("uploadTriggerBtn").addEventListener("click", () => $("filePicker").click());
  $("filePicker").addEventListener("change", () => {
    if ($("filePicker").files && $("filePicker").files[0]) {
      uploadLocalFile($("filePicker").files[0]);
    }
  });

  function focusImportedContext(item) {
    setInputSource("upload");
    activeLiveId = item.id;
    activeJobId = null;
    if (item.target) $("targetInput").value = item.target;
    if (item.wave && item.audioUrl) {
      showWaveAnalysis({
        title: item.title,
        audioUrl: item.audioUrl,
        baseOffset: item.baseOffset || 0,
        wave: item.wave,
        silenceGaps: item.silenceGaps || [],
      });
    }
    renderSidebar();
  }

  async function uploadLocalFile(file, opts = {}) {
    clearPendingBatch();
    const tempId = `uploading-${Date.now()}`;
    activeLiveId = tempId;
    showChip(`${t("uploading")} ${file.name}…`);

    upsertLiveItem({
      id: tempId,
      dot: "running",
      title: file.name,
      subtitle: t("statusUploading"),
      tag: t("kindImported"),
      removable: false,
    });

    const localAnalyzedPromise = analyzeLocalFileClientSide(file).catch(() => null);

    const fd = new FormData();
    fd.append("file", file);
    try {
      // WHY: ?register=1 archives the imported audio permanently in SQLite so it survives page refresh in the Left Sidebar.
      const res = await apiFetch("/api/v1/upload?register=1", { method: "POST", body: fd });
      removeLiveItem(tempId);
      $("targetInput").value = res.token;
      $("rangeInput").value = "";
      showChip(`${t("uploadedReady")}: ${res.filename} (${(res.size_bytes / 1048576).toFixed(1)} MB)`);
      syncModeCopy();

      const localInfo = await localAnalyzedPromise;
      await refreshHistory();

      if (res.job) {
        activeJobId = res.job.id;
        activeJobData = res.job;
        activeLiveId = null;
        renderSidebar();
        if (localInfo) {
          showWaveAnalysis({
            title: res.filename,
            audioUrl: withKeyQuery(`/api/v1/jobs/${res.job.id}/clip`),
            baseOffset: 0,
            wave: localInfo.wave,
            silenceGaps: [],
          });
          URL.revokeObjectURL(localInfo.objectUrl);
          // Silently hydrate 2D Log-Mel spectrogram from server in background so Spectrum toggle is ready immediately
          const hydratedJobId = res.job.id;
          fetchServerWaveform(withKeyQuery(`/api/v1/jobs/${hydratedJobId}/waveform?source=clip&bins=420`))
            .then((wf) => {
              if (wf && wf.spec && waveData && activeJobId === hydratedJobId) {
                waveData.spec = wf.spec;
                if (activeVizMode === "spectrogram") drawMainWaveform();
              }
            })
            .catch(() => {});
        } else {
          // Server-side pro waveform extraction for video/non-browser-decodable containers (e.g. MKV/AVI)
          fetchServerWaveform(withKeyQuery(`/api/v1/jobs/${res.job.id}/waveform?source=clip&bins=420`))
            .then((wf) => {
              if (wf) {
                showWaveAnalysis({
                  title: res.filename,
                  audioUrl: withKeyQuery(`/api/v1/jobs/${res.job.id}/clip`),
                  baseOffset: 0,
                  wave: wf,
                  silenceGaps: [],
                });
              }
            })
            .catch(() => {});
        }
      }

      if (opts.autoIdentify) {
        // WHY: Recorded system/mic clips are short snippets — always identify as a single full clip,
        // never inheriting Tracklist or Time Range settings left on the Upload File tab.
        submitPrimary({ forceSingleFull: true });
      }
    } catch (err) {
      removeLiveItem(tempId);
      showChip(err.message);
    }
  }

  async function analyzeLocalFileClientSide(file) {
    if (file.size > 45 * 1024 * 1024) return null;
    const buf = await file.arrayBuffer();
    const AC = window.AudioContext || window.webkitAudioContext;
    const ctx = new AC();
    try {
      const decoded = await ctx.decodeAudioData(buf.slice(0));
      const wave = analyzeAudioBufferPro(decoded, 420);
      const objectUrl = URL.createObjectURL(file);
      return { wave, objectUrl };
    } finally {
      ctx.close().catch(() => {});
    }
  }

  async function fetchServerWaveform(url) {
    if (!url) return null;
    if (waveformCache.has(url)) return waveformCache.get(url);
    const raw = await apiFetch(url);
    const normalized = {
      pos: raw.pos || [],
      neg: raw.neg || raw.pos || [],
      rms: raw.rms || [],
      speech: raw.speech || [],
      spec: raw.spec || null,
      duration: Number(raw.duration_seconds) || 0,
      sampleRate: raw.sample_rate || 44100,
      channels: raw.channels || 2,
      rmsDb: raw.rms_db,
      speechRatio: raw.speech_energy_ratio,
    };
    waveformCache.set(url, normalized);
    return normalized;
  }

  // --- Top Input Audio Waveform (Fixed GREEN, Whole-Clip Playback Only, No Internal Operation) ---
  function showWaveAnalysis(opts) {
    const audio = $("previewAudio");
    audio.pause();
    $("wavePlayBtn").textContent = t("wavePlay");
    audio.src = opts.audioUrl;

    const w = opts.wave || {};
    waveData = {
      pos: w.pos || [],
      neg: w.neg || w.pos || [],
      rms: w.rms || [],
      speech: w.speech || [],
      spec: w.spec || null,
      duration: Number(w.duration) || 0,
    };
    waveSilenceGaps = opts.silenceGaps || [];
    waveBaseOffset = Number(opts.baseOffset) || 0;
    waveRmsDb = w.rmsDb != null ? w.rmsDb : null;
    waveSpeechRatio = w.speechRatio != null ? w.speechRatio : null;
    waveSampleRate = w.sampleRate || 44100;
    waveChannels = w.channels || 2;
    waveHasStarted = false;

    $("waveTitle").textContent = opts.title || t("wavePreview");
    $("waveTimeLabel").textContent = `00:00 / ${fmtShort(waveData.duration)}`;
    $("recLiveView").classList.add("hidden");
    $("waveAnalyzeView").classList.remove("hidden");
    $("waveBox").classList.remove("hidden");
    updateStageLayout();
    renderWaveAnalysisPills();
    drawMainWaveform();
  }

  function renderWaveAnalysisPills() {
    if (!waveData || !waveData.duration) return;
    const durEl = $("metaDurPill");
    const rmsEl = $("metaRmsPill");
    const fmtEl = $("metaFormatLabel");

    durEl.textContent = `${t("metaDur")} ${fmtShort(waveData.duration)}`;
    durEl.classList.remove("hidden");

    if (waveRmsDb != null) {
      rmsEl.textContent = `${t("metaVol")} ${Number(waveRmsDb).toFixed(1)} dB`;
      rmsEl.classList.toggle("warn", Number(waveRmsDb) < -34);
      rmsEl.classList.remove("hidden");
    } else {
      rmsEl.classList.add("hidden");
    }

    if (waveSampleRate) {
      const khz = (waveSampleRate / 1000).toFixed(1).replace(/\.0$/, "");
      const chLabel = waveChannels >= 2 ? t("metaStereo") : t("metaMono");
      fmtEl.textContent = `${khz}kHz · ${chLabel}`;
      fmtEl.classList.remove("hidden");
    }
  }

  $("waveCloseBtn").addEventListener("click", () => {
    $("previewAudio").pause();
    $("waveBox").classList.add("hidden");
    updateStageLayout();
  });

  function drawMainWaveform() {
    if (!waveData || $("waveBox").classList.contains("hidden") || $("waveAnalyzeView").classList.contains("hidden")) return;
    const audio = $("previewAudio");
    const dur = waveData.duration || audio.duration || 0;
    const cur = waveHasStarted ? audio.currentTime : 0;
    const playRatio = (waveHasStarted || !audio.paused) && dur > 0
      ? Math.max(0, Math.min(1, cur / dur))
      : -1;

    $("waveTimeLabel").textContent = `${fmtShort(cur)} / ${fmtShort(dur)}`;

    // WHY: Top input audio waveform is ALWAYS fixed GREEN and strictly whole-clip playback (no hover/seek/drag).
    renderProWaveform($("waveCanvas"), waveData, {
      palette: "green",
      showRuler: true,
      baseOffset: waveBaseOffset,
      durationHint: dur,
      playRatio,
      hoverRatio: -1,
    });
  }

  function startWavePlayheadLoop() {
    if (wavePlayheadRaf) cancelAnimationFrame(wavePlayheadRaf);
    const tick = () => {
      drawMainWaveform();
      if (!$("previewAudio").paused) {
        wavePlayheadRaf = requestAnimationFrame(tick);
      } else {
        wavePlayheadRaf = null;
      }
    };
    wavePlayheadRaf = requestAnimationFrame(tick);
  }

  function toggleMainWavePlayback(forcePlayFromStart = false) {
    const audio = $("previewAudio");
    if (!audio.src || !waveData) return;
    if (!forcePlayFromStart && !audio.paused) {
      audio.pause();
      $("wavePlayBtn").textContent = t("wavePlay");
      drawMainWaveform();
      return;
    }
    if (!dockAudio.paused) dockAudio.pause();
    if (forcePlayFromStart || !waveHasStarted || audio.ended) {
      audio.currentTime = 0;
    }
    waveHasStarted = true;
    audio.play().catch(() => {});
    $("wavePlayBtn").textContent = t("wavePause");
    startWavePlayheadLoop();
  }

  $("wavePlayBtn").addEventListener("click", () => toggleMainWavePlayback(false));
  $("previewAudio").addEventListener("ended", () => {
    waveHasStarted = false;
    $("previewAudio").currentTime = 0;
    $("wavePlayBtn").textContent = t("wavePlay");
    drawMainWaveform();
  });

  window.addEventListener("resize", () => {
    drawMainWaveform();
    drawDockWaveform();
  });

  // --- Bottom Full-Width Music Player Dock (BLUE Full Song + GREEN Match + Draw-to-Loop Segment) ---
  function renderArtInto(el, artworkUrl, includePlayOverlay = false) {
    if (artworkUrl) {
      el.innerHTML = `<img src="${esc(artworkUrl)}" alt="" />${includePlayOverlay ? `<div class="track-art-overlay">${PLAY_SVG}</div>` : ""}`;
      const img = el.querySelector("img");
      img.onerror = () => {
        el.innerHTML = `${NOTE_SVG}${includePlayOverlay ? `<div class="track-art-overlay">${PLAY_SVG}</div>` : ""}`;
      };
    } else {
      el.innerHTML = `${NOTE_SVG}${includePlayOverlay ? `<div class="track-art-overlay">${PLAY_SVG}</div>` : ""}`;
    }
  }

  function clearDockSegment() {
    dockCutStart = null;
    dockCutEnd = null;
    dockDraftStart = null;
    dockDraftEnd = null;
    updateDockUI();
  }

  function getDockDuration() {
    const activeSrc = dockState.sourceMode === "clip" ? dockState.clipUrl : dockState.trackUrl;
    const isLoaded = dockAudio.getAttribute("data-src-key") === activeSrc && Number.isFinite(dockAudio.duration) && dockAudio.duration > 0;
    if (isLoaded) return dockAudio.duration;
    return (dockWaveData && dockWaveData.duration) || (dockState.sourceMode === "clip" ? dockState.clipDurationHint : dockState.durationHint) || 0;
  }

  function enforceDockSegmentBounds() {
    if (dockCutStart == null || dockCutEnd == null || dockAudio.paused) return;
    if (dockAudio.currentTime < dockCutStart - 0.08) {
      dockAudio.currentTime = dockCutStart;
    } else if (dockAudio.currentTime >= dockCutEnd - 0.04) {
      // Strictly keep playback cycling inside the user-drawn segment until cancelled!
      dockAudio.currentTime = dockCutStart;
    }
  }

  function prepareDockForJob(job, autoplay = false, seekTo = null, preferredSource = null) {
    if (!job || job.status !== "succeeded") return;
    const rep = job.result || {};
    const w = rep.winner || (job.kind === "verify" ? rep : null);
    const clip = rep.clip;
    const hasTrackCandidate = Boolean(job.has_track || (w && w.candidate_url) || job.title);
    const hasClip = Boolean(job.has_clip);
    if (!hasTrackCandidate && !hasClip) return;

    const chosenSource = preferredSource || (hasTrackCandidate ? "track" : "clip");
    const switchingTrack = dockState.jobId !== job.id || dockState.sourceMode !== chosenSource;
    if (switchingTrack) {
      dockCutStart = null;
      dockCutEnd = null;
      dockDraftStart = null;
      dockDraftEnd = null;
    }

    dockState = {
      ...dockState,
      jobId: job.id,
      title: (w && w.candidate_title) || job.title || job.source_title || job.target,
      artist: (w && w.candidate_artist) || job.artist || rep.source?.uploader || "",
      artworkUrl: deriveArtworkUrl(w && w.candidate_url),
      sourceMode: chosenSource,
      trackUrl: hasTrackCandidate ? withKeyQuery(`/api/v1/jobs/${job.id}/track`) : "",
      clipUrl: hasClip ? withKeyQuery(`/api/v1/jobs/${job.id}/clip`) : "",
      trackWaveUrl: hasTrackCandidate ? withKeyQuery(`/api/v1/jobs/${job.id}/waveform?source=track&bins=520`) : "",
      clipWaveUrl: hasClip ? withKeyQuery(`/api/v1/jobs/${job.id}/waveform?source=clip&bins=420`) : "",
      downloadTrackUrl: hasTrackCandidate ? withKeyQuery(`/api/v1/jobs/${job.id}/track?download=1`) : "",
      downloadClipUrl: hasClip ? withKeyQuery(`/api/v1/jobs/${job.id}/clip?download=1`) : "",
      matchStart: w && w.best_start_seconds != null ? Number(w.best_start_seconds) : null,
      matchEnd: w && w.best_end_seconds != null ? Number(w.best_end_seconds) : null,
      durationHint: (w && w.candidate_duration_seconds) ? Number(w.candidate_duration_seconds) : 0,
      clipDurationHint: (clip && clip.duration_seconds) ? Number(clip.duration_seconds) : 0,
      pendingSeek: seekTo,
    };

    $("musicDock").classList.remove("hidden");
    renderArtInto($("dockArt"), dockState.artworkUrl, false);
    updateDockUI();
    loadActiveDockWaveform();

    if (autoplay) {
      loadAndPlayDockAudio(seekTo);
    }
  }

  async function loadActiveDockWaveform() {
    const waveUrl = dockState.sourceMode === "clip" ? dockState.clipWaveUrl : dockState.trackWaveUrl;
    if (!waveUrl) {
      dockWaveData = null;
      drawDockWaveform();
      return;
    }
    if (waveformCache.has(waveUrl)) {
      dockWaveData = waveformCache.get(waveUrl);
      drawDockWaveform();
      return;
    }
    dockWaveData = null;
    drawDockWaveform();
    try {
      const data = await fetchServerWaveform(waveUrl);
      const stillActive = (dockState.sourceMode === "clip" ? dockState.clipWaveUrl : dockState.trackWaveUrl) === waveUrl;
      if (stillActive) {
        dockWaveData = data;
        if (data && data.duration && !dockState.durationHint && dockState.sourceMode === "track") {
          dockState.durationHint = data.duration;
        }
        updateDockUI();
      }
    } catch (_) {
      drawDockWaveform();
    }
  }

  async function playTracklistEntry(entry) {
    // WHY: Every played song must enter the Left Context Sidebar — persist into SQLite Library first.
    const liveId = `live-resolve-${Date.now()}`;
    upsertLiveItem({
      id: liveId,
      dot: "running",
      title: entry.title || "Track",
      subtitle: t("statusResolving"),
      tag: t("kindTrack"),
      removable: false,
    });

    try {
      const res = await apiFetch("/api/v1/tracks/resolve", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: entry.url || null, title: entry.title || "", artist: entry.artist || "" }),
      });
      removeLiveItem(liveId);
      await refreshHistory();
      if (res.job) {
        prepareDockForJob(res.job, true, 0, "track");
      }
    } catch (err) {
      removeLiveItem(liveId);
      alert(err.message);
    }
  }

  function loadAndPlayDockAudio(seekTo = null) {
    const src = dockState.sourceMode === "clip" ? dockState.clipUrl : dockState.trackUrl;
    if (!src) return;
    $("previewAudio").pause();
    $("wavePlayBtn").textContent = t("wavePlay");

    // If a custom segment cut is active and no explicit seek inside it was passed, start at cutStart
    let effectiveSeek = seekTo;
    if (dockCutStart != null && dockCutEnd != null) {
      if (effectiveSeek == null || effectiveSeek < dockCutStart || effectiveSeek >= dockCutEnd) {
        effectiveSeek = dockCutStart;
      }
    }

    const sameSrc = dockAudio.getAttribute("data-src-key") === src;
    dockState.autoplayBlocked = false;
    if (sameSrc && dockAudio.readyState >= 1) {
      if (effectiveSeek != null && Number.isFinite(effectiveSeek)) {
        dockAudio.currentTime = Math.max(0, Math.min(dockAudio.duration || effectiveSeek, effectiveSeek));
      }
      dockAudio.play().catch(() => {
        dockState.autoplayBlocked = true;
        updateDockUI();
      });
      updateDockUI();
      startDockWaveLoop();
      return;
    }

    dockState.loading = true;
    if (effectiveSeek != null || !sameSrc) {
      dockState.pendingSeek = effectiveSeek;
    }
    updateDockUI();

    dockAudio.setAttribute("data-src-key", src);
    dockAudio.src = src;
    dockAudio.load();
    dockAudio.play().catch(() => {
      dockState.loading = false;
      dockState.autoplayBlocked = true;
      updateDockUI();
    });
  }

  function drawDockWaveform() {
    if ($("musicDock").classList.contains("hidden")) return;
    const activeSrc = dockState.sourceMode === "clip" ? dockState.clipUrl : dockState.trackUrl;
    const isLoaded = dockAudio.getAttribute("data-src-key") === activeSrc && Number.isFinite(dockAudio.duration) && dockAudio.duration > 0;
    const dur = getDockDuration();
    const cur = isLoaded ? dockAudio.currentTime : 0;
    const playRatio = dur > 0 ? Math.max(0, Math.min(1, cur / dur)) : 0;

    const isFullTrack = dockState.sourceMode === "track";
    const showMatch = isFullTrack && dockState.matchStart != null && dur > 0;
    const mStart = showMatch ? dockState.matchStart / dur : null;
    const mEnd = showMatch ? ((dockState.matchEnd != null ? dockState.matchEnd : dockState.matchStart + 10) / dur) : null;

    // Show live draft drag selection or active committed loop segment
    const effCutStart = dockDraftStart != null ? dockDraftStart : dockCutStart;
    const effCutEnd = dockDraftEnd != null ? dockDraftEnd : dockCutEnd;
    const cutStartRatio = effCutStart != null && effCutEnd != null && dur > 0 ? effCutStart / dur : null;
    const cutEndRatio = effCutStart != null && effCutEnd != null && dur > 0 ? effCutEnd / dur : null;

    renderProWaveform($("dockWaveCanvas"), dockWaveData, {
      palette: isFullTrack ? "blue" : "green",
      showRuler: true,
      durationHint: dur,
      playRatio,
      matchStartRatio: mStart,
      matchEndRatio: mEnd,
      cutStartRatio,
      cutEndRatio,
      hoverRatio: dockWaveHoverRatio,
    });
  }

  function startDockWaveLoop() {
    if (dockWaveRaf) cancelAnimationFrame(dockWaveRaf);
    const tick = () => {
      enforceDockSegmentBounds();
      const dur = getDockDuration();
      const activeSrc = dockState.sourceMode === "clip" ? dockState.clipUrl : dockState.trackUrl;
      const cur = dockAudio.getAttribute("data-src-key") === activeSrc ? dockAudio.currentTime : 0;
      $("dockTimeInline").textContent = `${fmtShort(cur)} / ${fmtShort(dur)}`;
      drawDockWaveform();
      if (!dockAudio.paused && !dockAudio.ended) {
        dockWaveRaf = requestAnimationFrame(tick);
      } else {
        dockWaveRaf = null;
      }
    };
    dockWaveRaf = requestAnimationFrame(tick);
  }

  function updateDockUI() {
    const isPlaying = !dockAudio.paused && !dockAudio.ended && dockAudio.currentSrc;
    $("dockTitle").textContent = dockState.title || "—";
    $("dockArtist").textContent = dockState.loading ? t("loadingTrack") : (dockState.artist || "—");
    $("dockEq").classList.toggle("hidden", !isPlaying);
    $("dockPlayBtn").innerHTML = dockState.loading ? `<span class="spinner"></span>` : (isPlaying ? PAUSE_SVG : PLAY_SVG);
    $("dockPlayBtn").classList.toggle("autoplay-pulse", Boolean(dockState.autoplayBlocked && !isPlaying && !dockState.loading));

    const hasTrack = Boolean(dockState.trackUrl);
    const hasClip = Boolean(dockState.clipUrl);
    $("dockSrcTrackBtn").disabled = !hasTrack;
    $("dockSrcClipBtn").disabled = !hasClip;
    $("dockSrcTrackBtn").classList.toggle("active", dockState.sourceMode === "track");
    $("dockSrcClipBtn").classList.toggle("active", dockState.sourceMode === "clip");
    $("dockSrcSwitch").classList.toggle("hidden", !(hasTrack && hasClip));

    const dlUrl = dockState.sourceMode === "clip" ? dockState.downloadClipUrl : dockState.downloadTrackUrl;
    $("dockDownloadBtn").classList.toggle("hidden", !dlUrl);
    if (dlUrl) $("dockDownloadBtn").href = dlUrl;

    $("dockLoopBtn").classList.toggle("active-toggle", dockState.loop);

    const activeSrc = dockState.sourceMode === "clip" ? dockState.clipUrl : dockState.trackUrl;
    const isLoaded = dockAudio.getAttribute("data-src-key") === activeSrc && Number.isFinite(dockAudio.duration) && dockAudio.duration > 0;
    const dur = getDockDuration();
    const cur = isLoaded ? dockAudio.currentTime : 0;
    $("dockTimeInline").textContent = `${fmtShort(cur)} / ${fmtShort(dur)}`;

    const showMatch = dockState.sourceMode === "track" && dockState.matchStart != null && dur > 0;
    $("dockJumpBtn").classList.toggle("hidden", !showMatch);
    if (showMatch) {
      $("dockJumpLabel").textContent = `↦ ${fmtShort(dockState.matchStart)}`;
    }

    const hasCut = dockCutStart != null && dockCutEnd != null;
    $("dockClearSegBtn").classList.toggle("hidden", !hasCut);
    if (hasCut) {
      $("dockSegLabel").textContent = `${t("dockSegPrefix")} ${fmtShort(dockCutStart)}–${fmtShort(dockCutEnd)}`;
    }

    drawDockWaveform();

    document.querySelectorAll("[data-job-id]").forEach((el) => {
      const playingThis = el.dataset.jobId === dockState.jobId && isPlaying;
      el.classList.toggle("playing", playingThis);
      const pb = el.querySelector(".history-play");
      if (pb) pb.textContent = playingThis ? "❚❚" : "▶";
    });
  }

  dockAudio.addEventListener("loadedmetadata", () => {
    if (dockState.pendingSeek != null && Number.isFinite(dockState.pendingSeek) && dockAudio.duration > 0) {
      dockAudio.currentTime = Math.max(0, Math.min(dockAudio.duration - 0.5, dockState.pendingSeek));
      dockState.pendingSeek = null;
    }
    updateDockUI();
  });
  dockAudio.addEventListener("playing", () => {
    dockState.loading = false;
    dockState.autoplayBlocked = false;
    updateDockUI();
    startDockWaveLoop();
  });
  dockAudio.addEventListener("pause", updateDockUI);
  dockAudio.addEventListener("timeupdate", () => {
    enforceDockSegmentBounds();
    updateDockUI();
  });
  dockAudio.addEventListener("ended", () => {
    if (dockCutStart != null && dockCutEnd != null) {
      dockAudio.currentTime = dockCutStart;
      dockAudio.play().catch(() => {});
    } else if (dockState.loop) {
      dockAudio.currentTime = 0;
      dockAudio.play().catch(() => {});
    } else {
      updateDockUI();
    }
  });
  dockAudio.addEventListener("error", () => {
    dockState.loading = false;
    updateDockUI();
  });

  $("dockPlayBtn").addEventListener("click", () => {
    const activeSrc = dockState.sourceMode === "clip" ? dockState.clipUrl : dockState.trackUrl;
    if (!activeSrc) return;
    if (dockAudio.getAttribute("data-src-key") === activeSrc && !dockAudio.paused) {
      dockAudio.pause();
    } else {
      loadAndPlayDockAudio(null);
    }
  });

  $("dockSrcTrackBtn").addEventListener("click", () => {
    if (!dockState.trackUrl || dockState.sourceMode === "track") return;
    clearDockSegment();
    dockState.sourceMode = "track";
    loadActiveDockWaveform();
    loadAndPlayDockAudio(0);
  });

  $("dockSrcClipBtn").addEventListener("click", () => {
    if (!dockState.clipUrl || dockState.sourceMode === "clip") return;
    clearDockSegment();
    dockState.sourceMode = "clip";
    loadActiveDockWaveform();
    loadAndPlayDockAudio(0);
  });

  $("dockJumpBtn").addEventListener("click", () => {
    if (dockState.matchStart == null) return;
    clearDockSegment();
    const switched = dockState.sourceMode !== "track";
    dockState.sourceMode = "track";
    if (switched) loadActiveDockWaveform();
    loadAndPlayDockAudio(dockState.matchStart);
  });

  $("dockClearSegBtn").addEventListener("click", clearDockSegment);

  $("dockLoopBtn").addEventListener("click", () => {
    dockState.loop = !dockState.loop;
    dockAudio.loop = dockState.loop;
    updateDockUI();
  });

  // Bottom Full-Width Waveform: Click to Seek, Drag to Draw Custom A-B Loop Segment!
  function dockClientXToRatio(clientX) {
    const rect = $("dockWaveWrap").getBoundingClientRect();
    return Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
  }

  $("dockWaveWrap").addEventListener("mousedown", (e) => {
    const dur = getDockDuration();
    if (dur <= 0) return;
    dockDragActive = true;
    dockDragMoved = false;
    dockDragStartX = e.clientX;
    dockDragAnchorSec = dockClientXToRatio(e.clientX) * dur;
    dockDraftStart = null;
    dockDraftEnd = null;
  });

  $("dockWaveWrap").addEventListener("mousemove", (e) => {
    dockWaveHoverRatio = dockClientXToRatio(e.clientX);
    if (!dockDragActive) drawDockWaveform();
  });

  $("dockWaveWrap").addEventListener("mouseleave", () => {
    dockWaveHoverRatio = -1;
    drawDockWaveform();
  });

  window.addEventListener("mousemove", (e) => {
    if (!dockDragActive) return;
    const dur = getDockDuration();
    if (dur <= 0) return;
    if (Math.abs(e.clientX - dockDragStartX) >= 6) {
      dockDragMoved = true;
      const curSec = dockClientXToRatio(e.clientX) * dur;
      dockDraftStart = Math.min(dockDragAnchorSec, curSec);
      dockDraftEnd = Math.max(dockDragAnchorSec, curSec);
      dockWaveHoverRatio = dockClientXToRatio(e.clientX);
      drawDockWaveform();
    }
  });

  window.addEventListener("mouseup", (e) => {
    if (!dockDragActive) return;
    dockDragActive = false;
    const dur = getDockDuration();
    if (dur <= 0) {
      dockDraftStart = null;
      dockDraftEnd = null;
      return;
    }

    if (dockDragMoved && dockDraftStart != null && dockDraftEnd != null && (dockDraftEnd - dockDraftStart) >= 1.0) {
      // Commit custom drawn A-B segment and immediately loop inside it!
      dockCutStart = dockDraftStart;
      dockCutEnd = dockDraftEnd;
      dockDraftStart = null;
      dockDraftEnd = null;
      updateDockUI();
      loadAndPlayDockAudio(dockCutStart);
      return;
    }

    dockDraftStart = null;
    dockDraftEnd = null;

    // Quick click: seek directly (if clicking outside an active segment, cancel cut & resume full song)
    const targetSec = dockClientXToRatio(e.clientX) * dur;
    if (dockCutStart != null && dockCutEnd != null && (targetSec < dockCutStart || targetSec > dockCutEnd)) {
      dockCutStart = null;
      dockCutEnd = null;
    }
    updateDockUI();
    loadAndPlayDockAudio(targetSec);
  });

  $("dockVolSlider").addEventListener("input", (e) => {
    dockAudio.volume = Number(e.target.value);
    dockAudio.muted = dockAudio.volume === 0;
  });

  $("dockMuteBtn").addEventListener("click", () => {
    dockAudio.muted = !dockAudio.muted;
    $("dockVolSlider").value = dockAudio.muted ? "0" : String(dockAudio.volume || 0.88);
  });

  async function stepLibraryTrack(delta) {
    const playable = libraryJobs.filter((j) => j.status === "succeeded" && (j.title || j.has_clip || j.has_track));
    if (!playable.length) return;
    const curIdx = playable.findIndex((j) => j.id === dockState.jobId);
    const nextIdx = curIdx < 0 ? 0 : (curIdx + delta + playable.length) % playable.length;
    const targetJob = await apiFetch(`/api/v1/jobs/${playable[nextIdx].id}`);
    openJob(targetJob.id);
    prepareDockForJob(targetJob, true, 0);
  }

  $("dockPrevBtn").addEventListener("click", () => stepLibraryTrack(-1));
  $("dockNextBtn").addEventListener("click", () => stepLibraryTrack(1));

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && dockCutStart != null) {
      clearDockSegment();
      return;
    }
    if (e.code !== "Space") return;
    const tag = (e.target && e.target.tagName || "").toUpperCase();
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || tag === "BUTTON") return;
    if ($("musicDock").classList.contains("hidden")) return;
    e.preventDefault();
    $("dockPlayBtn").click();
  });

  // --- Unified Submit Handler (Promotes Staged Context Entry Smoothly into SQLite Job) ---
  function findMatchingLiveItemForTarget(target) {
    return liveSidebarItems.find((x) => x.target === target || x.id === activeLiveId) || null;
  }

  async function submitPrimary(opts = {}) {
    const forceSingleFull = Boolean(opts.forceSingleFull);
    const selectedRange = (!forceSingleFull && activeScope === "range") ? ($("rangeInput").value.trim() || null) : null;

    if (!forceSingleFull && activeMode === "tracklist") {
      const target = $("targetInput").value.trim();
      if (!target) return alert(t("alertEmptyTarget"));
      const matched = findMatchingLiveItemForTarget(target);
      const stagedDb = libraryJobs.find((j) => j.kind === "imported" && j.status === "staged" && j.target === target);
      if (matched) removeLiveItem(matched.id);
      upsertLiveItem({
        id: "live-submit",
        dot: "running",
        title: (matched && matched.title) || (stagedDb && stagedDb.source_title) || target,
        subtitle: t("statusQueued"),
        tag: t("kindTracklist"),
        removable: false,
      });
      try {
        const job = await apiFetch("/api/v1/tracklist", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            target,
            time_range: selectedRange,
            step: 35,
            verify: false,
            source_job_id: stagedDb ? stagedDb.id : null,
          }),
        });
        removeLiveItem("live-submit");
        await refreshHistory();
        openJob(job.id);
      } catch (err) {
        removeLiveItem("live-submit");
        alert(err.message);
      }
      return;
    }

    if (pendingBatchTargets.length >= 2) {
      const sel = getEnabledSourceSelection();
      if (!sel.engines.length && !sel.libraryDirs.length && !sel.clues) {
        return alert(t("srcNoEnabled"));
      }
      const targets = [...pendingBatchTargets];
      clearPendingBatch();
      syncModeCopy();
      const items = targets.map((target) => ({
        target,
        intro: false,
        time_range: selectedRange,
        engines: sel.engines,
        force_side: false,
        speed_scan: true,
        clues: sel.clues,
        auto_search_clues: sel.clues,
        library_dirs: settingsState.allowLocalPaths ? sel.libraryDirs : undefined,
        offline: sel.offline,
      }));
      try {
        const res = await apiFetch("/api/v1/batch", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ items }),
        });
        await refreshHistory();
        openBatch(res.batch_id);
      } catch (err) {
        alert(err.message);
      }
      return;
    }

    const target = $("targetInput").value.trim();
    if (!target) return alert(t("alertEmptyTarget"));
    const sel = getEnabledSourceSelection();
    if (!sel.engines.length && !sel.libraryDirs.length && !sel.clues) {
      return alert(t("srcNoEnabled"));
    }
    seedLiveSourceStatesForSearch(target);

    const matched = findMatchingLiveItemForTarget(target);
    const stagedDb = libraryJobs.find((j) => j.kind === "imported" && j.status === "staged" && j.target === target);
    const submitTitle = (matched && matched.title) || (stagedDb && stagedDb.source_title) || target;
    if (matched) removeLiveItem(matched.id);
    upsertLiveItem({
      id: "live-submit",
      dot: "running",
      title: submitTitle,
      subtitle: t("statusQueued"),
      tag: t("kindIdentify"),
      removable: false,
    });
    const payload = {
      target,
      // WHY: Keeping intro=false lets ingest_media honour ?t= timestamps while still auto-clipping long openings.
      // Vocal cancellation (L-R) runs automatically in backend fallback when needed, without manual user toggle.
      intro: false,
      time_range: selectedRange,
      engines: sel.engines,
      force_side: false,
      speed_scan: true,
      clues: sel.clues,
      auto_search_clues: sel.clues,
      library_dirs: settingsState.allowLocalPaths ? sel.libraryDirs : undefined,
      offline: sel.offline,
      source_job_id: stagedDb ? stagedDb.id : null,
    };
    try {
      const job = await apiFetch("/api/v1/identify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      pendingAutoplayJobId = job.id;
      removeLiveItem("live-submit");
      await refreshHistory();
      openJob(job.id);
    } catch (err) {
      clearLiveSourceStates();
      removeLiveItem("live-submit");
      alert(err.message);
    }
  }

  $("startActionBtn").addEventListener("click", submitPrimary);
  $("targetInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") submitPrimary();
  });
  $("rangeInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") submitPrimary();
  });

  // --- Inline Auto-Batch Polling ---
  function stopActiveStreams() {
    if (activeSSE) {
      activeSSE.close();
      activeSSE = null;
    }
    if (activeBatchTimer) {
      clearInterval(activeBatchTimer);
      activeBatchTimer = null;
    }
  }

  function openBatch(batchId) {
    stopActiveStreams();
    activeJobId = null;
    activeLiveId = null;
    activeJobData = null;
    $("resultCard").classList.remove("hidden");
    $("liveLogWrap").classList.add("hidden");
    updateStageLayout();

    const tick = async () => {
      try {
        const b = await apiFetch(`/api/v1/batches/${batchId}`);
        activeBatchData = b;
        renderBatch(b);
        refreshHistory();
        if (b.status === "completed") {
          clearInterval(activeBatchTimer);
          activeBatchTimer = null;
        }
      } catch (_) {}
    };
    tick();
    activeBatchTimer = setInterval(tick, 2200);
  }

  function renderBatch(b) {
    const done = b.succeeded + b.failed;
    const isDone = b.status === "completed";
    $("resultContent").innerHTML = `
      <div class="verdict-row">
        <span class="verdict-pill ${isDone ? "master" : "running"}">
          <span class="dot ${isDone ? "succeeded" : "running"}"></span>
          ${esc(t("batchProgress"))} · ${done}/${b.total}
        </span>
        <span style="font-size:12px; color:var(--text-tertiary);">${esc(t(isDone ? "batchDone" : "batchRunning"))}</span>
      </div>
      <table class="data-table" style="margin-top:14px;">
        <thead><tr><th>${esc(t("colTarget"))}</th><th>${esc(t("colStatus"))}</th><th>${esc(t("colResult"))}</th><th>${esc(t("colAction"))}</th></tr></thead>
        <tbody>
          ${b.jobs
            .map(
              (j) => `
            <tr>
              <td style="max-width:220px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${esc(j.source_title || j.target)}</td>
              <td><span class="dot ${esc(j.status)}" style="display:inline-block;margin-right:6px;"></span>${esc(statusLabel(j.status) || verdictLabel(j.verdict))}</td>
              <td>${esc(j.title || j.error || verdictLabel(j.verdict) || "—")}</td>
              <td><button class="btn-pill-soft" style="height:24px;padding:0 10px;" data-open-job="${esc(j.id)}">${esc(t("detailBtn"))}</button></td>
            </tr>`
            )
            .join("")}
        </tbody>
      </table>
    `;
    $("resultContent")
      .querySelectorAll("[data-open-job]")
      .forEach((el) => el.addEventListener("click", () => openJob(el.dataset.openJob)));
  }

  // --- Open Job, Live SSE & Auto-Sync Green Input Waveform + Blue/Green Full-Width Music Dock ---
  async function openJob(jobId) {
    stopActiveStreams();
    activeBatchData = null;
    activeLiveId = null;

    let job;
    try {
      job = await apiFetch(`/api/v1/jobs/${jobId}`);
    } catch (_) {
      activeJobId = null;
      activeJobData = null;
      $("resultCard").classList.add("hidden");
      updateStageLayout();
      renderSidebar();
      return;
    }

    activeJobId = jobId;
    activeJobData = job;
    renderSidebar();

    // Archived imported file (staged before identification): show its persisted green waveform cleanly
    if (job.kind === "imported") {
      clearLiveSourceStates();
      setInputSource("upload");
      $("targetInput").value = job.target;
      $("resultCard").classList.add("hidden");
      updateStageLayout();
      if (job.has_clip) {
        try {
          const wf = await fetchServerWaveform(withKeyQuery(`/api/v1/jobs/${job.id}/waveform?source=clip&bins=420`));
          if (wf && activeJobId === job.id) {
            showWaveAnalysis({
              title: job.source_title || t("wavePreview"),
              audioUrl: withKeyQuery(`/api/v1/jobs/${job.id}/clip`),
              baseOffset: 0,
              wave: wf,
              silenceGaps: [],
            });
          }
        } catch (_) {}
      }
      return;
    }

    // Restore saved source states calmly when viewing a completed job (no pop re-animation)
    if (job.status === "succeeded" || job.status === "failed") {
      liveSourceStates.clear();
      poppedHitSourceId = null;
      const savedStates = job.result && job.result.source_states;
      if (savedStates && typeof savedStates === "object") {
        Object.entries(savedStates).forEach(([sid, st]) => {
          if (st && typeof st === "object") liveSourceStates.set(sid, { source_id: sid, ...st });
        });
      }
      renderSourceRail();
    }

    $("resultCard").classList.remove("hidden");
    updateStageLayout();
    renderJob(job);
    syncJobVisuals(job);

    if (job.status === "queued" || job.status === "running") {
      $("liveLogWrap").classList.remove("hidden");
      $("liveLogBox").innerHTML = "";
      const es = new EventSource(withKeyQuery(`/api/v1/jobs/${jobId}/events`));
      activeSSE = es;
      es.onmessage = async (ev) => {
        const msg = JSON.parse(ev.data);
        if (msg.type === "source_state" && msg.source_id) {
          const prev = liveSourceStates.get(msg.source_id);
          liveSourceStates.set(msg.source_id, msg);
          if (msg.state === "hit" && (!prev || prev.state !== "hit")) {
            poppedHitSourceId = msg.source_id;
          }
          renderSourceRail();
        } else if (msg.type === "clip_ready") {
          // Immediately render green input waveform & update archived sidebar title as soon as Stage 1 extracts audio!
          refreshHistory();
          if (activeJobId === jobId && !recActive) {
            try {
              const wf = await fetchServerWaveform(withKeyQuery(`/api/v1/jobs/${jobId}/waveform?source=clip&bins=420`));
              if (wf && activeJobId === jobId) {
                const c = msg.clip || {};
                showWaveAnalysis({
                  title: msg.source_title || t("wavePreview"),
                  audioUrl: withKeyQuery(`/api/v1/jobs/${jobId}/clip`),
                  baseOffset: c.start_seconds || 0,
                  wave: {
                    ...wf,
                    rmsDb: c.rms_db != null ? c.rms_db : wf.rmsDb,
                    speechRatio: c.speech_energy_ratio != null ? c.speech_energy_ratio : wf.speechRatio,
                  },
                  silenceGaps: [],
                });
              }
            } catch (_) {}
          }
        } else if (msg.type === "progress") {
          liveProgressByJob.set(jobId, msg.message);
          renderSidebar();
          const line = document.createElement("div");
          line.className = "log-line";
          line.textContent = `▸ ${msg.message}`;
          $("liveLogBox").appendChild(line);
          $("liveLogBox").scrollTop = $("liveLogBox").scrollHeight;
        } else if (msg.type === "done") {
          es.close();
          activeSSE = null;
          liveProgressByJob.delete(jobId);
          activeJobData = msg.job;
          const savedStates = msg.job && msg.job.result && msg.job.result.source_states;
          if (savedStates && typeof savedStates === "object") {
            Object.entries(savedStates).forEach(([sid, st]) => {
              if (st && typeof st === "object") {
                const prev = liveSourceStates.get(sid);
                liveSourceStates.set(sid, { source_id: sid, ...st });
                if (st.state === "hit" && (!prev || prev.state !== "hit")) {
                  poppedHitSourceId = sid;
                }
              }
            });
            renderSourceRail();
          }
          renderJob(msg.job);

          const shouldAutoplay = pendingAutoplayJobId === jobId;
          if (shouldAutoplay) pendingAutoplayJobId = null;
          const winnerObj = msg.job && msg.job.result && msg.job.result.winner;
          const hasPlayableTrack = Boolean(
            msg.job && msg.job.status === "succeeded" && (msg.job.has_track || (winnerObj && winnerObj.candidate_url) || msg.job.title)
          );
          if (shouldAutoplay && hasPlayableTrack) {
            // Auto-emit verified track straight into the bottom waveform player & start at the green matched beat
            const matchStart = winnerObj && winnerObj.best_start_seconds != null ? Number(winnerObj.best_start_seconds) : 0;
            prepareDockForJob(msg.job, true, matchStart, "track");
            syncJobVisuals(msg.job, { skipDock: true });
          } else {
            syncJobVisuals(msg.job);
          }
          refreshHistory();
        }
      };
      es.onerror = () => {
        es.close();
        activeSSE = null;
      };
    }
  }

  async function syncJobVisuals(job, opts = {}) {
    if (!job || job.status !== "succeeded") return;
    if (!opts.skipDock && (dockAudio.paused || !dockAudio.currentSrc)) {
      prepareDockForJob(job, false, null);
    }
    if (job.has_clip && !recActive) {
      const clip = job.result && job.result.clip;
      const srcTitle = job.result && job.result.source && job.result.source.title;
      const cleanName = srcTitle && !/^[a-f0-9]{16}$/i.test(srcTitle) ? srcTitle : t("wavePreview");
      try {
        const wf = await fetchServerWaveform(withKeyQuery(`/api/v1/jobs/${job.id}/waveform?source=clip&bins=420`));
        if (wf && activeJobId === job.id) {
          showWaveAnalysis({
            title: cleanName,
            audioUrl: withKeyQuery(`/api/v1/jobs/${job.id}/clip`),
            baseOffset: clip ? clip.start_seconds : 0,
            wave: {
              ...wf,
              rmsDb: clip && clip.rms_db != null ? clip.rms_db : wf.rmsDb,
              speechRatio: clip && clip.speech_energy_ratio != null ? clip.speech_energy_ratio : wf.speechRatio,
            },
            silenceGaps: [],
          });
        }
      } catch (_) {}
    } else if (!job.has_clip && !recActive) {
      $("waveBox").classList.add("hidden");
      updateStageLayout();
    }
  }

  function statusLabel(st) {
    if (st === "queued") return t("statusQueued");
    if (st === "running") return t("statusRunning");
    if (st === "failed") return t("statusFailed");
    if (st === "staged") return t("statusStaged");
    return "";
  }

  function verdictLabel(v) {
    const map = {
      VERIFIED_MASTER: t("verdictMaster"),
      VERIFIED_MODIFIED: t("verdictModified"),
      MELODY_MATCH: t("verdictMelody"),
      CLUES_FOUND: t("verdictClues"),
      UNIDENTIFIED: t("verdictNone"),
      TRACKLIST_DONE: t("verdictTracklist"),
      TRACK_SAVED: t("verdictSaved"),
    };
    return map[v] || "";
  }

  function badgeClass(v) {
    if (v === "VERIFIED_MASTER" || v === "TRACKLIST_DONE" || v === "TRACK_SAVED") return "master";
    if (v === "VERIFIED_MODIFIED") return "modified";
    if (v === "MELODY_MATCH" || v === "CLUES_FOUND") return "melody";
    return "none";
  }

  function matchPercent(w) {
    if (!w) return "";
    if (w.verdict === "MELODY_MATCH" && w.chroma_similarity != null) {
      return `${Math.min(100, Math.max(0, Math.round(Number(w.chroma_similarity) * 100)))}%`;
    }
    const raw = Math.abs(Number(w.best_ncc || 0));
    return `${Math.min(100, Math.max(0, Math.round(raw * 100)))}%`;
  }

  function renderJob(job) {
    const box = $("resultContent");
    const logWrap = $("liveLogWrap");

    if (job.status === "queued" || job.status === "running") {
      box.innerHTML = `
        <div class="verdict-row">
          <span class="verdict-pill running"><span class="dot running"></span>${esc(statusLabel(job.status))}</span>
          <span class="mono" style="font-size:11.5px; color:var(--text-tertiary);">${esc(job.id)}</span>
        </div>
        <div class="result-title" style="font-size:16px; margin-top:10px;">${esc(job.source_title || job.target)}</div>
      `;
      return;
    }

    logWrap.classList.add("hidden");

    if (job.status === "failed") {
      box.innerHTML = `
        <span class="verdict-pill none">${esc(t("statusFailed"))}</span>
        <div class="result-title" style="font-size:16px; margin-top:10px;">${esc(job.target)}</div>
        <p style="color:var(--red); font-size:12.5px; margin:8px 0 0;">${esc(job.error || "")}</p>
      `;
      return;
    }

    if (job.kind === "tracklist" && job.result) {
      const entries = job.result.entries || [];
      box.innerHTML = `
        <span class="verdict-pill master">${esc(t("verdictTracklist"))} · ${entries.length}</span>
        <div class="result-title" style="margin-top:10px;">${esc(job.result.source?.title || job.target)}</div>
        ${entries.length ? `
          <table class="data-table" style="margin-top:12px;">
            <thead><tr><th></th><th>${esc(t("colTime"))}</th><th>${esc(t("colTrack"))}</th><th>${esc(t("colArtist"))}</th></tr></thead>
            <tbody>${entries.map((e, idx) => `
              <tr>
                <td style="width:32px;"><button class="ghost-btn" data-tl-play="${idx}" title="Play">▶</button></td>
                <td class="mono">${fmtShort(e.start_seconds)} – ${fmtShort(e.end_seconds)}</td>
                <td><strong>${esc(e.title)}</strong></td>
                <td>${esc(e.artist)}</td>
              </tr>`).join("")}</tbody>
          </table>` : `<p class="result-artist" style="margin-top:10px;">${esc(t("noTracklistFound"))}</p>`}
      `;
      box.querySelectorAll("[data-tl-play]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const entry = entries[Number(btn.dataset.tlPlay)];
          if (entry) playTracklistEntry(entry);
        });
      });
      return;
    }

    if (job.kind === "verify" && job.result) {
      const v = job.result;
      box.innerHTML = `
        <span class="verdict-pill ${badgeClass(v.verdict)}">${esc(verdictLabel(v.verdict))}</span>
        <div class="result-title" style="margin-top:10px;">${esc(v.candidate_title)}</div>
        <p class="result-artist">${esc(v.candidate_artist || "")}</p>
        <div class="stat-strip">
          <div class="stat-chip"><span class="stat-k">${esc(t("metricMatch"))}</span><span class="stat-v mono">${matchPercent(v)}</span></div>
          <div class="stat-chip"><span class="stat-k">${esc(t("metricSpan"))}</span><span class="stat-v mono">${fmtShort(v.best_start_seconds)} – ${fmtShort(v.best_end_seconds)}</span></div>
        </div>
      `;
      return;
    }

    // Identify / Saved Track Hero Card
    const rep = job.result || {};
    const w = rep.winner;
    const clip = rep.clip;
    const verifications = rep.verifications || [];
    const clues = rep.clues || [];
    const logs = job.logs || [];

    const hasTrack = Boolean(job.has_track || (w && w.candidate_url) || job.title);
    const trackDl = hasTrack ? withKeyQuery(`/api/v1/jobs/${job.id}/track?download=1`) : "";
    const clipDl = job.has_clip ? withKeyQuery(`/api/v1/jobs/${job.id}/clip?download=1`) : "";
    const mdDl = job.has_report ? withKeyQuery(`/api/v1/jobs/${job.id}/report.md`) : "";
    const srcTitleClean = rep.source?.title && !/^[a-f0-9]{16}$/i.test(rep.source.title) ? rep.source.title : "";

    let html = `
      <div class="verdict-row">
        <span class="verdict-pill ${badgeClass(rep.verdict || job.verdict)}">
          <span class="dot ${(rep.verdict === "VERIFIED_MASTER" || job.verdict === "TRACK_SAVED") ? "succeeded" : ""}"></span>
          ${esc(verdictLabel(rep.verdict || job.verdict))}
        </span>
        <div style="display:flex; gap:6px; flex-wrap:wrap;">
          ${w && w.candidate_url && /^https?:\/\//i.test(w.candidate_url) ? `<a class="btn-pill-soft" href="${esc(w.candidate_url)}" target="_blank" rel="noopener">↗ ${esc(t("openTrack"))}</a>` : (w && w.candidate_url ? `<span class="btn-pill-soft" style="cursor:default;">${esc(t("localLibTag"))}</span>` : "")}
          ${trackDl ? `<a class="btn-pill-soft" href="${trackDl}" download>↓ MP3</a>` : (clipDl ? `<a class="btn-pill-soft" href="${clipDl}" download>↓ ${esc(t("downloadClip"))}</a>` : "")}
          ${mdDl ? `<a class="btn-pill-soft" href="${mdDl}" download>↓ ${esc(t("downloadReport"))}</a>` : ""}
        </div>
      </div>

      <div class="track-hero">
        <div class="track-art-wrap" id="resultArtBtn" title="${esc(t("playOriginal"))}"></div>
        <div class="track-hero-info">
          <div class="result-title">${esc(w ? w.candidate_title : (job.title || srcTitleClean || t("verdictNone")))}</div>
          <p class="result-artist">${esc(w ? w.candidate_artist || "" : (job.artist || rep.source?.uploader || ""))}${srcTitleClean && w && srcTitleClean !== w.candidate_title ? ` · ${esc(srcTitleClean)}` : ""}</p>
        </div>
      </div>
    `;

    if (hasTrack || job.has_clip) {
      html += `
        <div class="play-actions-row">
          ${hasTrack ? `<button class="btn-pill-accent" id="cardPlayTrackBtn">▶ ${esc(t("playOriginal"))}</button>` : ""}
          ${hasTrack && w && w.best_start_seconds != null ? `<button class="btn-pill-soft" id="cardPlayMatchBtn">↦ ${esc(t("playFromMatch"))} (${fmtShort(w.best_start_seconds)})</button>` : ""}
          ${job.has_clip ? `<button class="btn-pill-soft" id="cardPlayClipBtn">▷ ${esc(t("playClip"))}</button>` : ""}
        </div>
      `;
    }

    if (w && w.best_ncc != null) {
      html += `
        <div class="stat-strip">
          <div class="stat-chip"><span class="stat-k">${esc(t("metricMatch"))}</span><span class="stat-v mono">${matchPercent(w)}</span></div>
          <div class="stat-chip"><span class="stat-k">${esc(t("metricSpan"))}</span><span class="stat-v mono">${fmtShort(w.best_start_seconds)} – ${fmtShort(w.best_end_seconds)}</span></div>
          ${clip ? `<div class="stat-chip"><span class="stat-k">${esc(t("metricClip"))}</span><span class="stat-v mono">${fmtShort(clip.start_seconds)} – ${fmtShort(clip.end_seconds)}</span></div>` : ""}
        </div>
      `;
    } else if (rep.suggested_queries && rep.suggested_queries.length) {
      html += `<p class="result-artist" style="margin-top:12px;">${esc(t("suggestedQueries"))}: <strong>${esc(rep.suggested_queries.join(" · "))}</strong></p>`;
    }

    if (verifications.length) {
      html += `
        <details class="iceberg-drawer" style="margin-top:12px;">
          <summary>
            <span>${esc(t("drawerEvidence"))} (${verifications.length})</span>
            <svg class="ic chev" style="width:13px;height:13px;" viewBox="0 0 24 24"><polyline points="6 9 12 15 18 9"/></svg>
          </summary>
          ${w ? `
            <div class="tech-summary mono">
              <span>${esc(t("metricNcc"))}: ${Number(w.best_ncc) >= 0 ? "+" : ""}${Number(w.best_ncc).toFixed(4)}</span>
              <span>${esc(t("metricRatio"))}: ${w.peak_to_p99_ratio}×</span>
              <span>${fmtTime(w.best_start_seconds)} – ${fmtTime(w.best_end_seconds)}</span>
            </div>` : ""}
          <table class="data-table">
            <thead><tr><th>${esc(t("colTrack"))}</th><th>${esc(t("colNcc"))}</th><th>${esc(t("colRatio"))}</th><th>${esc(t("colAlign"))}</th><th>${esc(t("colVerdict"))}</th></tr></thead>
            <tbody>${verifications.map((v) => `
              <tr>
                <td>${esc(v.candidate_title)}</td>
                <td class="mono">${Number(v.best_ncc).toFixed(4)}</td>
                <td class="mono">${v.peak_to_p99_ratio}×</td>
                <td class="mono">${fmtTime(v.best_start_seconds)}–${fmtTime(v.best_end_seconds)}</td>
                <td><span class="verdict-pill ${badgeClass(v.verdict)}">${esc(verdictLabel(v.verdict))}</span></td>
              </tr>`).join("")}</tbody>
          </table>
        </details>
      `;
    }

    if (clues.length) {
      html += `
        <details class="iceberg-drawer">
          <summary>
            <span>${esc(t("drawerClues"))} (${clues.length})</span>
            <svg class="ic chev" style="width:13px;height:13px;" viewBox="0 0 24 24"><polyline points="6 9 12 15 18 9"/></svg>
          </summary>
          <table class="data-table">
            <thead><tr><th>${esc(t("colSource"))}</th><th>${esc(t("colEpisode"))}</th><th>${esc(t("colText"))}</th></tr></thead>
            <tbody>${clues.slice(0, 6).map((c) => `
              <tr>
                <td class="mono">${esc(c.source)}</td>
                <td style="max-width:160px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(c.episode || "—")}</td>
                <td>${esc(c.text)}</td>
              </tr>`).join("")}</tbody>
          </table>
        </details>
      `;
    }

    if (logs.length) {
      html += `
        <details class="iceberg-drawer">
          <summary>
            <span>${esc(t("drawerLogs"))} (${logs.length})</span>
            <svg class="ic chev" style="width:13px;height:13px;" viewBox="0 0 24 24"><polyline points="6 9 12 15 18 9"/></svg>
          </summary>
          <div class="log-feed mono">${logs.map((l) => `<div class="log-line">▸ ${esc(l.message)}</div>`).join("")}</div>
        </details>
      `;
    }

    box.innerHTML = html;

    const artEl = $("resultArtBtn");
    if (artEl) {
      renderArtInto(artEl, deriveArtworkUrl(w && w.candidate_url), true);
      artEl.addEventListener("click", () => prepareDockForJob(job, true, 0, hasTrack ? "track" : "clip"));
    }
    const playTrackBtn = $("cardPlayTrackBtn");
    if (playTrackBtn) {
      playTrackBtn.addEventListener("click", () => prepareDockForJob(job, true, 0, "track"));
    }
    const playMatchBtn = $("cardPlayMatchBtn");
    if (playMatchBtn) {
      playMatchBtn.addEventListener("click", () => prepareDockForJob(job, true, Number(w.best_start_seconds || 0), "track"));
    }
    const playClipBtn = $("cardPlayClipBtn");
    if (playClipBtn) {
      playClipBtn.addEventListener("click", () => prepareDockForJob(job, true, 0, "clip"));
    }
  }

  // --- Boot Sequence ---
  async function boot() {
    const qs = new URLSearchParams(window.location.search);
    const qTab = qs.get("tab");
    if (qTab && ["upload", "system", "mic"].includes(qTab)) setInputSource(qTab);
    const qViz = qs.get("viz");
    if (qViz && ["waveform", "spectrogram"].includes(qViz)) setVizMode(qViz, false);
    else setVizMode(activeVizMode, false);
    let initialLang = qs.get("lang") || localStorage.getItem("resona_lang");
    let initialTheme = qs.get("theme") || localStorage.getItem("resona_theme");

    try {
      const cfgRes = await apiFetch("/api/v1/config");
      const sc = cfgRes.config || {};
      settingsState.allowLocalPaths = cfgRes.allow_local_paths !== false;
      if (cfgRes.local_library) settingsState.localLibrary = cfgRes.local_library;
      if (sc.acrcloud) settingsState.acrcloud = sc.acrcloud;
      if (!initialLang && sc.lang && sc.lang !== "auto") initialLang = sc.lang;
      if (!initialTheme && sc.theme && sc.theme !== "auto") initialTheme = sc.theme;
    } catch (_) {}

    if (!initialTheme) {
      initialTheme = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    }
    applyTheme(initialTheme, false);
    applyI18n(initialLang || "auto", false);
    updateDockUI();

    const qJob = qs.get("job");
    if (qJob) openJob(qJob);
    if (qs.get("settings") === "1") openSettingsModal();
  }

  boot();
})();
