/* App shell: hash routes, the game-data status, Stop, the Records badge and the offline overlay. */
(() => {
  "use strict";
  const { $, api, on, emit, state, screens, armTwoStep, SERVER_NAMES } = Siph;
  const ROUTES = ["black-market", "leather", "records", "settings"];
  const TITLES = { "black-market": "Black Market", leather: "Leather refining", records: "Records", settings: "Settings" };
  const DEFAULT = "black-market";
  const ROUTE_KEY = "siphoned.route";
  const STATUS = {
    loading: "Connecting…",
    receiving: "Live game data",
    idle: "No new game data",
    waiting: "No game data yet",
    offline: "Not running",
  };
  const mounted = new Set();
  let current = null,
    started = false,
    stopped = false,
    appTimer = 0,
    badgeTimer = 0;

  /* ---------- Storage from the old dashboard ---------- */
  function forgetOldKeys() {
    try {
      const fixed = ["siphoned.view", "siphoned.advanced", "siphoned.routeCities", "siphoned.quoteCities", "siphoned.refining.folds"];
      for (const key of fixed) localStorage.removeItem(key);
      for (let i = localStorage.length - 1; i >= 0; i--) {
        const key = localStorage.key(i);
        if (key && (key.startsWith("siphoned.fold.") || key.startsWith("siphoned.blackmarket.searchqueue.v1."))) localStorage.removeItem(key);
      }
    } catch (_) {}
  }

  /* ---------- Routes ---------- */
  function parse(hash) {
    const parts = String(hash || "")
      .replace(/^#\/?/, "")
      .split("/")
      .filter(Boolean);
    return ROUTES.includes(parts[0]) ? { screen: parts[0], sub: parts[1] || null } : null;
  }
  const hashOf = (target) => "#/" + target.screen + (target.sub ? "/" + target.sub : "");
  function route() {
    let target = parse(location.hash);
    if (!target) {
      if (!location.hash || location.hash === "#" || location.hash === "#/") {
        try {
          target = parse(localStorage.getItem(ROUTE_KEY));
        } catch (_) {}
      }
      target ||= { screen: DEFAULT, sub: null };
      history.replaceState(null, "", hashOf(target));
    }
    try {
      localStorage.setItem(ROUTE_KEY, hashOf(target));
    } catch (_) {}
    show(target);
  }
  function show({ screen, sub }) {
    for (const link of document.querySelectorAll("#nav [data-route]")) {
      if (link.dataset.route === screen) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    if (current && current !== screen) screens[current]?.hide?.();
    for (const section of document.querySelectorAll("main > section.screen")) section.hidden = section.dataset.screen !== screen;
    const module = screens[screen];
    if (module && !mounted.has(screen)) {
      mounted.add(screen);
      module.mount($("screen-" + screen));
    }
    current = screen;
    document.title = TITLES[screen] + " · Siphoned";
    module?.show?.(sub);
    emit("route", { screen, sub });
  }

  /* ---------- Game server ---------- */
  on("server", (server) => {
    if (!server || server === state.server) return;
    state.server = server;
    for (const name of mounted) screens[name]?.sync?.(server);
    renderStatus();
  });

  /* ---------- Status and offline ---------- */
  function renderStatus() {
    const button = $("status");
    const app = state.app,
      connection = app?.connection;
    const status = state.offline ? "offline" : app ? connection?.status || "waiting" : "loading";
    button.dataset.status = status;
    $("status-title").textContent = STATUS[status] || STATUS.waiting;
    const parts = [];
    if (!state.offline && connection?.last_capture != null) {
      const now = connection.server_time ?? Date.now() / 1000;
      parts.push("last game data " + Fmt.ago(now - connection.last_capture));
    }
    if (app) parts.push(SERVER_NAMES[state.server] || state.server);
    $("status-sub").textContent = parts.join(" · ");
    $("status-sub").hidden = !parts.length;
  }
  function setOffline(offline, message) {
    if (offline) {
      $("offline-text").textContent =
        message || (stopped ? "Siphoned stopped. Double-click Siphoned.bat to start it again." : "Siphoned is not running. Double-click Siphoned.bat to start it.");
    }
    const changed = state.offline !== offline;
    state.offline = offline;
    $("offline").hidden = !offline;
    $("stop").disabled = offline;
    renderStatus();
    if (changed && !offline) emit("online");
  }
  on("offline", () => setOffline(true));

  async function pollApp() {
    clearTimeout(appTimer);
    try {
      if (document.visibilityState === "visible" || !started) {
        const app = await api("/api/app");
        stopped = false;
        state.app = app;
        setOffline(false);
        emit("server", app.server);
        emit("app", app);
        renderStatus();
        if (!started) {
          started = true;
          route();
          pollBadge();
        }
      }
    } catch (err) {
      if (!err.offline) console.warn(err);
    } finally {
      appTimer = setTimeout(pollApp, 5000);
    }
  }

  /* ---------- Records badge: sale mails waiting to be counted ---------- */
  function setBadge(count) {
    const badge = $("records-badge");
    badge.textContent = Fmt.money(count);
    badge.hidden = !(count > 0);
    badge.title = count > 0 ? Fmt.plural(count, "new sale mail") : "";
  }
  on("pending-mails", setBadge);
  async function pollBadge() {
    clearTimeout(badgeTimer);
    try {
      if (document.visibilityState === "visible" && !state.offline) {
        const trades = await api("/api/trades?limit=1");
        setBadge(trades.stats?.pending_count || 0);
      }
    } catch (err) {
      if (!err.offline) console.warn(err);
    } finally {
      badgeTimer = setTimeout(pollBadge, 30000);
    }
  }

  /* ---------- Wiring ---------- */
  forgetOldKeys();
  window.addEventListener("hashchange", () => started && route());
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") pollApp();
  });
  $("status").addEventListener("click", () => (location.hash = "#/settings/data-client"));
  $("offline-retry").addEventListener("click", pollApp);
  armTwoStep($("stop"), {
    armedLabel: "Click again to stop",
    async run() {
      await api("/api/app/stop", {});
      stopped = true;
      setOffline(true, "Siphoned stopped. Double-click Siphoned.bat to start it again.");
    },
  });
  renderStatus();
  pollApp();
})();
