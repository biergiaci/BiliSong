#!/usr/bin/env node
/*
 * Offline regression checks for async UI races in static/app.js.
 *
 * The real functions are extracted from static/app.js and executed inside a
 * Node vm context with a tiny fake DOM, fake timers and a controllable `api`.
 * No browser, server or network access is needed.
 *
 * Usage:
 *   node tests/frontend_races.cjs [test-name-substring]
 */
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");

const ROOT = path.resolve(__dirname, "..");
const source = fs.readFileSync(path.join(ROOT, "static", "app.js"), "utf8");

function extractFunction(name) {
  const asyncNeedle = `  async function ${name}(`;
  const plainNeedle = `  function ${name}(`;
  let start = source.indexOf(asyncNeedle);
  if (start < 0) start = source.indexOf(plainNeedle);
  if (start < 0) throw new Error(`missing function in static/app.js: ${name}`);
  const end = source.indexOf("\n  }\n", start);
  if (end < 0) throw new Error(`unterminated function in static/app.js: ${name}`);
  return source.slice(start, end + "\n  }".length).replace(/^  /gm, "");
}

const functions = [
  "openModal",
  "closeModal",
  "updateSearchPlatformsHint",
  "openSearchModal",
  "doSearch",
  "pickSearchResult",
  "openTextModal",
  "parseManualText",
  "openHistory",
  "startAnalyze",
  "pollJob",
  "cancelAnalyzeJob",
  "stopQr",
  "startQrLogin",
  "pollQr",
  "completeLogin",
  "openLoginModal",
  "switchLoginPlatform",
  "switchLoginTab",
  "loadHistory",
].map(extractFunction);

const program = `
(() => {
  "use strict";

  const PLATFORMS = {
    netease: { name: "netease", short: "netease", qrHint: "qr", cookie: true, coverNote: "" },
    qq: { name: "qq", short: "qq", qrHint: "qr", cookie: false, coverNote: "" },
    kugou: { name: "kugou", short: "kugou", qrHint: "qr", cookie: false, coverNote: "" },
  };

  const timers = new Map();
  let timerSeq = 0;
  function setTimeout(fn, ms) {
    const id = ++timerSeq;
    timers.set(id, { fn, ms });
    return id;
  }
  function clearTimeout(id) {
    timers.delete(id);
  }

  const byId = new Map();
  let document;
  function makeElement(id) {
    const classes = new Set();
    const el = {
      id,
      value: "",
      textContent: "",
      innerHTML: "",
      disabled: false,
      hidden: false,
      style: {},
      dataset: {},
      _attrs: {},
      isConnected: true,
      classList: {
        add(...names) { names.forEach((name) => classes.add(name)); },
        remove(...names) { names.forEach((name) => classes.delete(name)); },
        toggle(name, force) {
          if (force === undefined) {
            if (classes.has(name)) classes.delete(name);
            else classes.add(name);
          } else if (force) {
            classes.add(name);
          } else {
            classes.delete(name);
          }
        },
        contains(name) { return classes.has(name); },
      },
      setAttribute(name, value) { el._attrs[name] = String(value); },
      getAttribute(name) {
        return Object.prototype.hasOwnProperty.call(el._attrs, name) ? el._attrs[name] : null;
      },
      hasAttribute(name) { return Object.prototype.hasOwnProperty.call(el._attrs, name); },
      removeAttribute(name) { delete el._attrs[name]; },
      focus() { document.activeElement = el; },
      remove() { el.isConnected = false; },
      scrollIntoView() {},
      closest() { return null; },
      getClientRects() { return []; },
      querySelectorAll() { return []; },
      querySelector() { return null; },
      contains() { return false; },
    };
    return el;
  }

  const body = makeElement("body");
  document = {
    activeElement: body,
    body,
    getElementById(id) {
      if (!byId.has(id)) byId.set(id, makeElement(id));
      return byId.get(id);
    },
    querySelectorAll(selector) {
      if (selector === ".modal-backdrop.open") {
        return Array.from(byId.values()).filter(
          (el) => el.classList.contains("modal-backdrop") && el.classList.contains("open")
        );
      }
      return [];
    },
    querySelector(selector) {
      return this.querySelectorAll(selector)[0] || null;
    },
  };
  const $ = (id) => document.getElementById(id);

  const state = {};
  const apiCalls = [];
  const toasts = [];
  const renders = [];
  const tabs = [];
  const jobErrors = [];
  const renderHistoryCalls = [];
  let startBtnUpdates = 0;
  let refreshAllCalls = 0;
  let refreshAccountCalls = 0;
  let apiImpl = () => { throw new Error("unexpected api call"); };
  let refreshAllImpl = async () => {};
  let refreshAccountImpl = async () => state.account;

  function reset() {
    byId.clear();
    document.activeElement = body;
    body.classList.remove("modal-open");
    timers.clear();
    timerSeq = 0;
    apiCalls.length = 0;
    toasts.length = 0;
    renders.length = 0;
    tabs.length = 0;
    jobErrors.length = 0;
    renderHistoryCalls.length = 0;
    startBtnUpdates = 0;
    refreshAllCalls = 0;
    refreshAccountCalls = 0;
    apiImpl = () => { throw new Error("unexpected api call"); };
    refreshAllImpl = async () => {};
    refreshAccountImpl = async () => state.account;
    Object.assign(state, {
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
      ready: true,
      _selectedPlatforms: ["netease"],
    });
    for (const id of ["searchModal", "textModal", "loginModal", "saveModal", "mobileModal"]) {
      $(id).classList.add("modal-backdrop");
    }
  }

  function deferred() {
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
    return { promise, resolve, reject };
  }
  async function flush() {
    await yieldToHost();
    await yieldToHost();
  }

  function api(url, options) {
    apiCalls.push({ url, options });
    return apiImpl(url, options);
  }
  function refreshAllAccounts(silent) {
    refreshAllCalls += 1;
    return refreshAllImpl(silent);
  }
  function refreshAccount(silent, platform) {
    refreshAccountCalls += 1;
    return refreshAccountImpl(silent, platform);
  }
  function platformInfo(name = state.platform) {
    return PLATFORMS[name] || PLATFORMS.netease;
  }
  function selectedPlatforms() {
    return Array.isArray(state._selectedPlatforms) ? state._selectedPlatforms.slice() : [];
  }
  function esc(value) { return String(value == null ? "" : value); }
  function normalizeDiagnosticText(value) { return String(value == null ? "" : value).trim(); }
  function trimText(value, limit) { return String(value == null ? "" : value).slice(0, limit || 100000); }
  function initSongs(songs) { return Array.isArray(songs) ? songs.map((song) => ({ ...song })) : []; }
  function getChosenCandidate() { return null; }
  function autoAudioFallbackNote() { return ""; }
  function extractJobError(source) { return { reason: (source && (source.error || source.message)) || "error", stage: "" }; }
  function updatePlatformChrome() {}
  function updateAccountUI() {}
  function updatePlatformFilters() {}
  function renderResult() { renders.push(state.result); }
  function switchTab(name) { state.activeTab = name; tabs.push(name); }
  function showToast(message, isError) { toasts.push({ message, isError: !!isError }); }
  function updateStartBtn() { startBtnUpdates += 1; }
  function clearJobWatchdog() {}
  function armJobWatchdog() {}
  function renderJob() {}
  function renderJobError(source, options) { jobErrors.push({ source, options: options || {} }); }
  function renderHistory(items) { renderHistoryCalls.push(items); }
  async function openSaveModal() {}

  ${functions.join("\n\n")}

  const tests = [];
  function test(name, fn) { tests.push({ name, fn }); }

  test("search: stale response from previous song is ignored", async () => {
    reset();
    const queue = [];
    apiImpl = () => {
      const pending = deferred();
      queue.push(pending);
      return pending.promise;
    };
    state.songs = [
      { query_title: "song-A", query_artist: "singer-A", candidates: [] },
      { query_title: "song-B", query_artist: "singer-B", candidates: [] },
    ];
    openSearchModal(0);
    openSearchModal(1);
    assert.equal(queue.length, 2, "two search requests should be in flight");
    assert.equal($("searchGoBtn").disabled, true);
    queue[1].resolve({ results: [{ name: "RESULT_B", artists: "B", platform: "netease" }] });
    await flush();
    assert.equal(state.searchIndex, 1);
    assert.equal(state.searchResults[0].name, "RESULT_B");
    assert.ok($("searchResults").innerHTML.includes("RESULT_B"));
    queue[0].resolve({ results: [{ name: "RESULT_A", artists: "A", platform: "netease" }] });
    await flush();
    assert.equal(state.searchResults[0].name, "RESULT_B", "old response must not replace current results");
    assert.ok(!$("searchResults").innerHTML.includes("RESULT_A"));
    assert.equal($("searchGoBtn").disabled, false);
  });

  test("search: close and reopen keeps latest request and button state", async () => {
    reset();
    const queue = [];
    apiImpl = () => {
      const pending = deferred();
      queue.push(pending);
      return pending.promise;
    };
    state.songs = [{ query_title: "Q1", query_artist: "", candidates: [] }];
    openSearchModal(0);
    closeModal("searchModal");
    openSearchModal(0);
    assert.equal(queue.length, 2);
    assert.equal($("searchGoBtn").disabled, true);
    queue[0].resolve({ results: [{ name: "OLD", platform: "netease" }] });
    await flush();
    assert.ok(!$("searchResults").innerHTML.includes("OLD"));
    assert.equal($("searchGoBtn").disabled, true, "stale response must not enable the new search button early");
    queue[1].resolve({ results: [{ name: "NEW", platform: "netease" }] });
    await flush();
    assert.ok($("searchResults").innerHTML.includes("NEW"));
    assert.equal($("searchGoBtn").disabled, false);
  });

  test("search: normal empty/error states re-enable the button", async () => {
    reset();
    apiImpl = async () => { throw new Error("search boom"); };
    state.songs = [{ query_title: "Q1", query_artist: "", candidates: [] }];
    openSearchModal(0);
    await flush();
    assert.ok($("searchResults").innerHTML.includes("search boom"));
    assert.equal($("searchGoBtn").disabled, false);
  });

  test("parse: success closes modal, renders result and re-enables button", async () => {
    reset();
    const pending = deferred();
    apiImpl = () => pending.promise;
    openTextModal();
    $("manualText").value = "0:01 Song A";
    const promise = parseManualText();
    assert.equal($("parseTextBtn").disabled, true);
    assert.equal($("parseTextBtn").textContent, "解析中…");
    pending.resolve({ songs: [{ name: "Song A", candidates: [] }], warnings: [], platforms: ["netease"] });
    await promise;
    await flush();
    assert.equal($("textModal").classList.contains("open"), false);
    assert.equal($("parseTextBtn").disabled, false);
    assert.equal($("parseTextBtn").textContent, "解析并匹配");
    assert.equal(state.result && state.result.manual, true);
    assert.equal(state.songs.length, 1);
    assert.equal(renders.length, 1);
    assert.deepEqual(tabs, ["recognize"]);
  });

  test("parse: error keeps modal open and re-enables button", async () => {
    reset();
    const pending = deferred();
    apiImpl = () => pending.promise;
    openTextModal();
    $("manualText").value = "Song A";
    const promise = parseManualText();
    pending.reject(new Error("parse boom"));
    await promise;
    await flush();
    assert.equal($("textModal").classList.contains("open"), true);
    assert.equal($("textError").textContent, "parse boom");
    assert.equal($("parseTextBtn").disabled, false);
    assert.equal($("parseTextBtn").textContent, "解析并匹配");
    assert.equal(renders.length, 0);
  });

  test("parse: stale response cannot replace a running analysis", async () => {
    reset();
    const pending = deferred();
    apiImpl = () => pending.promise;
    openTextModal();
    $("manualText").value = "Song A";
    const promise = parseManualText();
    state.busy = true;
    state.jobToken += 1;
    pending.resolve({ songs: [{ name: "Stale Song", candidates: [] }], warnings: [] });
    await promise;
    await flush();
    assert.equal(state.result, null);
    assert.equal(state.songs.length, 0);
    assert.equal(renders.length, 0);
    assert.equal($("textModal").classList.contains("open"), true);
    assert.equal($("parseTextBtn").disabled, false);
  });

  test("parse: close and reopen while request is pending leaves button usable", async () => {
    reset();
    const pending = deferred();
    apiImpl = () => pending.promise;
    openTextModal();
    $("manualText").value = "Song A";
    const promise = parseManualText();
    closeModal("textModal");
    openTextModal();
    const disabledAfterReopen = $("parseTextBtn").disabled;
    const textAfterReopen = $("parseTextBtn").textContent;
    pending.resolve({ songs: [{ name: "Stale Song", candidates: [] }], warnings: [] });
    await promise;
    await flush();
    assert.equal(disabledAfterReopen, false, "reopened text modal must not show a stuck 解析中… button");
    assert.equal(textAfterReopen, "解析并匹配");
    assert.equal($("parseTextBtn").disabled, false);
    assert.equal(renders.length, 0);
    assert.equal(state.songs.length, 0);
  });

  test("history: old openHistory response cannot replace a new analysis task", async () => {
    reset();
    const historyPending = deferred();
    const analyzePending = deferred();
    apiImpl = (url) => {
      if (url === "/api/jobs/h1") return historyPending.promise;
      if (url === "/api/analyze") return analyzePending.promise;
      if (url === "/api/jobs/j-new") return new Promise(() => {});
      throw new Error("unexpected url " + url);
    };
    state.jobToken = 5;
    const historyPromise = openHistory("h1");
    $("bvInput").value = "BV1test";
    state._selectedPlatforms = ["netease"];
    const analyzePromise = startAnalyze();
    assert.equal(state.busy, true);
    assert.equal(state.jobToken, 6, "startAnalyze must invalidate in-flight history before awaiting API");
    historyPending.resolve({ status: "done", songs: [{ name: "historySong", candidates: [] }], video: { title: "old" } });
    await historyPromise;
    await flush();
    assert.equal(state.result, null);
    assert.equal(state.songs.length, 0);
    assert.equal(renders.length, 0);
    assert.equal(tabs.length, 0);
    analyzePending.resolve({ job_id: "j-new" });
    await analyzePromise;
    await flush();
    assert.equal(state.jobId, "j-new");
    assert.equal(state.busy, true);
  });

  test("history: normal done response loads result and renders once", async () => {
    reset();
    const pending = deferred();
    apiImpl = (url) => {
      if (url === "/api/jobs/h2") return pending.promise;
      throw new Error("unexpected url " + url);
    };
    state.jobToken = 3;
    const promise = openHistory("h2");
    pending.resolve({ status: "done", songs: [{ name: "H2", candidates: [] }], video: { title: "v2" } });
    await promise;
    await flush();
    assert.equal(state.result.video.title, "v2");
    assert.equal(state.songs.length, 1);
    assert.equal(state.jobToken, 4);
    assert.equal(renders.length, 1);
    assert.deepEqual(tabs, ["recognize"]);
    assert.ok(toasts.some((toast) => toast.message.startsWith("已载入历史记录")));
  });

  test("history: second click wins and stale first response is ignored", async () => {
    reset();
    const queue = [];
    apiImpl = () => {
      const pending = deferred();
      queue.push(pending);
      return pending.promise;
    };
    const first = openHistory("h1");
    const second = openHistory("h2");
    queue[1].resolve({ status: "done", songs: [{ name: "H2", candidates: [] }], video: { title: "v2" } });
    await second;
    await flush();
    queue[0].resolve({ status: "done", songs: [{ name: "H1", candidates: [] }], video: { title: "v1" } });
    await first;
    await flush();
    assert.equal(state.result.video.title, "v2");
    assert.equal(state.songs[0].name, "H2");
    assert.equal(renders.length, 1);
  });

  test("cancel: server done response is rendered through pollJob, not as cancelled", async () => {
    reset();
    const doneJob = { status: "done", job_id: "j1", songs: [{ name: "DoneSong", candidates: [] }], video: { title: "done" } };
    apiImpl = (url) => {
      if (url.endsWith("/cancel")) return Promise.resolve({ status: "done", job_id: "j1" });
      if (url === "/api/jobs/j1") return Promise.resolve(doneJob);
      throw new Error("unexpected url " + url);
    };
    state.busy = true;
    state.jobId = "j1";
    state.jobToken = 7;
    state.jobTimer = setTimeout(() => {}, 9000);
    await cancelAnalyzeJob();
    await flush();
    assert.equal(state.busy, false);
    assert.equal(state.jobId, null);
    assert.equal(state.result && state.result.video.title, "done");
    assert.equal(state.songs[0].name, "DoneSong");
    assert.equal(renders.length, 1);
    assert.equal(jobErrors.length, 0, "done job must not show the cancelled card");
    assert.ok(!toasts.some((toast) => toast.message === "已取消识别任务"));
  });

  test("cancel: done response invalidates an already in-flight poll", async () => {
    reset();
    const pollQueue = [];
    const cancelPending = deferred();
    const doneJob = { status: "done", job_id: "j1", songs: [{ name: "DoneSong", candidates: [] }], video: { title: "done" } };
    apiImpl = (url) => {
      if (url === "/api/jobs/j1/cancel") return cancelPending.promise;
      if (url === "/api/jobs/j1") {
        const pending = deferred();
        pollQueue.push(pending);
        return pending.promise;
      }
      throw new Error("unexpected url " + url);
    };
    state.busy = true;
    state.jobId = "j1";
    state.jobToken = 7;
    const oldPoll = pollJob("j1", 7, 0);
    const cancelPromise = cancelAnalyzeJob();
    assert.equal(pollQueue.length, 1);
    cancelPending.resolve({ status: "done", job_id: "j1" });
    await cancelPromise;
    await flush();
    assert.equal(pollQueue.length, 2, "cancel done path should start a fresh poll");
    pollQueue[1].resolve(doneJob);
    await flush();
    assert.equal(renders.length, 1);
    pollQueue[0].resolve(doneJob);
    await oldPoll;
    await flush();
    assert.equal(renders.length, 1, "the pre-cancel poll must not render the done result a second time");
    assert.equal(toasts.filter((toast) => toast.message.startsWith("识别完成")).length, 1);
  });

  test("cancel: server cancelled response clears busy and renders cancelled state once", async () => {
    reset();
    apiImpl = (url) => {
      if (url.endsWith("/cancel")) return Promise.resolve({ status: "cancelled" });
      throw new Error("unexpected url " + url);
    };
    state.busy = true;
    state.jobId = "j2";
    state.jobToken = 9;
    state.jobTimer = setTimeout(() => {}, 9000);
    await cancelAnalyzeJob();
    await flush();
    assert.equal(state.busy, false);
    assert.equal(state.jobId, null);
    assert.equal(state.jobToken, 10);
    assert.equal(state.jobTimer, null);
    assert.equal(jobErrors.length, 1);
    assert.equal(jobErrors[0].options.title, "任务已取消");
    assert.equal(jobErrors[0].options.tone, "cancelled");
    assert.equal(jobErrors[0].options.canSwitch, false);
    assert.ok(toasts.some((toast) => toast.message === "已取消识别任务"));
  });

  test("cancel: stale cancel response after token change is ignored", async () => {
    reset();
    const pending = deferred();
    apiImpl = () => pending.promise;
    state.busy = true;
    state.jobId = "j3";
    state.jobToken = 11;
    const promise = cancelAnalyzeJob();
    state.jobToken = 12;
    pending.resolve({ status: "cancelled" });
    await promise;
    await flush();
    assert.equal(state.busy, true);
    assert.equal(jobErrors.length, 0);
  });

  test("pollJob: normal done path finalizes once", async () => {
    reset();
    apiImpl = async () => ({ status: "done", job_id: "j5", songs: [{ name: "S5", candidates: [] }], video: { title: "v5" } });
    state.busy = true;
    state.jobId = "j5";
    state.jobToken = 15;
    state.jobTimer = setTimeout(() => {}, 9000);
    await pollJob("j5", 15);
    await flush();
    assert.equal(state.busy, false);
    assert.equal(state.jobId, null);
    assert.equal(state.jobTimer, null);
    assert.equal(state.result.status, "done");
    assert.equal(state.songs[0].name, "S5");
    assert.equal(renders.length, 1);
    assert.equal(jobErrors.length, 0);
  });

  test("pollJob: normal cancelled path finalizes and re-enables start", async () => {
    reset();
    apiImpl = async () => ({ status: "cancelled", job_id: "j6" });
    state.busy = true;
    state.jobId = "j6";
    state.jobToken = 16;
    const before = startBtnUpdates;
    await pollJob("j6", 16);
    await flush();
    assert.equal(state.busy, false);
    assert.equal(state.jobId, null);
    assert.ok(startBtnUpdates > before);
    assert.equal(jobErrors.length, 1);
    assert.equal(jobErrors[0].options.title, "任务已取消");
    assert.ok(toasts.some((toast) => toast.message === "任务已取消"));
  });

  test("login: closing during refresh never requests QR or creates a timer", async () => {
    reset();
    const refreshPending = deferred();
    refreshAllImpl = () => refreshPending.promise;
    apiImpl = async (url) => {
      if (url === "/api/netease/qr") return { qr_base64: "data:image/png;base64,AA", unikey: "k1" };
      throw new Error("unexpected url " + url);
    };
    state.afterLogin = "save";
    state.pendingSaveMode = "selection";
    const promise = openLoginModal("netease");
    assert.equal($("loginModal").classList.contains("open"), true);
    closeModal("loginModal");
    assert.equal($("loginModal").classList.contains("open"), false);
    assert.equal(state.afterLogin, null);
    assert.equal(state.pendingSaveMode, null);
    refreshPending.resolve();
    await promise;
    await flush();
    assert.equal(apiCalls.filter((call) => call.url.includes("/qr")).length, 0);
    assert.equal(timers.size, 0);
    assert.equal(state.qr.timer, null);
    assert.equal($("loginModal").classList.contains("open"), false);
  });

  test("login: normal QR starts timer and close clears it", async () => {
    reset();
    const refreshPending = deferred();
    refreshAllImpl = () => refreshPending.promise;
    apiImpl = async (url) => {
      if (url === "/api/netease/qr") return { qr_base64: "data:image/png;base64,AA", unikey: "k2" };
      throw new Error("unexpected url " + url);
    };
    const promise = openLoginModal("netease");
    refreshPending.resolve();
    await promise;
    await flush();
    assert.equal(apiCalls.filter((call) => call.url === "/api/netease/qr").length, 1);
    assert.notEqual(state.qr.timer, null);
    assert.equal(timers.has(state.qr.timer), true);
    assert.equal(state.qr.token, 1);
    closeModal("loginModal");
    assert.equal(state.qr.timer, null);
    assert.equal(timers.size, 0);
    assert.equal(state.qr.token, 2);
  });

  test("login: close while QR request is pending leaves no timer or image", async () => {
    reset();
    const refreshPending = deferred();
    const qrPending = deferred();
    refreshAllImpl = () => refreshPending.promise;
    apiImpl = (url) => {
      if (url === "/api/netease/qr") return qrPending.promise;
      throw new Error("unexpected url " + url);
    };
    const promise = openLoginModal("netease");
    refreshPending.resolve();
    await promise;
    await flush();
    assert.equal(apiCalls.filter((call) => call.url === "/api/netease/qr").length, 1);
    assert.equal(timers.size, 0);
    closeModal("loginModal");
    qrPending.resolve({ qr_base64: "data:image/png;base64,STALE", unikey: "k3" });
    await flush();
    assert.equal(timers.size, 0);
    assert.equal(state.qr.timer, null);
    assert.equal($("qrImg").hasAttribute("src"), false);
  });

  test("history list: stale filter response does not overwrite the new filter", async () => {
    reset();
    const queue = [];
    apiImpl = () => {
      const pending = deferred();
      queue.push(pending);
      return pending.promise;
    };
    state.historyPlatform = "netease";
    const first = loadHistory();
    state.historyPlatform = "qq";
    const second = loadHistory();
    queue[1].resolve({ items: [{ id: "Q" }] });
    await second;
    await flush();
    queue[0].resolve({ items: [{ id: "N" }] });
    await first;
    await flush();
    assert.equal(renderHistoryCalls.length, 1);
    assert.equal(renderHistoryCalls[0][0].id, "Q");
    assert.equal(state.historyLoaded, true);
  });

  return (async () => {
    const filter = typeof ONLY === "string" ? ONLY : "";
    const results = [];
    for (const item of tests) {
      if (filter && !item.name.includes(filter)) continue;
      try {
        await item.fn();
        results.push({ name: item.name, ok: true });
      } catch (error) {
        results.push({ name: item.name, ok: false, error: (error && error.stack) || String(error) });
      }
    }
    return results;
  })();
})()
`;

const sandbox = {
  ONLY: process.argv[2] && !process.argv[2].startsWith("--") ? process.argv[2] : "",
  assert,
  yieldToHost: () => new Promise((resolve) => setImmediate(resolve)),
  console,
};
Promise.resolve(vm.runInNewContext(program, sandbox, { filename: "frontend-races-harness.js" }))
  .then((results) => {
    let failed = 0;
    for (const result of results) {
      if (result.ok) {
        console.log(`PASS ${result.name}`);
      } else {
        failed += 1;
        console.log(`FAIL ${result.name}`);
        console.log(result.error);
      }
    }
    console.log(`\n${results.length - failed}/${results.length} passed`);
    if (!results.length) {
      console.log("No tests matched the filter.");
      process.exitCode = 1;
    } else if (failed) {
      process.exitCode = 1;
    }
  })
  .catch((error) => {
    console.error(error);
    process.exitCode = 1;
  });
