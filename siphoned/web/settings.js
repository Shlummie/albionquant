/* Settings: game server, theme, the Albion Data Client, Black Market limits and leather refining setup.
   Forms save only with their Save button; a form with unsaved edits is never refilled by a refresh. */
(() => {
  "use strict";
  const { $, api, html, setHTML, toast, copyText, on, poll, state, SERVER_NAMES } = Siph;

  // Sub-route → panel id. "#/settings" alone shows the top.
  const PANELS = { "data-client": "set-client", "black-market": "set-bm", leather: "set-leather" };
  const CLIENT_EXE = "C:\\Program Files\\Albion Data Client\\albiondata-client.exe";
  // Used only until the first leather reply names the cities (same ids as refining.py REFINING_CITIES).
  const LR_CITIES = {
    2004: "Bridgewatch",
    4002: "Fort Sterling",
    1002: "Lymhurst",
    3008: "Martlock",
    7: "Thetford",
    5003: "Brecilien",
    3005: "Caerleon",
  };
  const SKILL_TIERS = [4, 5, 6, 7, 8];

  /* ---------- Numbers in forms ---------- */
  // Each number field: {key, label, hint, unit: "percent"|"minutes", min, max, int, nullable, positive, placeholder}.
  // min/max are in the shown unit. Percent fields show stored × 100; minutes fields show seconds ÷ 60.
  const clean = (x) => Number(Number(x).toPrecision(12));
  const plain = (x) => Number(x).toLocaleString("en-US", { maximumFractionDigits: 4 });
  const toShown = (f, v) =>
    v == null || v === "" || !Number.isFinite(Number(v))
      ? ""
      : String(f.unit === "percent" ? clean(v * 100) : f.unit === "minutes" ? clean(v / 60) : clean(v));
  const toStored = (f, n) => (f.unit === "percent" ? clean(n / 100) : f.unit === "minutes" ? clean(n * 60) : n);
  function rangeError(f) {
    if (f.max == null || f.max >= 1e9) return "Enter " + plain(f.min ?? 0) + " or more.";
    return "Enter a number from " + plain(f.min ?? 0) + " to " + plain(f.max) + ".";
  }
  // {value} in the stored unit, or {error} in plain words.
  function readNumber(input, f) {
    if (input.validity?.badInput) return { error: "Enter a number." };
    const text = input.value.trim();
    if (!text) return f.nullable ? { value: null } : { error: "Enter a number." };
    const n = Number(text);
    if (!Number.isFinite(n)) return { error: "Enter a number." };
    if (f.positive && n <= 0) return { error: "Enter a number above 0, or leave it blank." };
    if ((f.min != null && n < f.min) || (f.max != null && n > f.max)) return { error: rangeError(f) };
    if (f.int && !Number.isInteger(n)) return { error: "Enter a whole number." };
    return { value: toStored(f, n) };
  }
  function numberInput(f, id, extra = "") {
    return html`<input class="input num${extra}" id="${id}" type="number" inputmode="decimal" step="any" data-key="${f.key}" placeholder="${f.placeholder || ""}" aria-describedby="${id}-error">`;
  }
  function numberField(f, id) {
    return html`<label class="field">
      <span class="field__label">${f.label}</span>
      ${numberInput(f, id)}
      ${f.hint ? html`<span class="field__hint">${f.hint}</span>` : null}
      <span class="field__error" id="${id}-error" hidden></span>
    </label>`;
  }
  function selectField(key, id, label, options, hint) {
    return html`<label class="field">
      <span class="field__label">${label}</span>
      <select class="select" id="${id}" data-key="${key}" aria-describedby="${id}-error">
        ${options.map(([value, text]) => html`<option value="${value}">${text}</option>`)}
      </select>
      ${hint ? html`<span class="field__hint">${hint}</span>` : null}
      <span class="field__error" id="${id}-error" hidden></span>
    </label>`;
  }
  // Inline error under a control (aria-invalid + its .field__error).
  function setError(control, message) {
    if (message) control.setAttribute("aria-invalid", "true");
    else control.removeAttribute("aria-invalid");
    const slot = $(control.id + "-error");
    if (slot) {
      slot.textContent = message || "";
      slot.hidden = !message;
    }
    return !message;
  }
  function setNote(el, message) {
    el.textContent = message || "";
    el.hidden = !message;
  }
  function clearErrors(form) {
    for (const el of form.querySelectorAll('[aria-invalid="true"]')) setError(el, null);
    for (const el of form.querySelectorAll(".field__error")) setNote(el, null);
  }
  function firstInvalid(form) {
    form.querySelector('[aria-invalid="true"]')?.focus();
  }

  /* ---------- Unsaved edits ---------- */
  // A form is dirty when any control differs from what was last filled in from the server.
  // `ready()` is false while the form still shows another game server's values.
  const snapshot = (form) =>
    JSON.stringify([...form.querySelectorAll("input, select")].map((el) => (el.type === "checkbox" ? el.checked : el.value)));
  function tracker(form, buttons, ready) {
    const t = { base: null, saving: false, ready };
    t.dirty = () => t.base != null && snapshot(form) !== t.base;
    t.update = () => {
      const dirty = t.dirty(),
        current = t.ready();
      for (const button of buttons) button.disabled = t.saving || !dirty || !current;
    };
    t.mark = () => {
      t.base = snapshot(form);
      t.update();
    };
    form.addEventListener("input", t.update);
    form.addEventListener("change", t.update);
    return t;
  }
  function busy(button, on) {
    if (on) button.setAttribute("aria-busy", "true");
    else button.removeAttribute("aria-busy");
  }
  const fail = (err) => err?.offline || toast(err?.message || String(err), { tone: "bad" });
  const skeleton = () => html`<div class="skeleton" aria-hidden="true"><div class="skeleton__bar"></div><div class="skeleton__bar"></div><div class="skeleton__bar"></div></div>`;
  const nowOf = (stamp) => stamp ?? Date.now() / 1000;

  /* ---------- Layout ---------- */
  function layout() {
    const servers = Object.entries(SERVER_NAMES);
    return html`
      <header class="screen__head"><h1>Settings</h1></header>
      <div class="settings">
        <nav class="menu settings__nav" aria-label="Settings sections">
          <a href="#/settings" data-panel="set-general">General</a>
          <a href="#/settings/data-client" data-panel="set-client">Albion Data Client</a>
          <a href="#/settings/black-market" data-panel="set-bm">Black Market</a>
          <a href="#/settings/leather" data-panel="set-leather">Leather refining</a>
        </nav>
        <div class="settings__main">
          <section class="panel" id="set-general" aria-labelledby="set-general-title">
            <div class="panel__head"><h2 id="set-general-title">General</h2></div>
            <div class="panel__body settings__grid">
              <label class="field">
                <span class="field__label">Game server</span>
                <select class="select" id="set-server">
                  ${servers.map(([id, name]) => html`<option value="${id}">${name}</option>`)}
                </select>
                <span class="field__hint">Prices, runs and leather plans are kept for each server.</span>
              </label>
              <div class="field">
                <span class="field__label" id="set-theme-label">Theme</span>
                <div class="seg seg--boxed" id="set-theme" role="tablist" aria-labelledby="set-theme-label">
                  <button type="button" class="seg__tab" role="tab" data-theme-choice="dark">Dark</button>
                  <button type="button" class="seg__tab" role="tab" data-theme-choice="light">Light</button>
                </div>
              </div>
            </div>
          </section>

          <section class="panel" id="set-client" aria-labelledby="set-client-title">
            <div class="panel__head"><h2 id="set-client-title">Albion Data Client</h2></div>
            <div class="panel__body settings__stack">
              <p class="callout" id="set-client-status" role="status"></p>
              <p class="small muted" id="set-client-line"></p>
              <div class="btn-row">
                <button type="button" class="btn" id="set-client-btn" hidden></button>
              </div>
              <label class="check" id="set-autostart-row" hidden>
                <input type="checkbox" id="set-autostart">
                <span>Start Siphoned in the background when I sign in to Windows</span>
              </label>
              <dl class="facts" id="set-client-facts"></dl>
              <details class="disclosure">
                <summary>Start the Data Client by hand</summary>
                <div class="settings__stack">
                  <p class="small t-2">Run this in PowerShell when Siphoned does not start the Data Client itself.</p>
                  <code class="code" id="set-client-command"></code>
                  <div class="btn-row"><button type="button" class="btn btn--sm" id="set-client-copy">Copy</button></div>
                </div>
              </details>
            </div>
          </section>

          <section class="panel" id="set-bm" aria-labelledby="set-bm-title">
            <div class="panel__head"><h2 id="set-bm-title">Black Market</h2></div>
            <div class="panel__body" id="set-bm-body">${skeleton()}</div>
            <div class="panel__body settings__stack">
              <p class="small t-2" id="set-bm-scan-line">Loading scan status…</p>
              <div class="btn-row"><button type="button" class="btn" id="set-bm-scan">Scan now</button></div>
            </div>
          </section>

          <section class="panel" id="set-leather" aria-labelledby="set-leather-title">
            <div class="panel__head"><h2 id="set-leather-title">Leather refining</h2></div>
            <div class="panel__body" id="set-lr-body">${skeleton()}</div>
          </section>
        </div>
      </div>`;
  }

  /* ---------- General ---------- */
  let serverSaving = false;
  function renderGeneral() {
    const select = $("set-server");
    if (!serverSaving && document.activeElement !== select) select.value = state.server;
    const theme = document.documentElement.dataset.theme === "light" ? "light" : "dark";
    for (const tab of root.querySelectorAll("[data-theme-choice]"))
      tab.setAttribute("aria-selected", tab.dataset.themeChoice === theme ? "true" : "false");
  }
  async function saveServer() {
    const select = $("set-server"),
      server = select.value;
    if (server === state.server || serverSaving) return;
    serverSaving = true;
    select.disabled = true;
    try {
      await api("/api/arb/settings", { server });
      Siph.emit("server", server);
      toast("Now using the " + (SERVER_NAMES[server] || server) + " game server.", { tone: "good" });
    } catch (err) {
      select.value = state.server;
      fail(err);
    } finally {
      serverSaving = false;
      select.disabled = false;
    }
  }

  /* ---------- Albion Data Client ---------- */
  let clientBusy = false,
    autostartBusy = false,
    clientReply = null; // the latest /api/app/client reply, until the next /api/app poll
  function connectionSentence(c) {
    const now = nowOf(c?.server_time);
    if (c?.status === "receiving")
      return { tone: "good", text: "Game data is arriving." + (c.last_capture != null ? " Last game data " + Fmt.ago(now - c.last_capture) + "." : "") };
    if (c?.status === "idle" && c.last_capture != null)
      return {
        tone: "warn",
        text: "No new game data for " + Fmt.duration(now - c.last_capture) + ". Open a market in Albion to send prices.",
      };
    return { tone: "info", text: "No game data yet. Start the Data Client, then open a market in Albion." };
  }
  function renderClient() {
    const app = clientReply || state.app;
    if (!app) {
      setNote($("set-client-line"), "Checking the Data Client…");
      $("set-client-status").hidden = true;
      return;
    }
    const c = app.connection || {};
    const sentence = connectionSentence(c);
    const status = $("set-client-status");
    status.textContent = sentence.text;
    status.className = "callout callout--" + sentence.tone;
    status.hidden = false;
    setNote($("set-client-line"), app.client || "");
    const button = $("set-client-btn");
    button.hidden = !app.client_action;
    if (!clientBusy) {
      button.dataset.action = app.client_action || "";
      button.textContent = app.client_action === "start" ? "Start Data Client" : "Stop Data Client";
      button.className = "btn" + (app.client_action === "start" ? " btn--primary" : "");
    }
    $("set-autostart-row").hidden = !app.autostart?.available;
    if (!autostartBusy) $("set-autostart").checked = !!app.autostart?.enabled;
    const now = nowOf(c.server_time);
    const when = (stamp) => (stamp == null ? "Never" : Fmt.ago(now - stamp));
    setHTML(
      $("set-client-facts"),
      html`<dt>Last game data</dt><dd>${when(c.last_capture)}</dd>
        <dt>Last sale mail</dt><dd>${when(c.last_private)}</dd>
        <dt>Market messages</dt><dd class="num">${Fmt.money(c.order_messages || 0)}</dd>
        <dt>Sale mail messages</dt><dd class="num">${Fmt.money(c.private_messages || 0)}</dd>`,
    );
    const origin = location.origin;
    $("set-client-command").textContent =
      '& "' + CLIENT_EXE + '" -i ' + origin + "/ingest/current -p " + origin + "/private/current";
  }
  async function clientAction() {
    const button = $("set-client-btn"),
      action = button.dataset.action;
    if (!action || clientBusy) return;
    clientBusy = true;
    button.disabled = true;
    busy(button, true);
    button.textContent = action === "start" ? "Starting…" : "Stopping…";
    try {
      clientReply = await api("/api/app/client", { action });
    } catch (err) {
      fail(err);
    } finally {
      clientBusy = false;
      button.disabled = false;
      busy(button, false);
      renderClient();
    }
  }
  async function setAutostart() {
    const box = $("set-autostart"),
      wanted = box.checked;
    autostartBusy = true;
    box.disabled = true;
    try {
      const result = await api("/api/app/autostart", { enabled: wanted });
      box.checked = !!result.enabled;
      if (result.enabled !== wanted) toast("Windows did not keep this setting. Try again.", { tone: "bad" });
      else
        toast(
          wanted
            ? "Siphoned will start in the background when you sign in to Windows."
            : "Siphoned will no longer start when you sign in to Windows.",
          { tone: "good" },
        );
    } catch (err) {
      box.checked = !wanted;
      fail(err);
    } finally {
      autostartBusy = false;
      box.disabled = false;
    }
  }

  /* ---------- Black Market ---------- */
  // min_bm_price and min_profit live in the Black Market filter bar, not here.
  const BM_FIELDS = [
    { key: "min_margin", label: "Minimum profit as % of cost", unit: "percent", min: 0, max: 1000 },
    {
      key: "max_age_hours",
      label: "Trust prices up to (hours old)",
      min: 1,
      max: 720,
      hint: "Older prices are marked Old and not trusted.",
    },
    { key: "tax_rate", label: "Sales tax (%)", unit: "percent", min: 0, max: 50, hint: "4 with Premium, 8 without." },
    {
      key: "buffer",
      label: "Safety margin (%)",
      unit: "percent",
      min: 0,
      max: 75,
      hint: "Kept back from the Black Market price in case it drops.",
    },
    { key: "transport_per_item", label: "Travel cost per item", min: 0, max: 1e9, hint: "Silver for travel and risk." },
    {
      key: "enchant_fee",
      label: "Artifact Foundry fee per upgrade step",
      min: 0,
      max: 1e12,
      hint: "Silver, if the foundry charges one.",
    },
  ];
  const bm = { server: null, data: null, built: "", form: null, tracker: null, serial: 0, scanning: false };
  const bmId = (key) => "set-bm-" + key.replaceAll("_", "-");
  function buildBM(cities) {
    const key = cities.map((c) => c.id).join(",");
    if (bm.built === key && bm.form) return;
    bm.built = key;
    setHTML(
      $("set-bm-body"),
      html`<form id="set-bm-form" class="settings__stack" novalidate>
        <div class="settings__grid">${BM_FIELDS.map((f) => numberField(f, bmId(f.key)))}</div>
        <fieldset class="settings__fieldset" aria-describedby="set-bm-cities-error">
          <legend class="field__label">Cities you shop in</legend>
          <div class="settings__checks">
            ${cities.map(
              (c) => html`<label class="check"><input type="checkbox" data-city="${c.id}"><span>${c.name}</span></label>`,
            )}
          </div>
          <span class="field__error" id="set-bm-cities-error" hidden></span>
        </fieldset>
        <div class="btn-row settings__actions">
          <button type="submit" class="btn btn--primary" id="set-bm-save" disabled>Save</button>
        </div>
      </form>`,
    );
    bm.form = $("set-bm-form");
    bm.tracker = tracker(bm.form, [$("set-bm-save")], () => !!bm.server && bm.server === state.server);
    bm.form.addEventListener("submit", (event) => {
      event.preventDefault();
      saveBM();
    });
    bm.form.addEventListener("input", (event) => {
      if (event.target.getAttribute("aria-invalid") === "true") setError(event.target, null);
    });
    bm.form.addEventListener("change", (event) => {
      if (event.target.dataset.city) setNote($("set-bm-cities-error"), null);
    });
  }
  function fillBM(force) {
    const data = bm.data;
    if (!data?.profile) return;
    buildBM(data.market_cities || []);
    if (!force && (bm.tracker.dirty() || bm.tracker.saving)) return;
    const p = data.profile;
    for (const f of BM_FIELDS) $(bmId(f.key)).value = toShown(f, p[f.key] ?? 0);
    for (const box of bm.form.querySelectorAll("[data-city]")) box.checked = (p.cities || []).includes(box.dataset.city);
    clearErrors(bm.form);
    bm.tracker.mark();
  }
  function renderScan() {
    const data = bm.data;
    const line = $("set-bm-scan-line"),
      button = $("set-bm-scan");
    if (!data) return;
    const p = data.progress || {};
    const every = Fmt.duration(data.auto_scan_interval || 300);
    const priced = "Public prices for " + Fmt.money(p.cached_item_ids || 0) + " of " + Fmt.money(p.catalog_total || 0) + " items.";
    const head = p.busy
      ? "Scanning " + Fmt.money(p.processed || 0) + " of " + Fmt.money(p.total || 0) + " items now."
      : p.error
        ? "Scanning paused: " + p.error + " Saved prices are still used."
        : p.last_success
          ? "Last scan finished " + Fmt.ago(nowOf(data.now) - p.last_success) + "."
          : "No scan finished yet.";
    // Every read of the Black Market state (that screen, this page, the Multiboxer) may start the next scan.
    line.textContent = head + " " + priced + " Siphoned scans more every " + every + " while the Black Market screen or this page is open.";
    button.disabled = bm.scanning || !!p.busy;
  }
  async function loadBM(force = false) {
    const server = state.server,
      serial = ++bm.serial;
    const data = await api("/api/bm/state?server=" + encodeURIComponent(server));
    if (serial !== bm.serial || server !== state.server) return;
    const changed = bm.server !== server;
    bm.server = server;
    bm.data = data;
    fillBM(force || changed);
    renderScan();
    applyScroll();
  }
  function readBM() {
    const settings = {};
    let ok = true;
    for (const f of BM_FIELDS) {
      const input = $(bmId(f.key)),
        result = readNumber(input, f);
      ok = setError(input, result.error) && ok;
      if (!result.error) settings[f.key] = result.value;
    }
    settings.cities = [...bm.form.querySelectorAll("[data-city]:checked")].map((box) => box.dataset.city);
    if (!settings.cities.length) {
      setNote($("set-bm-cities-error"), "Choose at least one city.");
      ok = false;
    } else setNote($("set-bm-cities-error"), null);
    return ok ? settings : null;
  }
  async function saveBM() {
    const t = bm.tracker,
      button = $("set-bm-save");
    if (t.saving || !t.dirty() || !t.ready()) return;
    const settings = readBM();
    if (!settings) {
      if (!bm.form.querySelector('[aria-invalid="true"]')) bm.form.querySelector("[data-city]")?.focus();
      firstInvalid(bm.form);
      return;
    }
    const server = bm.server;
    t.saving = true;
    t.update();
    busy(button, true);
    try {
      const result = await api("/api/bm/settings", { server, settings });
      if (server === state.server && bm.data) {
        bm.serial++; // a load started before the save must not replace the saved reply
        bm.data.profile = result.profile;
        t.saving = false;
        fillBM(true);
      }
      toast("Saved", { tone: "good" });
    } catch (err) {
      fail(err);
    } finally {
      t.saving = false;
      busy(button, false);
      t.update();
    }
  }
  const SCAN_REASONS = {
    "Scan already running.": "A scan is already running.",
    "Public API cooldown active.": "The public price service asked Siphoned to wait. Try again in a few minutes.",
    "Scanner is cooling down.": "A scan just ran. Try again in a minute.",
  };
  async function scanNow() {
    const button = $("set-bm-scan");
    if (bm.scanning) return;
    bm.scanning = true;
    button.disabled = true;
    busy(button, true);
    try {
      const result = await api("/api/bm/scan", { server: state.server, mode: "next", count: 800 });
      if (result.started) toast("Scan started. New prices arrive in batches.", { tone: "good" });
      else toast(SCAN_REASONS[result.reason] || result.reason || "The scan did not start.", { tone: "info" });
      if (bm.data && result.progress) bm.data.progress = result.progress;
    } catch (err) {
      fail(err);
    } finally {
      bm.scanning = false;
      busy(button, false);
      renderScan();
      bmPoll.run();
    }
  }

  /* ---------- Leather refining ---------- */
  // Every DEFAULT_REFINING_SETTINGS key except focus_budget and cash_budget (set on the Leather screen),
  // the per-city and per-leather maps, skills, the daily bonus and the route choices, which have their own controls.
  const LR_LIMITS = [
    {
      key: "min_daily_volume",
      label: "Minimum leather sales per day",
      min: 0,
      max: 1e12,
      hint: "Average sales in the selling city.",
    },
    {
      key: "max_volume_share",
      label: "Maximum share of daily sales (%)",
      unit: "percent",
      min: 0,
      max: 100,
      hint: "Limits each purchase and sale to this share of the market's daily trade.",
    },
    { key: "max_output_units", label: "Maximum leather per batch", min: 1, max: 1e9, int: true },
    { key: "history_days", label: "Price history (days)", min: 4, max: 90, int: true },
    {
      key: "max_volatility",
      label: "Maximum daily price swing (%)",
      unit: "percent",
      min: 0,
      max: 1000,
      nullable: true,
      placeholder: "No limit",
    },
    { key: "min_history_coverage", label: "Minimum history coverage (%)", unit: "percent", min: 0, max: 100 },
    { key: "max_history_age_hours", label: "Maximum history age (hours)", min: 1, max: 720 },
    {
      key: "max_estimate_quote_age_hours",
      label: "Estimate price age limit (hours)",
      min: 1,
      max: 168,
      hint: "Public prices older than this are not used.",
    },
    {
      key: "max_quote_age_seconds",
      label: "Confirmed price age limit (minutes)",
      unit: "minutes",
      min: 1 / 60,
      max: 1440,
      hint: "Your scans older than this cannot confirm a plan.",
    },
    { key: "price_buffer_fraction", label: "Sale price buffer (%)", unit: "percent", min: 0, max: 90 },
    { key: "transport_cost", label: "Transport cost per trip", min: 0, max: 1e15 },
    { key: "transport_minutes", label: "Travel time (minutes)", min: 0, max: 10080 },
    { key: "max_load_kg", label: "Maximum load (kg)", min: 0.01, max: 1e9, nullable: true, placeholder: "No limit" },
  ];
  const LR_TAX = { key: "tax_rate", label: "Sales tax (%)", unit: "percent", min: 0, max: 50, hint: "4 with Premium, 8 without." };
  const LR_DAILY = { key: "daily_bonus", label: "Daily bonus (%)", unit: "percent", min: 0, max: 100 };
  const LR_SKILL = { min: 0, max: 100, int: true };
  const LR_FEE = { min: 0, max: 1e9, nullable: true, placeholder: "Unknown" };
  const LR_BONUS = { unit: "percent", min: 0, max: 1000, nullable: true };
  const LR_FOCUS = { min: 0, max: 1e9, nullable: true, positive: true, placeholder: "From skills" };
  const lr = { server: null, data: null, built: "", form: null, tracker: null, serial: 0 };
  const lrId = (key) => "set-lr-" + key.replaceAll("_", "-");
  const lrCities = () => {
    const list = lr.data?.metadata?.cities;
    return Array.isArray(list) && list.length
      ? list.map((c) => ({ ...c, id: String(c.id), name: c.name || LR_CITIES[c.id] || String(c.id) }))
      : Object.entries(LR_CITIES).map(([id, name]) => ({ id, name }));
  };
  const lrRecipes = () => (Array.isArray(lr.data?.metadata?.recipes) ? lr.data.metadata.recipes : []);
  const cityName = (id) => lrCities().find((c) => c.id === String(id))?.name || LR_CITIES[id] || String(id);
  function localDateTime(stamp) {
    if (stamp == null || !Number.isFinite(Number(stamp))) return "";
    const d = new Date(Number(stamp) * 1000),
      pad = (n) => String(n).padStart(2, "0");
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + "T" + pad(d.getHours()) + ":" + pad(d.getMinutes());
  }
  const dateTime = (stamp) =>
    new Date(Number(stamp) * 1000).toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    });

  function buildLeather() {
    const cities = lrCities(),
      recipes = lrRecipes();
    const key = cities.map((c) => c.id).join(",") + "|" + recipes.map((r) => r.item_id).join(",");
    if (lr.built === key && lr.form) return;
    lr.built = key;
    const cityOptions = [["any", "Best enabled city"], ...cities.map((c) => [c.id, c.name])];
    const tiers = [2, 3, 4, 5, 6, 7, 8].map((t) => [t, "Tier " + t]);
    setHTML(
      $("set-lr-body"),
      html`<form id="set-lr-form" class="settings__stack settings__stack--loose" novalidate>
        <section class="settings__section" aria-labelledby="set-lr-cities-title">
          <h3 class="section-title" id="set-lr-cities-title">Cities</h3>
          <p class="small t-2">Station fee is silver per 100 nutrition. Leave it blank when you don't know it: that city is not used for refining. 0 means free. Leave the production bonus blank for the game's normal bonus.</p>
          <div class="settings__table">
            <table class="table table--compact">
              <thead><tr><th scope="col">Use</th><th scope="col" class="num">Station fee</th><th scope="col" class="num">Production bonus (%)</th><th scope="col" class="num">Return rate</th></tr></thead>
              <tbody>
                ${cities.map(
                  (c) => html`<tr>
                    <td><label class="check"><input type="checkbox" data-lr-city="${c.id}"><span>${c.name}</span></label></td>
                    <td class="num">
                      <input class="input input--sm num settings__cell-input" id="set-lr-fee-${c.id}" type="number" inputmode="decimal" step="any" data-lr-fee="${c.id}" placeholder="Unknown" aria-label="${c.name} station fee, silver per 100 nutrition" aria-describedby="set-lr-fee-${c.id}-error">
                      <span class="field__error" id="set-lr-fee-${c.id}-error" hidden></span>
                    </td>
                    <td class="num">
                      <input class="input input--sm num settings__cell-input" id="set-lr-bonus-${c.id}" type="number" inputmode="decimal" step="any" data-lr-bonus="${c.id}" aria-label="${c.name} production bonus, percent" aria-describedby="set-lr-bonus-${c.id}-error">
                      <span class="field__error" id="set-lr-bonus-${c.id}-error" hidden></span>
                    </td>
                    <td class="num" data-lr-return="${c.id}">—</td>
                  </tr>`,
                )}
              </tbody>
            </table>
          </div>
          <span class="field__error" id="set-lr-cities-error" hidden></span>
        </section>

        <section class="settings__section" aria-labelledby="set-lr-skills-title">
          <h3 class="section-title" id="set-lr-skills-title">Refining skills</h3>
          <p class="small t-2">Your leather refiner levels from the Destiny Board (0–100). They lower the focus each leather costs.</p>
          <div class="settings__grid settings__grid--five">
            ${SKILL_TIERS.map((t) => numberField({ ...LR_SKILL, key: "skill_" + t, label: "T" + t + " level" }, "set-lr-skill-" + t))}
          </div>
        </section>

        <section class="settings__section" aria-labelledby="set-lr-daily-title">
          <h3 class="section-title" id="set-lr-daily-title">Daily leather bonus</h3>
          <div class="settings__grid">
            ${selectField("daily_bonus_mode", lrId("daily_bonus_mode"), "Bonus", [
              ["auto", "Use the confirmed event bonus"],
              ["manual", "Enter it myself"],
            ])}
          </div>
          <div class="settings__grid" id="set-lr-manual-daily" hidden>
            ${numberField(LR_DAILY, lrId("daily_bonus"))}
            <label class="field">
              <span class="field__label">Bonus ends (your time)</span>
              <input class="input" id="set-lr-daily-bonus-expires-at" type="datetime-local" data-key="daily_bonus_expires_at" aria-describedby="set-lr-daily-bonus-expires-at-error">
              <span class="field__hint">After that, 0% is used.</span>
              <span class="field__error" id="set-lr-daily-bonus-expires-at-error" hidden></span>
            </label>
          </div>
          <p class="small t-2" id="set-lr-daily-status"></p>
        </section>

        <section class="settings__section" aria-labelledby="set-lr-trade-title">
          <h3 class="section-title" id="set-lr-trade-title">Buying and selling</h3>
          <div class="settings__grid">
            ${numberField(LR_TAX, lrId("tax_rate"))}
            ${selectField("buy_city", lrId("buy_city"), "Buy hides in", cityOptions)}
            ${selectField("refine_city", lrId("refine_city"), "Refine in", cityOptions)}
            ${selectField("sell_city", lrId("sell_city"), "Sell leather in", cityOptions)}
            ${selectField("return_mode", lrId("return_mode"), "Returned materials", [
              ["sell", "Sell them in the refining city"],
              ["retain", "Keep them"],
            ])}
          </div>
        </section>

        <details class="disclosure">
          <summary>More limits</summary>
          <div class="settings__grid">
            ${selectField("min_tier", lrId("min_tier"), "Minimum tier", tiers)}
            ${selectField("max_tier", lrId("max_tier"), "Maximum tier", tiers)}
            ${selectField("max_enchantment", lrId("max_enchantment"), "Maximum enchantment", [0, 1, 2, 3, 4].map((e) => [e, "." + e]))}
            ${LR_LIMITS.map((f) => numberField(f, lrId(f.key)))}
          </div>
        </details>

        <details class="disclosure">
          <summary>Focus per leather (optional)</summary>
          <div class="settings__stack">
            <p class="small t-2">Only needed when Albion's refining preview shows a different focus cost: preview focus ÷ leather count. Blank uses your skills.</p>
            <div class="settings__grid settings__grid--narrow">
              ${recipes.map((r) => numberField({ ...LR_FOCUS, key: "focus:" + r.item_id, label: r.item_name || r.item_id }, "set-lr-focus-" + r.item_id.replace(/[^A-Za-z0-9]/g, "-")))}
            </div>
          </div>
        </details>

        <div class="btn-row settings__actions">
          <button type="button" class="btn btn--ghost" id="set-lr-discard" disabled>Discard changes</button>
          <button type="submit" class="btn btn--primary" id="set-lr-save" disabled>Save</button>
        </div>
      </form>`,
    );
    lr.form = $("set-lr-form");
    lr.tracker = tracker(lr.form, [$("set-lr-save"), $("set-lr-discard")], () => !!lr.server && lr.server === state.server);
    lr.form.addEventListener("submit", (event) => {
      event.preventDefault();
      saveLeather();
    });
    lr.form.addEventListener("input", (event) => {
      if (event.target.getAttribute("aria-invalid") === "true") setError(event.target, null);
    });
    lr.form.addEventListener("change", (event) => {
      const target = event.target;
      if (target.getAttribute("aria-invalid") === "true") setError(target, null);
      if (target.dataset.lrCity) setNote($("set-lr-cities-error"), null);
      if (target.id === lrId("daily_bonus_mode")) $("set-lr-manual-daily").hidden = target.value !== "manual";
    });
    $("set-lr-discard").addEventListener("click", () => fillLeather(true));
  }
  const focusInput = (itemId) => $("set-lr-focus-" + itemId.replace(/[^A-Za-z0-9]/g, "-"));

  // Values that come from the latest calculation, not from the form: return rates, fee ages, bonus in use.
  function renderLeatherInfo() {
    const data = lr.data;
    if (!data || !lr.form) return;
    const now = nowOf(data.server_time);
    for (const c of lrCities()) {
      const cell = lr.form.querySelector('[data-lr-return="' + c.id + '"]');
      if (cell)
        cell.textContent =
          c.return_rate == null
            ? "—"
            : Fmt.percent(c.return_rate) + " with focus · " + Fmt.percent(c.return_rate_without_focus) + " without";
      const fee = $("set-lr-fee-" + c.id);
      const stamp = data.metadata?.station_fee_updated_at?.[c.id];
      if (fee) fee.title = stamp != null ? "Entered " + Fmt.ago(now - stamp) : "Not entered yet";
      const bonus = $("set-lr-bonus-" + c.id);
      if (bonus && c.base_bonus != null)
        bonus.placeholder = clean((Number(c.base_bonus) + Number(c.leather_bonus || 0)) * 100) + "%";
    }
    // Which daily leather bonus applies now.
    const b = data.metadata?.daily_bonus || {},
      value = Number.isFinite(Number(b.value)) ? Number(b.value) : 0,
      manual = data.settings?.daily_bonus_mode === "manual",
      expired = b.status === "expired" || (manual && b.end != null && Number(b.end) <= now),
      confirmed = ["confirmed_bonus", "confirmed_zero", "manual"].includes(b.status);
    const how = expired
      ? "expired, so 0% is used"
      : confirmed
        ? (manual ? "entered by you" : "confirmed event") + (b.end != null ? ", ends " + dateTime(b.end) : "")
        : "not confirmed, so 0% is used";
    $("set-lr-daily-status").textContent =
      "In use now: " + Fmt.percent(value) + " (" + how + ")." + (b.error && !expired ? " " + b.error : "");
  }
  function fillLeather(force) {
    const data = lr.data;
    if (!data?.settings) return;
    buildLeather();
    renderLeatherInfo();
    if (!force && (lr.tracker.dirty() || lr.tracker.saving)) return;
    const s = data.settings;
    for (const c of lrCities()) {
      const use = lr.form.querySelector('[data-lr-city="' + c.id + '"]');
      if (use) use.checked = (s.enabled_cities || []).includes(c.id);
      const fee = $("set-lr-fee-" + c.id);
      if (fee) fee.value = toShown(LR_FEE, s.station_fees?.[c.id]);
      const bonus = $("set-lr-bonus-" + c.id);
      if (bonus) bonus.value = toShown(LR_BONUS, s.city_bonus_overrides?.[c.id]);
    }
    for (const t of SKILL_TIERS) $("set-lr-skill-" + t).value = toShown(LR_SKILL, s.skills?.[String(t)] ?? 0);
    $(lrId("daily_bonus_mode")).value = s.daily_bonus_mode || "auto";
    $("set-lr-manual-daily").hidden = s.daily_bonus_mode !== "manual";
    $(lrId("daily_bonus")).value = toShown(LR_DAILY, s.daily_bonus ?? 0);
    $("set-lr-daily-bonus-expires-at").value = localDateTime(s.daily_bonus_expires_at);
    $(lrId("tax_rate")).value = toShown(LR_TAX, s.tax_rate);
    for (const key of ["buy_city", "refine_city", "sell_city", "return_mode", "min_tier", "max_tier", "max_enchantment"])
      $(lrId(key)).value = String(s[key]);
    for (const f of LR_LIMITS) $(lrId(f.key)).value = toShown(f, s[f.key]);
    for (const r of lrRecipes()) {
      const input = focusInput(r.item_id);
      if (input) input.value = toShown(LR_FOCUS, s.focus_cost_overrides?.[r.item_id]);
    }
    clearErrors(lr.form);
    lr.tracker.mark();
  }
  // The saved settings with the form's values, or null after marking errors.
  function readLeather() {
    const saved = lr.data.settings,
      form = lr.form;
    const s = JSON.parse(JSON.stringify(saved));
    // The Leather screen owns these two; leaving them out keeps its latest values (the server merges).
    delete s.focus_budget;
    delete s.cash_budget;
    let ok = true;
    const take = (input, f, assign) => {
      const result = readNumber(input, f);
      ok = setError(input, result.error) && ok;
      if (!result.error) assign(result.value);
    };
    s.enabled_cities = [...form.querySelectorAll("[data-lr-city]:checked")].map((box) => box.dataset.lrCity);
    if (!s.enabled_cities.length) {
      setNote($("set-lr-cities-error"), "Use at least one city.");
      ok = false;
    } else setNote($("set-lr-cities-error"), null);
    s.station_fees = { ...saved.station_fees };
    s.city_bonus_overrides = { ...saved.city_bonus_overrides };
    for (const c of lrCities()) {
      const fee = $("set-lr-fee-" + c.id),
        bonus = $("set-lr-bonus-" + c.id);
      if (fee) take(fee, LR_FEE, (v) => (s.station_fees[c.id] = v));
      if (bonus) take(bonus, LR_BONUS, (v) => (s.city_bonus_overrides[c.id] = v));
    }
    s.skills = {};
    for (const t of SKILL_TIERS) take($("set-lr-skill-" + t), LR_SKILL, (v) => (s.skills[String(t)] = v));
    s.daily_bonus_mode = $(lrId("daily_bonus_mode")).value;
    if (s.daily_bonus_mode === "manual") {
      take($(lrId("daily_bonus")), LR_DAILY, (v) => (s.daily_bonus = v));
      const input = $("set-lr-daily-bonus-expires-at");
      const stamp = input.value ? Date.parse(input.value) / 1000 : null;
      if (input.value && !Number.isFinite(stamp)) ok = setError(input, "Enter a valid date and time.") && ok;
      else if (stamp == null && s.daily_bonus > 0) ok = setError(input, "Enter when the bonus ends.") && ok;
      else {
        setError(input, null);
        s.daily_bonus_expires_at = stamp;
      }
    }
    take($(lrId("tax_rate")), LR_TAX, (v) => (s.tax_rate = v));
    for (const key of ["buy_city", "refine_city", "sell_city", "return_mode"]) s[key] = $(lrId(key)).value;
    for (const key of ["min_tier", "max_tier", "max_enchantment"]) s[key] = Number($(lrId(key)).value);
    for (const f of LR_LIMITS) take($(lrId(f.key)), f, (v) => (s[f.key] = v));
    s.focus_cost_overrides = { ...saved.focus_cost_overrides };
    for (const r of lrRecipes()) {
      const input = focusInput(r.item_id);
      if (input) take(input, LR_FOCUS, (v) => (s.focus_cost_overrides[r.item_id] = v));
    }
    // Route cities must be enabled (the server rejects it otherwise).
    for (const key of ["buy_city", "refine_city", "sell_city"]) {
      const select = $(lrId(key));
      const wrong = s[key] !== "any" && s.enabled_cities.length && !s.enabled_cities.includes(s[key]);
      ok = setError(select, wrong ? "Use " + cityName(s[key]) + " above, or choose Best enabled city." : null) && ok;
    }
    const tierWrong = s.min_tier > s.max_tier;
    ok = setError($(lrId("max_tier")), tierWrong ? "The maximum tier must be at least the minimum tier." : null) && ok;
    if (ok && s.tax_rate + s.price_buffer_fraction >= 1)
      ok = setError($(lrId("price_buffer_fraction")), "Sales tax and this buffer must stay below 100% together.") && ok;
    return ok ? s : null;
  }
  async function loadLeather(force = false) {
    const server = state.server,
      serial = ++lr.serial;
    const data = await api("/api/refining/state?server=" + encodeURIComponent(server));
    if (serial !== lr.serial || server !== state.server) return;
    const changed = lr.server !== server;
    lr.server = server;
    lr.data = data;
    fillLeather(force || changed);
    applyScroll();
  }
  async function saveLeather() {
    const t = lr.tracker,
      button = $("set-lr-save");
    if (t.saving || !t.dirty() || !t.ready()) return;
    const settings = readLeather();
    if (!settings) {
      const details = lr.form.querySelector('[aria-invalid="true"]')?.closest("details");
      if (details) details.open = true;
      if (!lr.form.querySelector('[aria-invalid="true"]')) lr.form.querySelector("[data-lr-city]")?.focus();
      firstInvalid(lr.form);
      return;
    }
    const server = lr.server;
    t.saving = true;
    t.update();
    busy(button, true);
    try {
      const result = await api("/api/refining/settings", { server, settings });
      if (server === state.server) {
        lr.serial++; // a load started before the save must not replace the saved reply
        lr.data = result;
        t.saving = false;
        fillLeather(true);
      }
      toast("Saved", { tone: "good" });
    } catch (err) {
      fail(err);
    } finally {
      t.saving = false;
      busy(button, false);
      t.update();
    }
  }

  /* ---------- Screen ---------- */
  let root = null,
    active = false,
    scrollTarget = null; // {id, until}: panels above it may still grow while their data loads
  const bmPoll = poll(() => loadBM(), 10000);
  function applyScroll() {
    if (!scrollTarget || performance.now() > scrollTarget.until) return (scrollTarget = null);
    if (scrollTarget.id === "set-general") root.scrollTop = 0;
    else $(scrollTarget.id).scrollIntoView({ block: "start" });
  }
  function scrollTo(sub) {
    const id = PANELS[sub] || "set-general";
    for (const link of root.querySelectorAll(".settings__nav a")) {
      if (link.dataset.panel === id) link.setAttribute("aria-current", "true");
      else link.removeAttribute("aria-current");
    }
    scrollTarget = { id, until: performance.now() + 4000 };
    requestAnimationFrame(applyScroll);
  }
  function mount(section) {
    root = section;
    setHTML(root, layout());
    $("set-server").addEventListener("change", saveServer);
    for (const tab of root.querySelectorAll("[data-theme-choice]"))
      tab.addEventListener("click", () => {
        Siph.setTheme(tab.dataset.themeChoice);
        renderGeneral();
      });
    $("set-client-btn").addEventListener("click", clientAction);
    $("set-autostart").addEventListener("change", setAutostart);
    $("set-client-copy").addEventListener("click", async () => {
      const ok = await copyText($("set-client-command").textContent);
      toast(ok ? "Command copied." : "Copy did not work. Select the command and copy it by hand.", {
        tone: ok ? "good" : "bad",
      });
    });
    $("set-bm-scan").addEventListener("click", scanNow);
    // Once the user scrolls or types, stop moving the page to the requested panel.
    for (const name of ["wheel", "touchstart", "keydown", "pointerdown"])
      root.addEventListener(name, () => (scrollTarget = null), { passive: true });
    // A link to the route already shown changes no hash, so scroll here too.
    for (const link of root.querySelectorAll(".settings__nav a"))
      link.addEventListener("click", (event) => {
        if (location.hash !== link.getAttribute("href")) return;
        event.preventDefault();
        scrollTo(Object.keys(PANELS).find((sub) => PANELS[sub] === link.dataset.panel) || null);
      });
    on("app", () => {
      clientReply = null;
      if (!root) return;
      renderGeneral();
      renderClient();
    });
    renderGeneral();
    renderClient();
  }
  function show(sub) {
    active = true;
    renderGeneral();
    renderClient();
    bmPoll.start();
    loadLeather().catch(fail);
    scrollTo(sub);
  }
  function hide() {
    active = false;
    bmPoll.stop();
  }
  // The game server changed: forms belong to the old server, so refill them from the new one.
  function sync() {
    if (!root) return;
    renderGeneral();
    bm.server = lr.server = null;
    // Keep Save disabled until each form is refilled from the new server.
    bm.tracker?.update();
    lr.tracker?.update();
    if (active) {
      bmPoll.run();
      loadLeather(true).catch(fail);
    }
  }

  Siph.screens.settings = { mount, show, hide, sync };
})();
