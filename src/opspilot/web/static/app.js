(function () {
  "use strict";

  var LIVE_EVENTS = [
    "alert.created",
    "incident.updated",
    "approval.created",
    "approval.updated",
    "execution.updated",
  ];
  var POLL_INTERVAL_MS = 10000;
  var MAX_SSE_ERRORS = 3;

  var sse = {
    lastEventId: "",
    failures: 0,
    source: null,
    mode: "connecting",
    pollTimer: null,
    retryTimer: null,
    retryDelay: 0,
  };
  var regionTimers = new WeakMap();

  function newIdempotencyKey() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return "k-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2);
  }

  function toast(message, kind) {
    var region = document.getElementById("toast-region");
    if (!region) return;
    var item = document.createElement("div");
    item.className = "toast toast-" + (kind || "info");
    var text = document.createElement("span");
    text.className = "toast-text";
    text.textContent = String(message);
    var close = document.createElement("button");
    close.type = "button";
    close.className = "toast-close";
    close.setAttribute("aria-label", "关闭通知");
    close.textContent = "×";
    var remove = function () {
      if (!item.isConnected) return;
      item.classList.add("leaving");
      window.setTimeout(function () {
        item.remove();
      }, 180);
    };
    close.addEventListener("click", remove);
    item.appendChild(text);
    item.appendChild(close);
    region.appendChild(item);
    window.setTimeout(remove, 8000);
  }

  function confirmDialog(options) {
    return new Promise(function (resolve) {
      var dialog = document.getElementById("confirm-dialog");
      if (!dialog || typeof dialog.showModal !== "function") {
        resolve(window.confirm(options.body || options.title || "确认操作？"));
        return;
      }
      var title = document.getElementById("confirm-title");
      var body = document.getElementById("confirm-body");
      var ok = document.getElementById("confirm-ok");
      var cancel = document.getElementById("confirm-cancel");
      title.textContent = options.title || "确认操作";
      body.textContent = options.body || "";
      ok.textContent = options.confirmLabel || "确认";
      ok.className = "btn " + (options.danger === false ? "primary" : "danger");
      cancel.textContent = options.cancelLabel || "取消";
      var settled = false;
      function finish(value) {
        if (settled) return;
        settled = true;
        ok.removeEventListener("click", onOk);
        cancel.removeEventListener("click", onCancel);
        dialog.removeEventListener("close", onClose);
        if (dialog.open) dialog.close();
        resolve(value);
      }
      function onOk() {
        finish(true);
      }
      function onCancel() {
        finish(false);
      }
      function onClose() {
        finish(false);
      }
      ok.addEventListener("click", onOk);
      cancel.addEventListener("click", onCancel);
      dialog.addEventListener("close", onClose);
      dialog.showModal();
      cancel.focus();
    });
  }

  async function api(path, options) {
    options = options || {};
    var headers = Object.assign({ Accept: "application/json" }, options.headers || {});
    var body = options.body;
    if (body !== undefined && !(body instanceof FormData)) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(body);
    }
    if (options.idempotencyKey) {
      headers["Idempotency-Key"] = options.idempotencyKey;
    }
    var res;
    try {
      res = await fetch(path, {
        method: options.method || "GET",
        headers: headers,
        body: body,
        credentials: "same-origin",
      });
    } catch (err) {
      var offline = new Error("网络连接失败，请稍后重试");
      offline.code = "ERR_NETWORK";
      offline.status = 0;
      throw offline;
    }
    var text = await res.text();
    var payload = null;
    if (text) {
      try {
        payload = JSON.parse(text);
      } catch (err) {
        payload = text;
      }
    }
    if (res.status === 401) {
      if (options.redirectOn401 !== false && window.location.pathname !== "/login") {
        window.location.href =
          "/login?next=" + encodeURIComponent(window.location.pathname + window.location.search);
      }
      var authError = new Error("登录已过期，请重新登录");
      authError.code = "ERR_AUTH";
      authError.status = 401;
      throw authError;
    }
    if (!res.ok) {
      var detail = payload && payload.error ? payload.error : {};
      var failure = new Error(detail.message || "请求失败（HTTP " + res.status + "）");
      failure.code = detail.code || "ERR_UNKNOWN";
      failure.status = res.status;
      failure.details = detail.details || null;
      throw failure;
    }
    return { status: res.status, data: payload };
  }

  async function refreshBadge() {
    try {
      var result = await api("/api/v1/approvals?status=pending&limit=100");
      var data = result.data || {};
      var total =
        typeof data.total === "number" ? data.total : (data.items || []).length;
      var badge = document.getElementById("approvals-badge");
      if (badge) {
        badge.textContent = String(total);
        badge.hidden = total === 0;
      }
    } catch (err) {
      /* badge is best-effort */
    }
  }

  function refreshRegion(region, triggerEvent) {
    var url = region.dataset.liveSrc;
    if (!url) return;
    if (region.dataset.refreshing === "1") {
      region.dataset.refreshQueued = "1";
      return;
    }
    region.dataset.refreshing = "1";
    region.setAttribute("aria-busy", "true");
    fetch(url, { headers: { Accept: "text/html" }, credentials: "same-origin" })
      .then(function (res) {
        if (res.status === 401) {
          window.location.href =
            "/login?next=" + encodeURIComponent(window.location.pathname + window.location.search);
          return null;
        }
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.text();
      })
      .then(function (html) {
        if (html === null) return;
        region.innerHTML = html;
        region.removeAttribute("aria-busy");
        region.dataset.refreshing = "0";
        window.dispatchEvent(
          new CustomEvent("opspilot:region-refreshed", {
            detail: { region: region, event: triggerEvent },
          })
        );
        if (region.dataset.refreshQueued === "1") {
          delete region.dataset.refreshQueued;
          refreshRegion(region, triggerEvent);
        }
      })
      .catch(function () {
        region.dataset.refreshing = "0";
        region.removeAttribute("aria-busy");
        region.dataset.refreshQueued = "";
        if (window.OpsPilot && window.OpsPilot._lastRefreshErrorAt !== Date.now()) {
          window.OpsPilot._lastRefreshErrorAt = Date.now();
          toast("页面数据刷新失败，将自动重试", "error");
        }
      });
  }

  function scheduleRegionRefresh(region, triggerEvent, delay) {
    var key = region;
    var existing = regionTimers.get(key);
    if (existing) window.clearTimeout(existing);
    var timer = window.setTimeout(function () {
      regionTimers.delete(key);
      refreshRegion(region, triggerEvent);
    }, delay || 250);
    regionTimers.set(key, timer);
  }

  function refreshRegionsForEvent(name) {
    document.querySelectorAll("[data-live-region]").forEach(function (region) {
      var events = (region.dataset.liveEvents || "").split(/\s+/);
      if (events.indexOf(name) === -1) return;
      scheduleRegionRefresh(region, name);
    });
  }

  function refreshRegionsForPoll() {
    document.querySelectorAll("[data-live-region]").forEach(function (region) {
      if (region.dataset.livePoll === "0") return;
      scheduleRegionRefresh(region, "poll", 0);
    });
  }

  function setIndicator(mode) {
    sse.mode = mode;
    var indicator = document.getElementById("live-indicator");
    if (!indicator) return;
    var labels = {
      connecting: "连接中",
      live: "实时",
      reconnecting: "重连中",
      polling: "已断开 · 轮询",
    };
    indicator.dataset.state = mode;
    var text = indicator.querySelector(".live-text");
    if (text) text.textContent = labels[mode] || mode;
  }

  function stopPolling() {
    if (sse.pollTimer) {
      window.clearInterval(sse.pollTimer);
      sse.pollTimer = null;
    }
  }

  function startPolling() {
    if (sse.pollTimer) return;
    sse.pollTimer = window.setInterval(function () {
      window.dispatchEvent(new CustomEvent("opspilot:poll"));
      refreshRegionsForPoll();
      refreshBadge();
    }, POLL_INTERVAL_MS);
  }

  function clearRetry() {
    if (sse.retryTimer) {
      window.clearTimeout(sse.retryTimer);
      sse.retryTimer = null;
    }
  }

  function scheduleRetry() {
    clearRetry();
    var delay = sse.retryDelay > 0 ? sse.retryDelay : 15000;
    sse.retryDelay = Math.min(delay * 2, 120000);
    sse.retryTimer = window.setTimeout(function () {
      sse.retryTimer = null;
      if (sse.mode !== "polling") return;
      sse.failures = 0;
      connectSSE();
    }, delay);
  }

  function handleServerEvent(name, rawEvent) {
    if (rawEvent.lastEventId) sse.lastEventId = rawEvent.lastEventId;
    var data = null;
    try {
      data = JSON.parse(rawEvent.data);
    } catch (err) {
      return;
    }
    if (name === "heartbeat") return;
    if (name === "alert.created") {
      var severity = data && data.severity ? data.severity : "";
      var service = data && data.service ? data.service : "";
      toast("新告警：" + service + " · " + severity, "warn");
    } else if (name === "approval.created") {
      var title = data && (data.incident_title || data.incident_id) ? data.incident_title || data.incident_id : "";
      var risk = data && data.risk_level ? data.risk_level : "";
      toast("新审批：" + title + " · " + risk, "warn");
    }
    if (name === "approval.created" || name === "approval.updated") {
      refreshBadge();
    }
    window.dispatchEvent(new CustomEvent("opspilot:sse", { detail: { name: name, data: data } }));
    refreshRegionsForEvent(name);
  }

  function connectSSE() {
    if (!("EventSource" in window)) {
      setIndicator("polling");
      startPolling();
      return;
    }
    if (sse.source) {
      sse.source.close();
      sse.source = null;
    }
    var params = new URLSearchParams({
      scope: "alerts,incidents,approvals,executions",
    });
    if (sse.lastEventId) params.set("since", sse.lastEventId);
    setIndicator(sse.mode === "connecting" ? "connecting" : "reconnecting");
    var source = new EventSource("/api/v1/events?" + params.toString());
    sse.source = source;
    source.onopen = function () {
      if (sse.source !== source) return;
      sse.failures = 0;
      sse.retryDelay = 0;
      clearRetry();
      stopPolling();
      setIndicator("live");
    };
    source.onerror = function () {
      if (sse.source !== source) return;
      sse.failures += 1;
      if (sse.failures >= MAX_SSE_ERRORS) {
        source.close();
        sse.source = null;
        setIndicator("polling");
        startPolling();
        scheduleRetry();
      } else {
        setIndicator("reconnecting");
      }
    };
    LIVE_EVENTS.forEach(function (name) {
      source.addEventListener(name, function (event) {
        if (sse.source !== source) return;
        handleServerEvent(name, event);
      });
    });
    source.addEventListener("heartbeat", function () {
      /* keep-alive: nothing to update */
    });
  }

  function formatCountdown(total) {
    var value = Math.max(0, Math.floor(total));
    var hours = Math.floor(value / 3600);
    var minutes = Math.floor((value % 3600) / 60);
    var seconds = value % 60;
    function pad(number) {
      return number < 10 ? "0" + number : String(number);
    }
    if (hours > 0) return pad(hours) + ":" + pad(minutes) + ":" + pad(seconds);
    return pad(minutes) + ":" + pad(seconds);
  }

  function tickCountdowns() {
    document.querySelectorAll("[data-countdown]").forEach(function (el) {
      var remaining = parseInt(el.dataset.remaining || "0", 10);
      var deadline = el.dataset.deadline || "";
      var parsed = deadline ? Date.parse(deadline) : NaN;
      if (!Number.isNaN(parsed)) {
        remaining = Math.max(0, Math.floor((parsed - Date.now()) / 1000));
      }
      if (remaining <= 0) {
        el.textContent = "已超时";
      } else {
        el.textContent = formatCountdown(remaining);
      }
      el.classList.toggle("sla-low", remaining > 0 && remaining <= 300);
      el.classList.toggle("sla-over", remaining <= 0);
    });
  }

  function initThemeToggle() {
    var button = document.getElementById("theme-toggle");
    if (!button) return;
    button.addEventListener("click", function () {
      var root = document.documentElement;
      var current =
        root.dataset.theme ||
        (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
          ? "dark"
          : "light");
      var next = current === "dark" ? "light" : "dark";
      root.dataset.theme = next;
      try {
        window.localStorage.setItem("opspilot-theme", next);
      } catch (err) {
        /* ignore storage errors */
      }
    });
  }

  function ready(callback) {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", callback);
    } else {
      callback();
    }
  }

  window.OpsPilot = {
    api: api,
    toast: toast,
    confirm: confirmDialog,
    newIdempotencyKey: newIdempotencyKey,
    refreshRegion: refreshRegion,
    refreshBadge: refreshBadge,
    formatCountdown: formatCountdown,
    get sseMode() {
      return sse.mode;
    },
    get lastEventId() {
      return sse.lastEventId;
    },
  };

  ready(function () {
    initThemeToggle();
    tickCountdowns();
    window.setInterval(tickCountdowns, 1000);
    if (document.getElementById("live-indicator")) {
      connectSSE();
    }
  });
})();
