/* Leather refining screen: the best hide → leather plans and one selected plan in detail.
   The server builds and ranks every plan; this file only chooses what to show and words it. */
(() => {
  "use strict";
  const { $, api, esc, html, raw, setHTML, toast, icon, poll, state } = Siph;
  const { money, compact, ago, duration, percent, plural } = Fmt;

  const CITY_NAMES = {
    2004: "Bridgewatch",
    4002: "Fort Sterling",
    1002: "Lymhurst",
    3008: "Martlock",
    7: "Thetford",
    5003: "Brecilien",
    3005: "Caerleon",
  };
  const COLUMNS = 6;
  const finite = (v) => v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v));
  const cityName = (id) => CITY_NAMES[String(id)] || String(id ?? "Unknown city");
  const dash = html`<span class="t-3">—</span>`;

  /* ---------- Numbers (never negative on screen) ---------- */
  // Silver per focus point is a small rate: keep one decimal below 100.
  function rate(x) {
    const v = Math.abs(Number(x));
    return v.toLocaleString("en-US", { maximumFractionDigits: v < 100 ? 1 : 0 });
  }
  function decimals(x, digits) {
    return finite(x) ? Number(x).toLocaleString("en-US", { maximumFractionDigits: digits }) : "—";
  }
  // "+X" in good color, "loses X" in bad color. short = list form (compact with the exact value in title).
  function signedSilver(x, short = false) {
    if (!finite(x)) return dash;
    const v = Number(x),
      abs = Math.abs(v),
      text = short ? compact(abs) : money(abs),
      title = short ? raw(' title="' + esc(money(abs)) + '"') : "";
    if (Math.round(v) > 0) return html`<span class="num t-good"${title}>+${text}</span>`;
    if (Math.round(v) < 0) return html`<span class="num t-bad"${title}>loses ${text}</span>`;
    return html`<span class="num">0</span>`;
  }
  function signedRate(x) {
    if (!finite(x)) return dash;
    const v = Number(x);
    if (v > 0) return html`<span class="num t-good">+${rate(v)}</span>`;
    if (v < 0) return html`<span class="num t-bad">loses ${rate(v)}</span>`;
    return html`<span class="num">0</span>`;
  }
  const shortCount = (x) =>
    finite(x) ? html`<span class="num" title="${money(x)}">${compact(x)}</span>` : dash;

  /* ---------- Plan interpretation ---------- */
  // Only plans built entirely from your own fresh order scans are confirmed.
  function basis(row) {
    if (row.ready && row.depth_status === "local_scan") return { kind: "confirmed", label: "Confirmed", tone: "good" };
    if (row.ready || row.estimate) return { kind: "estimate", label: "Estimate", tone: "" };
    return row.scan_candidate
      ? { kind: "blocked", label: "Check in game", tone: "warn" }
      : { kind: "blocked", label: "No plan", tone: "muted" };
  }
  const chip = (label, tone) => html`<span class="chip${tone ? " chip--" + tone : ""}">${label}</span>`;
  const displayPlan = (p) => (p.ready ? p : p.estimate ? { ...p, ...p.estimate } : p);
  const tierLabel = (p) => "T" + p.tier + "." + p.enchantment;
  function materialName(id) {
    const m = String(id || "").match(/^T(\d+)_(HIDE|LEATHER)(?:_LEVEL(\d+)@\d+)?$/);
    return m ? "T" + m[1] + "." + (m[3] || "0") + " " + (m[2] === "HIDE" ? "hide" : "leather") : String(id ?? "");
  }
  // Server messages name items by id (T7_HIDE_LEVEL1@1); show them as "T7.1 hide".
  const plain = (text) => String(text).replace(/\bT\d+_(?:HIDE|LEATHER)(?:_LEVEL\d+@\d+)?/g, materialName);
  const routeText = (p) =>
    cityName(p.buy_city_id) + " → " + cityName(p.refine_city_id) + " → " + cityName(p.sell_city_id);
  function bestPerItem(rows) {
    const seen = new Set();
    return rows.filter((p) => !seen.has(p.item_id) && seen.add(p.item_id));
  }
  function bestPerRefinery(rows) {
    const seen = new Set();
    return rows.filter((p) => !seen.has(p.refine_city_id) && seen.add(p.refine_city_id));
  }
  function setupNeeded() {
    const s = data?.settings || {},
      enabled = s.enabled_cities || [];
    return {
      cash: Number(s.cash_budget || 0) <= 0,
      focus: Number(s.focus_budget || 0) <= 0,
      fees: !enabled.some((id) => finite(s.station_fees?.[id])),
    };
  }
  // Plain-word groups for the server's blocking reasons; the last flag marks reasons a price refresh can clear.
  const BLOCKERS = [
    [/older than your public-price estimate age limit/, "old", "Prices are too old", true],
    [/price is unavailable/, "missing", "Some prices are missing", true],
    [
      /history is too old|Refresh the finished-leather history|history is unavailable/,
      "history",
      "Sales history needs a refresh",
      true,
    ],
    [
      /margin after fees and buffer is not positive/,
      "loss",
      "The leather sells for less than it costs to make, after tax and fees",
      false,
    ],
    [/below your minimum daily volume/, "slow", "The leather sells too slowly for your minimum sales per day", false],
    [/volatility/, "swings", "Prices swing more than your volatility limit", false],
    [/coverage is too low/, "coverage", "Too few days of sales history", false],
    [/No whole leather fits/, "limits", "Your silver, focus or market limits leave no room for a whole batch", false],
    [/does not cover transport/, "transport", "Profit does not cover your transport cost", false],
    [/station fee/, "fee", "The station fee for the refining city is missing", false],
  ];
  function blockerSummary(blocked) {
    const counts = new Map();
    blocked.forEach((row) => {
      const keys = new Set();
      (row.estimate_blockers || []).forEach((text) => {
        const match = BLOCKERS.find(([pattern]) => pattern.test(text));
        if (match) keys.add(match);
      });
      keys.forEach((match) => counts.set(match, (counts.get(match) || 0) + 1));
    });
    const ranked = [...counts.entries()].sort((a, b) => b[1] - a[1]);
    const refreshable = blocked.filter((row) =>
      (row.estimate_blockers || []).some((text) => BLOCKERS.some(([p, , , r]) => r && p.test(text))),
    ).length;
    return { ranked, needsRefresh: blocked.length > 0 && refreshable * 2 >= blocked.length };
  }

  /* ---------- Screen state ---------- */
  let root = null,
    visible = false,
    data = null,
    loadedAt = 0,
    loadError = "",
    selected = null,
    userSelected = false,
    refreshing = false,
    breakdownOpen = false,
    saving = 0,
    saveEpoch = 0,
    saveChain = Promise.resolve();
  const open = { plans: true, blocked: false };
  const FIELDS = [
    { key: "focus_budget", id: "lr-focus", max: 30000, integer: true, message: "Enter whole focus points from 0 to 30,000." },
    { key: "cash_budget", id: "lr-silver", max: 1e15, integer: false, message: "Enter the silver to spend, 0 or more." },
  ];
  const pending = {}, // key → {value} edited but not saved yet
    timers = {};

  const serverNow = () =>
    finite(data?.server_time) ? Number(data.server_time) + (Date.now() - loadedAt) / 1000 : Date.now() / 1000;
  const isRefreshing = () => refreshing || data?.feed?.status === "refreshing";
  const refreshWait = () => Number(data?.feed?.next_refresh_at || 0) - serverNow();
  function refreshLabel() {
    if (isRefreshing()) return "Updating prices…";
    const wait = refreshWait();
    return wait > 0 ? "Refresh in " + duration(wait) : "Refresh prices";
  }
  const refreshDisabled = () => !data || isRefreshing() || refreshWait() > 0;

  /* ---------- Server calls ---------- */
  async function load() {
    const server = state.server,
      epoch = saveEpoch;
    try {
      const next = await api("/api/refining/state?server=" + encodeURIComponent(server));
      // A save answered meanwhile (or is still running): its reply is newer than this one.
      if (server !== state.server || epoch !== saveEpoch || saving) return;
      accept(next);
    } catch (err) {
      if (err.offline || server !== state.server) return;
      loadError = err.message;
      if (!data) render();
      console.warn(err);
    }
  }
  function accept(next) {
    data = next;
    loadedAt = Date.now();
    loadError = "";
    render();
  }
  async function refresh() {
    if (refreshDisabled()) return;
    const server = state.server;
    refreshing = true;
    render();
    try {
      const next = await api("/api/refining/refresh", { server, history_days: data.settings?.history_days });
      if (server === state.server && next?.settings) accept(next);
    } catch (err) {
      if (!err.offline) toast(err.message, { tone: "bad" });
    } finally {
      refreshing = false;
      render();
      poller.run();
    }
  }

  /* ---------- Focus and silver: saved 800 ms after the last valid edit ---------- */
  function readField(field) {
    const input = $(field.id),
      text = input.value.trim(),
      value = Number(text);
    if (text === "" || !Number.isFinite(value) || value < 0 || value > field.max || (field.integer && !Number.isInteger(value)))
      return { ok: false };
    return { ok: true, value };
  }
  function onEdit(field) {
    const input = $(field.id),
      error = $(field.id + "-error"),
      read = readField(field);
    clearTimeout(timers[field.key]);
    input.toggleAttribute("aria-invalid", !read.ok);
    error.hidden = read.ok;
    error.textContent = read.ok ? "" : field.message;
    if (!read.ok) {
      pending[field.key] = null;
      return;
    }
    if (!pending[field.key] && Number(data?.settings?.[field.key]) === read.value) return;
    pending[field.key] = { value: read.value };
    timers[field.key] = setTimeout(() => flush(field), 800);
  }
  function flush(field) {
    clearTimeout(timers[field.key]);
    const job = pending[field.key];
    if (!job || job.sent) return;
    job.sent = true;
    const server = state.server;
    saving++;
    saveEpoch++;
    saveChain = saveChain.then(async () => {
      try {
        const next = await api("/api/refining/settings", { server, settings: { [field.key]: job.value } });
        if (server === state.server) accept(next);
      } catch (err) {
        if (!err.offline) toast(err.message, { tone: "bad" });
      } finally {
        if (pending[field.key] === job) pending[field.key] = null;
        saving--;
        saveEpoch++;
        syncInputs();
      }
    });
  }
  function flushAll() {
    FIELDS.forEach((field) => pending[field.key] && flush(field));
  }
  // Shows the saved values, but never while the field is being edited or waits to be saved.
  function syncInputs() {
    if (!root || !data?.settings) return;
    FIELDS.forEach((field) => {
      const input = $(field.id);
      if (document.activeElement === input || pending[field.key]) return;
      const value = data.settings[field.key];
      if (finite(value) && input.value !== String(Number(value))) input.value = String(Number(value));
      input.removeAttribute("aria-invalid");
      $(field.id + "-error").hidden = true;
    });
  }

  /* ---------- Selection ---------- */
  function view() {
    const rows = Array.isArray(data?.plans) ? data.plans : [];
    const perFocus = (p) => {
      const v = Number(displayPlan(p).incremental_profit_per_focus);
      return Number.isFinite(v) ? v : -Infinity;
    };
    // Best route per leather in the server's order (confirmed first), then by silver per focus.
    const planned = bestPerItem(rows.filter((p) => p.ready || p.estimate)).sort((a, b) => perFocus(b) - perFocus(a));
    const plannedItems = new Set(planned.map((p) => p.item_id));
    const blocked = bestPerItem(rows.filter((p) => !plannedItems.has(p.item_id)));
    let row = userSelected ? rows.find((p) => p.id === selected) : null;
    if (!row) {
      userSelected = false;
      row = planned[0] || null;
      selected = row?.id ?? null;
    }
    return { rows, planned, blocked, row };
  }
  function select(id, focusRow = false) {
    if (!data?.plans?.some((p) => p.id === id)) return;
    const changed = id !== selected;
    selected = id;
    userSelected = true;
    render();
    if (changed) $("lr-detail").scrollTop = 0;
    if (focusRow) $("lr-list").querySelector('tr[data-plan="' + CSS.escape(id) + '"]')?.focus();
  }

  /* ---------- Drawing ---------- */
  // Siph.setHTML redraws only when the markup changed, so polls keep focus and scroll.
  function render() {
    if (!root) return;
    renderHeader();
    const v = view();
    renderList(v);
    renderDetail(v);
  }
  function renderHeader() {
    const f = data?.feed || {},
      err = f.error || f.history_error;
    const text = !data
      ? "Prices: your scans and public data"
      : isRefreshing()
        ? "Downloading hide and leather prices…"
        : "Prices: your scans and public data, " +
          (finite(f.last_success) ? "downloaded " + ago(serverNow() - Number(f.last_success)) : "not downloaded yet");
    setHTML(
      $("lr-feed"),
      html`${text}${err && !isRefreshing() ? html` · <span class="t-warn" title="${err}">last download failed</span>` : ""}`,
    );
    const button = $("lr-refresh");
    button.textContent = refreshLabel();
    button.disabled = refreshDisabled();
    if (isRefreshing()) button.setAttribute("aria-busy", "true");
    else button.removeAttribute("aria-busy");
    syncInputs();
  }

  function rowHTML(row, selectedItem) {
    const b = basis(row),
      p = displayPlan(row),
      planned = b.kind !== "blocked";
    return html`<tr data-plan="${row.id}" data-group="${planned ? "plans" : "blocked"}" tabindex="0" aria-selected="${String(row.item_id === selectedItem)}">
      <td><div class="item">${icon(row.item_id, null, 32)}<div class="item__text"><span class="item__name">${row.item_name}</span></div></div></td>
      <td class="lr-route">${routeText(row)}</td>
      <td class="num">${planned ? signedRate(p.incremental_profit_per_focus) : dash}</td>
      <td class="num">${planned ? signedSilver(p.profit_after_buffer, true) : dash}</td>
      <td class="num">${planned ? shortCount(p.quantity) : dash}</td>
      <td>${chip(b.label, b.tone)}</td>
    </tr>`;
  }
  const groupHTML = (key, label, extra = "") =>
    html`<tr class="table__group"><th colspan="${COLUMNS}" scope="colgroup"><button type="button" class="table__group-toggle" data-group-toggle="${key}" aria-expanded="${String(open[key])}">${label}</button>${extra}</th></tr>`;
  const cellHTML = (content) => html`<tr><td colspan="${COLUMNS}">${content}</td></tr>`;
  function renderList(v) {
    const body = $("lr-list-body");
    let content;
    if (!data && loadError)
      content = cellHTML(
        html`<div class="empty"><p class="empty__title">Could not load leather plans</p><p class="empty__text">${loadError}</p></div>`,
      );
    else if (!data)
      content = cellHTML(
        html`<div class="skeleton" aria-label="Loading">${[0, 1, 2, 3, 4].map(() => html`<span class="skeleton__bar"></span>`)}</div>`,
      );
    else if (!v.rows.length)
      content = cellHTML(
        html`<div class="empty"><p class="empty__title">No leather to check</p><p class="empty__text">Your tier limits in Settings leave no leather to refine.</p></div>`,
      );
    else {
      const item = v.row?.item_id ?? null,
        { ranked } = blockerSummary(v.blocked),
        top = ranked.length ? html`<span class="muted"> · mostly: ${ranked[0][0][2]}</span>` : "";
      content = html`${groupHTML("plans", "Plans (" + money(v.planned.length) + ")")}${
        open.plans
          ? v.planned.length
            ? v.planned.map((row) => rowHTML(row, item))
            : cellHTML(html`<span class="t-2">No leather has a plan right now.</span>`)
          : ""
      }${v.blocked.length ? groupHTML("blocked", "No plan (" + money(v.blocked.length) + ")", top) : ""}${
        v.blocked.length && open.blocked ? v.blocked.map((row) => rowHTML(row, item)) : ""
      }`;
    }
    const list = $("lr-list-wrap"),
      focusedRow = document.activeElement?.closest?.("#lr-list tr[data-plan]"),
      scroll = list.scrollTop;
    setHTML(body, content);
    if (focusedRow && !focusedRow.isConnected) {
      list.scrollTop = scroll;
      body.querySelector('tr[data-plan="' + CSS.escape(focusedRow.dataset.plan) + '"]')?.focus({ preventScroll: true });
    }
    $("lr-list-note").hidden = !v.rows.length;
  }

  function renderDetail(v) {
    const el = $("lr-detail");
    el.dataset.plan = v.row?.id ?? "";
    let content;
    if (!data)
      content = loadError
        ? ""
        : html`<div class="skeleton" aria-label="Loading">${[0, 1, 2].map(() => html`<span class="skeleton__bar"></span>`)}</div>`;
    else if (!v.row) content = noPlanHTML(v);
    else if (basis(v.row).kind === "blocked") content = blockedHTML(v.row);
    else content = planHTML(v.row);
    el.dataset.basis = !data ? "loading" : v.row ? basis(v.row).kind : "none";
    setHTML(el, content);
  }

  /* ---------- Detail: a plan ---------- */
  function headHTML(row, b) {
    return html`<div class="panel__head">
      <div class="item">${icon(row.item_id, null, 64)}<div class="item__text"><h2 class="item__name" id="lr-detail-title">${row.item_name}</h2><span class="item__sub">${routeText(row)}</span></div></div>
      ${chip(b.label, b.tone)}
    </div>`;
  }
  function stepsHTML(p) {
    const units = (q) => money(q.quantity) + " × " + materialName(q.item_id);
    const buy = (p.inputs || []).map((q) => units(q) + " at about " + money(q.price) + " each").join(" and ");
    const returns = (p.returns || []).map((q) => "about " + units(q)).join(" and ");
    const kept = p.return_mode === "retain";
    const sell =
      money(p.output?.quantity ?? p.quantity) +
      " × " +
      p.item_name +
      " into buy orders at about " +
      money(p.output?.price) +
      " each." +
      (returns
        ? kept
          ? " Keep the returned " + returns + "."
          : " Sell the returned " + returns + " in " + cityName(p.refine_city_id) + "."
        : "");
    return html`<ol class="steps" id="lr-steps">
      <li><div><div class="steps__title">Buy in ${cityName(p.buy_city_id)}</div><div class="steps__text">${buy}.</div></div></li>
      <li><div><div class="steps__title">Refine in ${cityName(p.refine_city_id)}</div><div class="steps__text">Use focus: ${money(p.focus_used)} focus, ${percent(p.return_rate)} of materials come back.</div></div></li>
      <li><div><div class="steps__title">Sell in ${cityName(p.sell_city_id)}</div><div class="steps__text">${sell}</div></div></li>
    </ol>`;
  }
  function planHTML(row) {
    const b = basis(row),
      p = displayPlan(row),
      s = data.settings || {},
      retained = p.return_mode === "retain",
      buffer = Number(s.price_buffer_fraction),
      oldest = finite(row.quote_age_seconds) ? duration(row.quote_age_seconds) + " old" : "of unknown age";
    const caveat =
      b.kind === "confirmed"
        ? "Prices and order sizes come from your game data (oldest price " +
          oldest +
          "). Orders can change while you travel; check again before buying."
        : "Estimate from public prices (oldest price " +
          oldest +
          "). Order sizes are not confirmed; search each item in Albion before buying.";
    return html`${headHTML(row, b)}
      <div class="panel__body lr-stack">
        <div class="decision" id="lr-decision">
          <span class="decision__label">Refine ${money(p.quantity)} × ${row.item_name}</span>
          <span class="decision__value">${signedRate(p.incremental_profit_per_focus)}</span>
          <span class="decision__note">silver per focus point, added by using focus</span>
        </div>
        ${stepsHTML(p)}
        <dl class="facts" id="lr-facts">
          <dt>${retained ? "Profit incl. kept materials" : "Profit"}</dt>
          <dd>${signedSilver(p.profit_after_buffer)}${b.kind === "estimate" ? chip("Estimate", "") : ""}<span class="facts__sub">after tax, fees${buffer > 0 ? " and " + percent(buffer, 0) + " safety margin" : ""}</span></dd>
          <dt>Silver needed</dt>
          <dd class="num">${money(p.capital_required)}<span class="facts__sub">upfront, before any sales</span></dd>
          <dt>Focus used</dt>
          <dd class="num">${money(p.focus_used)}${finite(s.focus_budget) ? html`<span class="facts__sub">of your ${money(s.focus_budget)}</span>` : ""}</dd>
        </dl>
        <p class="callout callout--info">${caveat}</p>
      </div>
      <div class="panel__body">${breakdownHTML(row)}</div>`;
  }

  /* ---------- Detail: no plan for the selected leather ---------- */
  function blockedHTML(row) {
    const reasons = row.estimate_blockers?.length ? row.estimate_blockers : row.reasons || [];
    const reference = Number(row.reference_incremental_profit_per_focus);
    return html`${headHTML(row, basis(row))}
      <div class="panel__body lr-stack">
        <div>
          <h3 class="section-title">Why there is no plan</h3>
          <ul class="lr-reasons" id="lr-reasons">${reasons.slice(0, 6).map((r) => html`<li>${plain(r)}</li>`)}</ul>
        </div>
        ${row.scan_candidate
          ? html`<p class="callout callout--info">Worth checking: open these items in the market in Albion so Siphoned reads their prices.</p>`
          : ""}
        ${Number.isFinite(reference) && reference > 0
          ? html`<p class="small t-2">For reference only, not a trade: ${rate(reference)} silver per focus from older prices.</p>`
          : ""}
      </div>
      <div class="panel__body">${breakdownHTML(row)}</div>`;
  }

  /* ---------- Detail: nothing to recommend ---------- */
  function refreshButtonHTML() {
    return html`<button type="button" class="btn btn--primary" data-refresh${refreshDisabled() ? raw(" disabled") : ""}${isRefreshing() ? raw(' aria-busy="true"') : ""}>${refreshLabel()}</button>`;
  }
  const emptyHTML = (title, text, action = "") =>
    html`<div class="empty"><p class="empty__title">${title}</p><p class="empty__text">${text}</p>${action}</div>`;
  function noPlanHTML(v) {
    const need = setupNeeded();
    if (need.fees)
      return html`<div class="panel__body">${emptyHTML(
        "Enter your station fees",
        "Plans need the station fee of at least one city you use; enter 0 for a free station." +
          (need.focus || need.cash ? " Also type the focus and silver to spend above." : ""),
        html`<a class="btn btn--primary" href="#/settings/leather">Open leather settings</a>`,
      )}</div>`;
    if (need.focus || need.cash)
      return html`<div class="panel__body">${emptyHTML(
        "Enter your " + (need.focus && need.cash ? "focus and silver" : need.focus ? "focus" : "silver"),
        "Type how much you want to spend at the top of this screen; plans appear here.",
      )}</div>`;
    const feed = data.feed || {},
      now = serverNow(),
      limitHours = Number(data.settings?.max_estimate_quote_age_hours || 24),
      downloaded = finite(feed.last_success) ? now - Number(feed.last_success) : null;
    if (isRefreshing())
      return html`<div class="panel__body">${emptyHTML(
        "Updating prices…",
        (downloaded === null ? "No prices downloaded yet." : "Saved prices are " + duration(downloaded) + " old.") +
          " Your plan appears here when the download finishes, usually within a minute.",
      )}</div>`;
    const { ranked, needsRefresh } = blockerSummary(v.blocked),
      limit = plural(limitHours, "hour"),
      recent = downloaded !== null && downloaded <= limitHours * 3600;
    if (needsRefresh)
      return html`<div class="panel__body">${emptyHTML(
        downloaded === null
          ? "No market prices yet"
          : recent
            ? "Most prices are older than your " + limit + " limit"
            : "Prices are " + duration(downloaded) + " old",
        recent
          ? "Public data has nothing newer. Open these items in the market in Albion so Siphoned reads them, or allow older prices in Settings."
          : "Plans only use prices from the last " + limit + "; refresh to get a plan.",
        refreshButtonHTML(),
      )}</div>`;
    const scan = v.blocked.find((p) => p.scan_candidate);
    return html`<div class="panel__body lr-stack">
      ${emptyHTML(
        "No profitable plan right now",
        plural(v.blocked.length, "leather") + " checked with your prices, fees, budget and limits.",
      )}
      ${ranked.length
        ? html`<ul class="lr-reasons" id="lr-reasons">${ranked
            .slice(0, 2)
            .map(([[, , text], count]) => html`<li>${text} (${money(count)} of ${money(v.blocked.length)})</li>`)}</ul>`
        : ""}
      ${scan ? html`<p class="small t-2">Worth checking in Albion: <strong>${scan.item_name}</strong> · ${routeText(scan)}</p>` : ""}
      <p class="small t-2">Try again later, or loosen the limits in Settings.</p>
    </div>`;
  }

  /* ---------- Full breakdown ---------- */
  function quoteChip(q) {
    if (q.source === "local") return chip("Game", "accent");
    if (q.source !== "public") return chip("No price", "muted");
    const maxAge = Number(data.settings?.max_estimate_quote_age_hours || 24) * 3600;
    return finite(q.seen) && serverNow() - Number(q.seen) > maxAge ? chip("Old", "warn") : chip("Public", "muted");
  }
  function quoteSub(q) {
    const seen = finite(q.seen) ? "seen " + ago(serverNow() - Number(q.seen)) : "not seen yet";
    return seen + " · " + (finite(q.depth) ? money(q.depth) + " at this price" : "amount not confirmed");
  }
  const factsHTML = (pairs) =>
    html`<dl class="facts">${pairs.map(([label, value, total]) =>
      total
        ? html`<dt class="facts__total">${label}</dt><dd class="facts__total">${value}</dd>`
        : html`<dt>${label}</dt><dd>${value}</dd>`,
    )}</dl>`;
  const block = (title, body) => html`<section><h3 class="section-title">${title}</h3>${body}</section>`;
  function breakdownHTML(row) {
    const p = displayPlan(row),
      planned = !!row.ready || !!row.estimate,
      retained = p.return_mode === "retain",
      caps = p.caps || {},
      output = p.output || {};
    const warnings = row.ready ? row.notes || [] : row.estimate ? row.estimate_warnings || [] : row.reasons || [];
    const price = (q) =>
      finite(q.price) ? html`<span class="num">${money(q.price)} each</span>${quoteChip(q)}` : chip("No price", "muted");
    const inputs = (p.inputs || []).map((q) => [
      materialName(q.item_id) + " × " + (planned ? money(q.quantity) : money(q.recipe_quantity) + " per leather"),
      html`${price(q)}<span class="facts__sub">${planned ? money(q.cost) + " total · " : ""}${quoteSub(q)}</span>`,
    ]);
    const returns = (p.returns || []).map((q) => [
      materialName(q.item_id) + (planned ? " × about " + money(q.quantity) : ""),
      html`${price(q)}<span class="facts__sub">${
        planned ? money(q.net_value) + (retained ? " kept value · " : " after tax · ") : ""
      }${retained ? "valued at the purchase price" : quoteSub(q)}</span>`,
    ]);
    const outputs = [
      [
        p.item_name + (planned ? " × " + money(output.quantity) : ""),
        html`${price(output)}<span class="facts__sub">${quoteSub(output)}</span>`,
      ],
    ];
    const capLabels = {
      focus: "Focus",
      cash: "Silver",
      historical_volume: "Market sales volume",
      volume: "Market sales volume",
      observed_depth: "Known order amount",
      depth: "Known order amount",
      load: "Load",
      max_output: "Your batch limit",
    };
    const silverCell = (x) => html`<span class="num">${money(x)}</span>`;
    const batch = [
      ["Materials bought", silverCell(p.material_cost)],
      ["Station fee", silverCell(p.station_fee)],
      ["Transport", silverCell(p.transport_cost)],
      ["Leather sales after tax", silverCell(p.sale_revenue)],
      ["Returned-material sales after tax", silverCell(p.return_sale_revenue)],
      ["Value kept in materials", silverCell(p.retained_material_value)],
      ["Safety margin", silverCell(p.buffer_amount)],
      [retained ? "Profit incl. kept materials" : "Profit", signedSilver(p.profit_after_buffer), true],
      ["Same batch without focus", signedSilver(p.without_focus_profit)],
      ["Silver added by focus", signedSilver(p.incremental_focus_profit)],
      ["Profit per focus point", signedRate(p.profit_per_focus)],
    ];
    const limits = Object.entries(capLabels)
      .filter(([key]) => key in caps)
      .map(([key, label]) => [label, finite(caps[key]) ? money(caps[key]) + " leather" : "No limit"]);
    const refining = [
      ["Focus per leather", decimals(p.focus_per_unit, 2) + (p.focus_source === "override" ? " (your number)" : "")],
      ["Return with / without focus", percent(p.return_rate) + " / " + percent(p.return_rate_without_focus)],
      ["Station fee per leather", decimals(p.station_fee_per_unit, 2)],
      ["Sales per day", money(row.volume_per_day) + " (" + percent(row.history_coverage, 0) + " of days covered)"],
      ["Daily price swings", percent(row.volatility_daily)],
      ["Material load", decimals(p.weight_kg, 1) + " kg"],
      ["Travel time", money(p.estimated_minutes) + " min"],
    ];
    const alternatives = bestPerRefinery((data.plans || []).filter((r) => r.item_id === row.item_id));
    return html`<details class="disclosure" id="lr-breakdown"${breakdownOpen ? raw(" open") : ""}>
      <summary>Full breakdown</summary>
      <div class="lr-stack">
        ${block("Buy in " + cityName(p.buy_city_id), inputs.length ? factsHTML(inputs) : html`<p class="small t-3">No prices yet.</p>`)}
        ${block(
          retained ? "Returned materials kept" : "Returns sold in " + cityName(p.refine_city_id),
          returns.length ? factsHTML(returns) : html`<p class="small t-3">Needs prices and a batch size.</p>`,
        )}
        ${block("Leather sold in " + cityName(p.sell_city_id), factsHTML(outputs))}
        ${planned ? block("Batch silver", factsHTML(batch)) : ""}
        ${limits.length ? block("What limits the batch", factsHTML(limits)) : ""}
        ${block("Refining", factsHTML(refining))}
        ${warnings.length
          ? block(
              row.ready ? "Notes" : row.estimate ? "Check before trading" : "Why there is no plan",
              html`<ul class="lr-reasons">${warnings.map((w) => html`<li>${plain(w)}</li>`)}</ul>`,
            )
          : ""}
        ${alternatives.length > 1 ? block("Other refining cities for " + tierLabel(row), alternativesHTML(alternatives)) : ""}
      </div>
    </details>`;
  }
  function alternativesHTML(rows) {
    return html`<div class="lr-scroll"><table class="table table--compact" id="lr-alternatives">
      <thead><tr><th scope="col">Refine in</th><th scope="col" class="num">Silver per focus</th><th scope="col" class="num">Profit</th><th scope="col" class="num">Batch</th><th scope="col">Prices</th></tr></thead>
      <tbody>${rows.map((row) => {
        const p = displayPlan(row),
          b = basis(row),
          planned = b.kind !== "blocked";
        return html`<tr data-plan="${row.id}" tabindex="0" aria-selected="${String(row.id === selected)}">
          <td>${cityName(row.refine_city_id)}</td>
          <td class="num">${planned ? signedRate(p.incremental_profit_per_focus) : dash}</td>
          <td class="num">${planned ? signedSilver(p.profit_after_buffer, true) : dash}</td>
          <td class="num">${planned ? shortCount(p.quantity) : dash}</td>
          <td>${chip(b.label, b.tone)}</td>
        </tr>`;
      })}</tbody>
    </table></div>`;
  }

  /* ---------- Markup and wiring ---------- */
  const fieldHTML = (field, label, attrs) =>
    html`<label class="field field--inline"><span class="field__label">${label}</span><input id="${field.id}" class="input input--sm num lr-budget" type="number" min="0" max="${field.max}" ${raw(attrs)} autocomplete="off"><span class="field__error" id="${field.id}-error" hidden></span></label>`;
  function mount(el) {
    root = el;
    root.innerHTML = String(html`<header class="screen__head">
        <h1>Leather refining</h1>
        <div class="screen__tools lr-tools">
          ${fieldHTML(FIELDS[0], "Focus to spend", 'step="1" inputmode="numeric"')}
          ${fieldHTML(FIELDS[1], "Silver to spend", 'step="any" inputmode="decimal"')}
          <p class="small t-2" id="lr-feed"></p>
          <button type="button" class="btn btn--sm" id="lr-refresh">Refresh prices</button>
        </div>
      </header>
      <div class="split">
        <div class="split__list" id="lr-list-wrap">
          <table class="table" id="lr-list" aria-label="Leather plans">
            <thead><tr>
              <th scope="col">Leather</th>
              <th scope="col">Route</th>
              <th scope="col" class="num">Silver per focus</th>
              <th scope="col" class="num">Profit</th>
              <th scope="col" class="num" title="Leather to refine">Batch</th>
              <th scope="col">Prices</th>
            </tr></thead>
            <tbody id="lr-list-body"></tbody>
          </table>
          <p class="small muted lr-list-note" id="lr-list-note" hidden>Each row is a different use of the same focus and silver; do not add them up.</p>
        </div>
        <aside class="panel split__detail" id="lr-detail" aria-labelledby="lr-detail-title"></aside>
      </div>`);

    FIELDS.forEach((field) => {
      const input = $(field.id);
      input.addEventListener("input", () => onEdit(field));
      input.addEventListener("change", () => onEdit(field));
      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter") flush(field);
      });
      input.addEventListener("blur", () => !pending[field.key] && syncInputs());
    });
    $("lr-refresh").addEventListener("click", refresh);
    root.addEventListener("click", (event) => {
      const target = event.target;
      if (target.closest("[data-refresh]")) return refresh();
      const toggle = target.closest("[data-group-toggle]");
      if (toggle) {
        const key = toggle.dataset.groupToggle;
        open[key] = !open[key];
        render();
        $("lr-list").querySelector('[data-group-toggle="' + key + '"]')?.focus();
        return;
      }
      const row = target.closest("tr[data-plan]");
      if (row && !target.closest("a,button,input,select,summary")) select(row.dataset.plan);
    });
    root.addEventListener("keydown", (event) => {
      const row = event.target.closest?.("tr[data-plan]");
      if (!row || event.target !== row) return;
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        select(row.dataset.plan, true);
      } else if ((event.key === "ArrowDown" || event.key === "ArrowUp") && row.closest("#lr-list")) {
        event.preventDefault();
        const rows = [...$("lr-list").querySelectorAll("tbody tr[data-plan]")],
          next = rows[rows.indexOf(row) + (event.key === "ArrowDown" ? 1 : -1)];
        if (next) select(next.dataset.plan, true);
      }
    });
    // `toggle` does not bubble; remember the breakdown fold across redraws.
    $("lr-detail").addEventListener(
      "toggle",
      (event) => {
        if (event.target.id === "lr-breakdown") breakdownOpen = event.target.open;
      },
      true,
    );
    render();
  }

  const poller = poll(load, 5000);
  Siph.screens.leather = {
    mount,
    show() {
      visible = true;
      render();
      poller.start();
    },
    hide() {
      visible = false;
      flushAll();
      poller.stop();
    },
    sync() {
      FIELDS.forEach((field) => {
        clearTimeout(timers[field.key]);
        pending[field.key] = null;
      });
      data = null;
      loadError = "";
      selected = null;
      userSelected = false;
      refreshing = false;
      saveEpoch++;
      if (root) FIELDS.forEach((field) => ($(field.id).value = ""));
      render();
      if (visible) poller.run();
    },
  };
})();
