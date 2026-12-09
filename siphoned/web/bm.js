/* Black Market screen: one list of items worth a look in the city you shop in, a detail panel that
   says what to pay and what to do next, and the Run of items bought. The trading rules live in
   bm_logic.js (window.BMLogic); this file holds state, server calls and markup. Nothing is traded
   automatically. Public prices are estimates. */
(() => {
  "use strict";
  const { $, api, html, raw, setHTML, toast, copyText, armTwoStep, icon, poll, debounce, openPopover } = Siph;
  const { money, compact, ago } = Fmt;
  const L = window.BMLogic;

  const GROUPS = ["buy", "check", "done", "out"];
  const COLUMNS = [
    ["item", "Item", false],
    ["pays", "Black Market pays", true],
    ["limit", "Buy at most", true],
    ["seen", "Last seen here", true],
    ["profit", "Profit", true],
    ["status", "Status", false],
  ];
  const STATUS_RANK = { buy: 0, check: 1, out: 2, done: 3 };
  const cityKey = (name) => "siphoned.bm.city." + name;
  const newId = () => Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);

  let root = null,
    shown = false,
    tab = "find",
    server = Siph.state.server || "west",
    data = null,
    runData = null,
    view = null,
    busy = false,
    lastFetch = 0,
    reloadWanted = false,
    city = null,
    selected = null,
    picked = false,
    typed = null,
    buyTarget = null,
    sortKey = null,
    sortDir = "desc",
    search = "",
    recentOpen = false,
    manualOpen = false,
    undo = null,
    searchEpoch = 0,
    pendingSaves = 0,
    saveChain = Promise.resolve(),
    copyBusy = false,
    shownError = null,
    shownScanError = null,
    pendingFilters = {},
    listSig = null,
    drafts = {},
    statePoll = null,
    resetCityButton = null;
  const collapsed = { buy: false, check: false, done: true, out: true };
  const soldDraft = {},
    soldIds = {};

  /* ---------- Small helpers ---------- */
  const cityName = (cid) =>
    cid === L.BM_CITY ? "Black Market" : data?.market_cities?.find((c) => c.id === cid)?.name || "this city";
  const shopCities = () => (data?.market_cities || []).filter((c) => (data.profile.cities || []).includes(c.id));
  const chip = (tone, text) => html`<span class="${"chip" + (tone ? " chip--" + tone : "")}">${text}</span>`;
  const sourceChip = (source) => {
    const c = L.sourceChip(source);
    return chip(c.tone, c.label);
  };
  // Lists: short number with the exact one on hover.
  const short = (x) => html`<span class="num" title="${money(x)}">${compact(x)}</span>`;
  const toneClass = (tone) => (tone === "good" ? "t-good" : tone === "bad" ? "t-bad" : tone === "warn" ? "t-warn" : "");
  // Never a negative number: profits read "+X", losses "loses X", nothing "0".
  const signed = (x) =>
    x == null
      ? "—"
      : Math.round(x) === 0
        ? html`<span class="num">0</span>`
        : x < 0
          ? html`<span class="t-bad num">loses ${money(-x)}</span>`
          : html`<span class="t-good num">+${money(x)}</span>`;
  function report(err, prefix = "") {
    if (err?.offline) return;
    toast(prefix + (err?.message || String(err)), { tone: "bad" });
  }
  const draft = (id, fallback) => drafts[id + "|" + selected] ?? fallback;
  const dropDraft = (...ids) => ids.forEach((id) => delete drafts[id + "|" + selected]);
  const markInvalid = (input, bad) =>
    bad ? input.setAttribute("aria-invalid", "true") : input.removeAttribute("aria-invalid");

  /* ---------- City you shop in ---------- */
  function currentCity() {
    const allowed = shopCities();
    if (!allowed.length) return (city = null);
    if (allowed.some((c) => c.id === city)) return city;
    let saved = null;
    try {
      saved = localStorage.getItem(cityKey(server));
    } catch (_) {}
    if (allowed.some((c) => c.id === saved)) return (city = saved);
    // Resume the city searched most recently, from any browser.
    let latest = null,
      at = -Infinity;
    for (const c of allowed)
      for (const entry of Object.values(data.searches?.[c.id] || {})) if (entry.at > at) [latest, at] = [c.id, entry.at];
    city = latest || allowed.find((c) => c.id === L.CITY_DEFAULT)?.id || allowed[0].id;
    return city;
  }

  /* ---------- What is on screen ---------- */
  function compute() {
    const cid = currentCity();
    const rec = (cid && data.searches?.[cid]) || {};
    const rows = data.rows || [];
    const list = L.buildList(rows, cid, data.profile, rec);
    const cur = cid ? L.current(list, rec, rows, data.profile, cid) : { entry: null, verdict: null };
    view = { cid, rec, list, cur };
    // A choice you made stays while its item is in the list; otherwise the item being searched,
    // then the best buy, then the first to check.
    if (!(picked && selected && entryOf(selected))) {
      picked = false;
      selected = cur.entry?.itemId || list.groups.buy[0]?.itemId || list.groups.check[0]?.itemId || null;
    }
    return view;
  }
  const entryOf = (itemId) =>
    view?.list.entries.find((e) => e.itemId === itemId) ||
    (view?.cur.entry?.itemId === itemId ? view.cur.entry : null);
  const selectedEntry = () => (selected ? entryOf(selected) : null);

  // The verdict and screen state of one entry.
  function detailFor(entry) {
    const { cid, cur } = view;
    let verdict = null;
    if (cur.entry?.itemId === entry.itemId) verdict = cur.verdict;
    else if (entry.status === "copied")
      verdict = L.autoVerdict(data.rows || [], data.profile, entry.itemId, cid, entry.at);
    if (!verdict && typed && typed.itemId === entry.itemId && typed.cid === cid && typed.server === server)
      verdict = typed;
    const state =
      buyTarget && buyTarget.itemId === entry.itemId && buyTarget.cid === cid
        ? "buying"
        : L.DONE.includes(entry.status)
          ? "done"
          : verdict
            ? verdict.tone === "good"
              ? "good"
              : "bad"
            : entry.status === "copied"
              ? "copied"
              : "new";
    return { verdict, state };
  }

  // Column values of one list entry.
  function columns(entry) {
    const { row, standing: s } = entry;
    const q = s.q;
    const d = L.decision(row, view.cid, data.profile, cityName(view.cid));
    let profit = null,
      over = null;
    if (s.kind === "ready" && s.profit != null) profit = s.profit;
    else if (q?.ask != null && q.fresh && row.max_buy != null && !L.passes(row, q.ask)) over = q.ask - row.max_buy;
    return {
      entry,
      decision: d,
      limit: d.value ?? null,
      via: d.kind === "upgrade-lead" && s.route ? L.level(row, s.route.from_enchant) : null,
      profit,
      over,
    };
  }
  const SORT_VALUE = {
    item: (v) => v.entry.row.name.toLowerCase(),
    pays: (v) => v.entry.row.bm_bid,
    limit: (v) => v.limit,
    seen: (v) => v.entry.standing.q?.ask ?? null,
    profit: (v) => (v.profit != null ? v.profit : v.over != null ? -v.over : null),
    status: (v) => STATUS_RANK[v.entry.group],
  };
  function compareBy(key, dir) {
    const value = SORT_VALUE[key],
      sign = dir === "asc" ? 1 : -1;
    return (a, b) => {
      const x = value(a),
        y = value(b);
      if (x == null || y == null) return x == null && y == null ? 0 : x == null ? 1 : -1;
      const c = typeof x === "string" ? x.localeCompare(y) : x - y;
      return sign * c || (a.entry.itemId < b.entry.itemId ? -1 : 1);
    };
  }

  /* ---------- Server calls: searches (progress per city), saved in order ---------- */
  function saveSearches(body) {
    const sentEpoch = searchEpoch;
    pendingSaves++;
    saveChain = saveChain.then(async () => {
      try {
        const res = await api("/api/bm/searches", body);
        if (data && server === body.server && searchEpoch === sentEpoch) {
          data.searches = res.searches;
          render();
        }
      } catch (err) {
        report(err, "Your progress was not saved: ");
        lastFetch = 0;
      } finally {
        pendingSaves--;
      }
    });
    return saveChain;
  }
  // Apply outcomes locally at once (the list never waits for the network), then save in order.
  function applySearches(cid, entries, undoable = true) {
    data.searches ??= {};
    const rec = (data.searches[cid] ??= {});
    if (undoable)
      undo = {
        server,
        cid,
        selected,
        // Undo restores each item exactly, including when it was copied, so the item being
        // searched (the most recently copied one) comes back too.
        entries: entries
          .map((e) => ({
            item_id: e.item_id,
            quality: rec[e.item_id]?.quality ?? null,
            status: rec[e.item_id]?.status ?? null,
            at: rec[e.item_id]?.at ?? null,
          }))
          .reverse(),
      };
    const now = Date.now() / 1000;
    entries.forEach((e, i) => {
      if (e.status) rec[e.item_id] = { quality: e.quality, status: e.status, at: e.at ?? now + i * 1e-6 };
      else delete rec[e.item_id];
    });
    searchEpoch++;
    return saveSearches({ server, city_id: cid, entries });
  }
  function undoQueue() {
    if (!undo || undo.server !== server || !data) return;
    const { cid, entries } = undo;
    selected = undo.selected;
    picked = true;
    undo = null;
    city = cid;
    typed = null;
    buyTarget = null;
    void applySearches(cid, entries, false);
    render();
    toast("Undone.");
  }
  const copyHint = (row, cid, ok) =>
    (ok ? 'Copied "' + row.name + '". Paste it' : 'Copying was blocked. Type "' + row.name + '"') +
    " into the " +
    cityName(cid) +
    " market, then pick tier " +
    row.tier_enchant +
    " and " +
    row.quality_name +
    " quality.";

  /* ---------- Actions on the item on screen ---------- */
  async function copyName() {
    const entry = selectedEntry();
    if (copyBusy || !entry) return;
    const cid = view.cid;
    copyBusy = true;
    const ok = await copyText(entry.row.name);
    copyBusy = false;
    // Copying again keeps the first copy time, so a price seen since then still counts.
    if (entry.status !== "copied")
      void applySearches(cid, [{ item_id: entry.itemId, quality: entry.row.quality, status: "copied" }]);
    selected = entry.itemId;
    picked = true;
    render(true);
    toast(copyHint(entry.row, cid, ok), { tone: ok ? "info" : "bad" });
  }
  // Close the item on screen (checked or skipped) and copy the next one to check, in one action.
  async function finish(status, { note = null, undoable = false } = {}) {
    const entry = selectedEntry();
    if (copyBusy || !data || !entry) return;
    const cid = view.cid;
    const next = view.list.groups.check.find((e) => e.itemId !== entry.itemId) || null;
    let ok = true;
    if (next) {
      copyBusy = true;
      ok = await copyText(next.row.name);
      copyBusy = false;
    }
    const entries = [{ item_id: entry.itemId, quality: entry.row.quality, status }];
    if (next) entries.push({ item_id: next.itemId, quality: next.row.quality, status: "copied" });
    void applySearches(cid, entries);
    typed = null;
    buyTarget = null;
    if (next) selected = next.itemId;
    picked = true;
    render(true);
    const text = [
      note,
      next ? copyHint(next.row, cid, ok) : "That was the last item to check in " + cityName(cid) + ".",
    ]
      .filter(Boolean)
      .join(" ");
    toast(text, {
      tone: !ok ? "bad" : note ? "good" : "info",
      action: undoable ? { label: "Undo", run: undoQueue } : null,
    });
  }
  function recheck() {
    const entry = selectedEntry();
    if (!entry) return;
    void applySearches(view.cid, [{ item_id: entry.itemId, quality: entry.row.quality, status: null }]);
    typed = null;
    render(true);
  }
  async function saveCheck(row, cid, price, quantity) {
    await api("/api/bm/check", {
      server,
      item_id: row.item_id,
      quality: row.quality,
      city_id: cid,
      side: cid === L.BM_CITY ? "bid" : "ask",
      price,
      quantity: quantity || null,
    });
    lastFetch = 0;
    await load(true);
  }
  // A price typed for the item being searched: judged at once, then saved as your own price,
  // which becomes the item's verdict on the next reload.
  async function checkPrice() {
    const entry = selectedEntry();
    const input = $("bm-check-price");
    if (!entry || !input) return;
    const price = Number(input.value);
    if (!input.value.trim() || !Number.isFinite(price) || price < 1) {
      input.setAttribute("aria-invalid", "true");
      toast("Type the cheapest listing in silver, for example 250000.", { tone: "bad" });
      return;
    }
    const cid = view.cid,
      row = entry.row;
    const v = L.typedVerdict(row, price, cid, data.profile, cityName(cid));
    typed = { itemId: entry.itemId, cid, server, row, price, quantity: 1, route: null, tone: v.tone, text: v.text };
    dropDraft("bm-check-price");
    document.activeElement?.blur?.();
    render(true);
    try {
      if (entry.status !== "copied")
        void applySearches(cid, [{ item_id: entry.itemId, quality: row.quality, status: "copied" }]);
      await saveChain;
      await saveCheck(row, cid, price, null);
    } catch (err) {
      report(err, "The price was not saved: ");
    }
  }
  // "I bought this": quantity and price prefilled from what was just seen.
  function openBuy({ row, price, route = null, quantity = 1 }) {
    const entry = selectedEntry();
    if (!entry || !row) return;
    buyTarget = {
      itemId: entry.itemId,
      row,
      cid: view.cid,
      price: price != null && Number.isFinite(Number(price)) ? Math.round(price) : null,
      route,
      quantity: quantity || 1,
      requestId: newId(),
    };
    dropDraft("bm-buy-qty", "bm-buy-price");
    renderDetail(true);
    $("bm-buy-price")?.focus();
  }
  function buyFromState() {
    const entry = selectedEntry();
    if (!entry) return;
    const { verdict } = detailFor(entry);
    if (verdict?.tone === "good")
      return openBuy({
        row: verdict.row || entry.row,
        price: verdict.price,
        route: verdict.route || null,
        quantity: verdict.quantity || 1,
      });
    const s = entry.standing;
    if (s.via) return openBuy({ row: entry.row, price: s.via.total_cost, route: s.via });
    if (s.plan?.units > 1) return openBuy({ row: entry.row, price: s.plan.avg_price, quantity: s.plan.units });
    openBuy({ row: entry.row, price: s.q?.ask });
  }
  // "I bought the 8.1" from the upgrade line: the lower item's last seen (or highest allowed)
  // price plus the materials.
  function buyRoute() {
    const entry = selectedEntry();
    if (!entry) return;
    const route = L.decision(entry.row, view.cid, data.profile, cityName(view.cid)).upgrade?.route;
    if (route?.materials_cost == null) return;
    openBuy({
      row: entry.row,
      price: (route.source?.ask ?? route.max_source_price) + L.upgradeCost(route),
      route,
    });
  }
  async function saveBuy() {
    if (!buyTarget) return;
    const { row, cid, route, requestId, itemId } = buyTarget;
    const qtyInput = $("bm-buy-qty"),
      priceInput = $("bm-buy-price");
    const quantity = Number(qtyInput.value),
      price = Number(priceInput.value);
    const badQty = !Number.isInteger(quantity) || quantity < 1,
      badPrice = !priceInput.value.trim() || !Number.isFinite(price) || price < 1;
    markInvalid(qtyInput, badQty);
    markInvalid(priceInput, badPrice);
    if (badQty || badPrice) {
      toast("Type how many you bought and the price you paid for each.", { tone: "bad" });
      return;
    }
    const button = $("bm-buy-save");
    button?.setAttribute("aria-busy", "true");
    try {
      await api("/api/bm/run/purchase", {
        server,
        item_id: row.item_id,
        quality: row.quality,
        city_id: cid,
        price,
        quantity,
        request_id: requestId,
        ...(route
          ? { upgraded_from: route.from_enchant, materials_cost: Math.min(price, L.upgradeCost(route) || 0) }
          : {}),
      });
    } catch (err) {
      button?.removeAttribute("aria-busy");
      report(err, "The purchase was not saved: ");
      return;
    }
    buyTarget = null;
    typed = null;
    dropDraft("bm-buy-qty", "bm-buy-price");
    if (data) data.run_unsold = (data.run_unsold || 0) + quantity;
    renderCount();
    document.activeElement?.blur?.();
    const note = "Added to your run: " + row.name + " × " + quantity + ".";
    // The item is done in this city (the server marked it checked): move on.
    if (selected === itemId && cid === view?.cid) await finish("checked", { note });
    else {
      render(true);
      toast(note, { tone: "good" });
    }
    lastFetch = 0;
    await load(true);
  }
  async function saveManual() {
    const entry = selectedEntry();
    if (!entry) return;
    const cityInput = $("bm-manual-city"),
      priceInput = $("bm-manual-price"),
      qtyInput = $("bm-manual-qty");
    const price = Number(priceInput.value),
      qtyText = qtyInput.value.trim(),
      quantity = qtyText ? Number(qtyText) : null;
    const badPrice = !priceInput.value.trim() || !Number.isFinite(price) || price < 1,
      badQty = quantity != null && (!Number.isInteger(quantity) || quantity < 1);
    markInvalid(priceInput, badPrice);
    markInvalid(qtyInput, badQty);
    if (badPrice || badQty) {
      toast("Type the price in silver and, if you know it, how many are listed at that price.", { tone: "bad" });
      return;
    }
    try {
      await saveCheck(entry.row, cityInput.value, price, quantity);
      dropDraft("bm-manual-price", "bm-manual-qty");
      document.activeElement?.blur?.();
      render(true);
      toast("Price saved for " + cityName(cityInput.value) + ".", { tone: "good" });
    } catch (err) {
      report(err, "The price was not saved: ");
    }
  }
  function resetCity() {
    const cid = view?.cid;
    if (!cid || !data) return;
    (data.searches ??= {})[cid] = {};
    if (undo?.cid === cid) undo = null;
    typed = null;
    buyTarget = null;
    searchEpoch++;
    render(true);
    toast("Starting over in " + cityName(cid) + ". Other cities are unchanged.");
    return saveSearches({ server, city_id: cid, reset: true });
  }

  /* ---------- Filters (saved in the server profile; the server applies them too) ---------- */
  async function saveProfile(settings) {
    const sent = server;
    try {
      const res = await api("/api/bm/settings", { server: sent, settings });
      if (sent !== server) return;
      if (data) data.profile = { ...res.profile, ...pendingFilters };
      render();
      lastFetch = 0;
      await load(true);
    } catch (err) {
      report(err, "The filter was not saved: ");
    }
  }
  const flushFilters = debounce(() => {
    const settings = pendingFilters;
    pendingFilters = {};
    if (Object.keys(settings).length) void saveProfile(settings);
  }, 300);
  function setFilter(key, values) {
    const all = L.FILTERS[key][1].map(([v]) => v);
    // No box checked means any value.
    const next = values.length ? all.filter((v) => values.includes(v)) : all;
    data.profile[key] = next;
    pendingFilters[key] = next;
    flushFilters();
    render();
  }
  function resetFilters() {
    flushFilters.cancel();
    pendingFilters = {};
    const settings = {
      ...Object.fromEntries(Object.keys(L.FILTERS).map((key) => [key, L.FILTERS[key][1].map(([v]) => v)])),
      min_profit: 0,
    };
    Object.assign(data.profile, settings);
    Siph.closePopover($("bm-filter-panel"));
    render();
    return saveProfile(settings);
  }
  function filterLabel(key) {
    const [name, options] = L.FILTERS[key];
    if (!L.narrowed(data.profile, key)) return name + ": Any";
    const chosen = L.chosen(data.profile, key);
    return (
      name +
      ": " +
      options
        .filter(([v]) => chosen.includes(v))
        .map(([, label]) => label)
        .join(", ")
    );
  }
  function fillFilterPanel(panel, key) {
    const [name, options] = L.FILTERS[key];
    const narrow = L.narrowed(data.profile, key),
      chosen = L.chosen(data.profile, key);
    panel.dataset.key = key;
    panel.setAttribute("aria-label", name);
    setHTML(
      panel,
      html`<div class="popover__list" role="group" aria-label="${name}">${options.map(
        ([v, label]) =>
          html`<label class="check"><input type="checkbox" value="${v}"${raw(narrow && chosen.includes(v) ? " checked" : "")}><span>${label}</span></label>`,
      )}</div><div class="popover__foot"><span class="tiny muted">None checked means any.</span><button type="button" class="btn btn--ghost btn--sm" data-filter-any>Any</button></div>`,
    );
  }
  function openFilter(button) {
    const panel = $("bm-filter-panel"),
      key = button.dataset.filter;
    let open = false;
    try {
      open = panel.matches(":popover-open");
    } catch (_) {
      open = panel.classList.contains("is-open");
    }
    if (!open || panel.dataset.key !== key) fillFilterPanel(panel, key);
    openPopover(button, panel);
  }
  function readFilterPanel(panel) {
    const key = panel.dataset.key;
    const values = [...panel.querySelectorAll("input[type=checkbox]:checked")].map((input) =>
      key === "item_types" ? input.value : Number(input.value),
    );
    setFilter(key, values);
  }

  /* ---------- Rendering ---------- */
  function render(force = false) {
    if (!data || !root) return;
    compute();
    $("bm-loading").hidden = true;
    renderHead();
    renderFilters();
    renderRecent();
    renderList();
    renderDetail(force);
  }
  function renderCount() {
    const n = Number(data?.run_unsold) || 0;
    const el = $("bm-run-count");
    el.textContent = String(n);
    el.hidden = !n;
  }
  function renderHead() {
    const select = $("bm-city"),
      cid = view.cid;
    setHTML(select, shopCities().map((c) => html`<option value="${c.id}">${c.name}</option>`).join(""));
    if (cid && document.activeElement !== select) select.value = cid;
    select.disabled = !cid;
    renderCount();
  }
  function renderFilters() {
    const p = data.profile;
    const minValue = $("bm-min-value"),
      minProfit = $("bm-min-profit");
    // A custom value saved earlier shows as its own choice.
    setHTML(
      minValue,
      [...new Set([...L.THRESHOLDS, p.min_bm_price])]
        .sort((a, b) => a - b)
        .map((v) => html`<option value="${v}">${compact(v)}</option>`)
        .join(""),
    );
    if (document.activeElement !== minValue) minValue.value = String(p.min_bm_price);
    setHTML(
      minProfit,
      [...new Set([...L.PROFITS, p.min_profit || 0])]
        .sort((a, b) => a - b)
        .map((v) => html`<option value="${v}">${v ? compact(v) : "Any"}</option>`)
        .join(""),
    );
    if (document.activeElement !== minProfit) minProfit.value = String(p.min_profit || 0);
    for (const button of root.querySelectorAll("[data-filter]")) {
      const label = filterLabel(button.dataset.filter);
      if (button.textContent !== label) button.textContent = label;
    }
    $("bm-reset-filters").hidden = !L.activeFilters(p).length;
  }
  function renderRecent() {
    const el = $("bm-recent");
    const groups = data.recent_captures || [];
    el.hidden = !groups.length;
    if (!groups.length) return setHTML(el, "");
    const line = (g, first) => {
      const c = L.captureLine(g, data.profile);
      const action = !c.action
        ? ""
        : c.action.type === "show-from"
          ? html` <button type="button" class="btn btn--ghost btn--sm" data-show-from="${c.action.value}">${c.action.label || (c.action.value ? "Show from " + compact(c.action.value) : "Show all")}</button>`
          : html` <button type="button" class="btn btn--ghost btn--sm" data-reset-filters>${c.action.label || "Reset filters"}</button>`;
      return html`<span class="${first ? "bm-recent__line" : "bm-recent__line bm-recent__more"}">${first ? "Just seen in game, " : ""}${c.text} ${c.status}${action}</span>`;
    };
    const more = groups.length - 1;
    setHTML(
      el,
      html`${line(groups[0], true)}${more
        ? html`<button type="button" class="btn btn--ghost btn--sm" data-recent-more aria-expanded="${String(recentOpen)}">${recentOpen ? "Show less" : "+" + more + " more"}</button>`
        : ""}${recentOpen ? groups.slice(1).map((g) => line(g, false)) : ""}`,
    );
  }
  function rowHTML(v) {
    const { entry } = v;
    const { row } = entry;
    const q = entry.standing.q;
    const sub = [L.spec(row)];
    if (L.wanted(row) > 1) sub.push("wants " + money(L.wanted(row)));
    const chips = [];
    if (entry.status === "copied") chips.push(chip("accent", "Searching"));
    else if (entry.group === "done") chips.push(chip("muted", entry.status === "skipped" ? "Skipped" : "Checked"));
    else if (entry.group === "buy") chips.push(chip("good", "Buy"));
    else if (entry.group === "check") chips.push(chip("", "Check"));
    else chips.push(chip("bad", "Too expensive"));
    if (!row.bm_fresh) chips.push(chip("warn", "Old order"));
    const profit =
      v.profit != null
        ? v.profit < 0
          ? html`<span class="t-bad num" title="${"loses " + money(-v.profit)}">loses ${compact(-v.profit)}</span>`
          : html`<span class="t-good num" title="${"+" + money(v.profit)}">+${compact(v.profit)}</span>`
        : v.over != null
          ? html`<span class="t-bad num" title="${money(v.over) + " over your limit"}">${compact(v.over)} over</span>`
          : html`<span class="muted">—</span>`;
    return html`<tr data-item="${entry.itemId}" data-group="${entry.group}" tabindex="0" aria-selected="false"><td><div class="item">${icon(row.item_id, row.quality, 32)}<div class="item__text"><span class="item__name">${row.name}</span><span class="item__sub">${sub.join(" · ")}</span></div></div></td><td class="num">${short(row.bm_bid)}<span class="sub">${ago(row.bm_age_seconds)}</span></td><td class="num">${v.limit == null ? html`<span class="muted">—</span>` : short(v.limit)}${v.via ? html`<span class="sub">${chip("accent", "via " + v.via)}</span>` : ""}</td><td class="num">${q?.ask != null
      ? html`${short(q.ask)}<span class="sub">${q.fresh ? "" : html`${chip("warn", "Old")} `}${ago(q.age_seconds)}</span>`
      : html`<span class="muted">—</span>`}</td><td class="num">${profit}</td><td><span class="chips">${chips}</span></td></tr>`;
  }
  function groupTitle(group, count) {
    const n = " (" + money(count) + ")";
    return group === "buy"
      ? "Buy now" + n
      : group === "check"
        ? "To check" + n
        : group === "done"
          ? "Done in " + cityName(view.cid) + n
          : "Too expensive" + n;
  }
  function renderList() {
    const { list } = view;
    const table = $("bm-list"),
      body = $("bm-list-body"),
      box = table.closest(".split__list");
    const term = search.trim().toLowerCase();
    const match = (e) => !term || e.row.name.toLowerCase().includes(term);
    setHTML(
      $("bm-list-head"),
      html`<tr>${COLUMNS.map(
        ([key, label, num]) =>
          html`<th scope="col" class="${num ? "num" : ""}" aria-sort="${sortKey === key ? (sortDir === "desc" ? "descending" : "ascending") : "none"}"><button type="button" class="th-sort" data-sort="${key}">${label}</button></th>`,
      )}</tr>`,
    );
    let markup = "",
      shownRows = 0;
    if (sortKey) {
      const rows = list.entries.filter(match).map(columns).sort(compareBy(sortKey, sortDir));
      shownRows = rows.length;
      markup = rows.map(rowHTML).join("");
    } else {
      for (const group of GROUPS) {
        const entries = list.groups[group].filter(match);
        if (!entries.length) continue;
        shownRows += entries.length;
        const open = !collapsed[group];
        // A collapsed group still shows the selected item, so it never vanishes from view.
        const rows = open ? entries : entries.filter((e) => e.itemId === selected);
        markup +=
          html`<tr class="table__group" data-group-head="${group}"><th colspan="6" scope="colgroup"><button type="button" class="table__group-toggle" data-toggle="${group}" aria-expanded="${String(open)}">${groupTitle(group, entries.length)}</button>${group === "done" ? raw("<span data-reset-slot></span>") : ""}</th></tr>` +
          rows.map((e) => rowHTML(columns(e))).join("");
      }
    }
    // Redraw only when the rows changed; keep scroll position and keyboard focus.
    if (markup !== listSig) {
      const focused = document.activeElement?.closest?.("#bm-list tr[data-item]")?.dataset.item;
      const top = box.scrollTop;
      body.innerHTML = markup;
      listSig = markup;
      box.scrollTop = top;
      if (focused) body.querySelector('tr[data-item="' + CSS.escape(focused) + '"]')?.focus({ preventScroll: true });
    }
    const slot = body.querySelector("[data-reset-slot]");
    if (slot && resetCityButton.parentNode !== slot) slot.appendChild(resetCityButton);
    if (!resetCityButton.classList.contains("is-armed")) {
      const label = resetCityButton.querySelector("[data-label]");
      const text = "Reset " + cityName(view.cid);
      if (label.textContent !== text) label.textContent = text;
    }
    for (const tr of body.querySelectorAll("tr[data-item]"))
      tr.setAttribute("aria-selected", String(tr.dataset.item === selected));
    // Nothing left to buy or check: say why, above whatever is done or too expensive.
    const empty = $("bm-empty");
    let emptyMarkup = "";
    if (term && !shownRows)
      emptyMarkup = html`<p class="empty__title">No items match “${search.trim()}”</p><p class="empty__text">Clear the search to see every item.</p>`;
    else if (!term && !list.groups.buy.length && !list.groups.check.length) {
      const e = L.emptyState(view.cid ? cityName(view.cid) : null, data.profile, list, data.rows || [], data.progress);
      emptyMarkup = html`<p class="empty__title">${e.title}</p><p class="empty__text">${e.text}</p>${e.action === "reset-filters" ? raw('<button type="button" class="btn" data-reset-filters>Reset filters</button>') : ""}`;
    }
    setHTML(empty, emptyMarkup);
    empty.hidden = !emptyMarkup;
    table.hidden = !shownRows;
    $("bm-progress").textContent = progressLine();
    renderScanError();
  }
  function progressLine() {
    const p = data.progress || {},
      counts = data.counts || {};
    const parts = ["Public prices: " + money(p.cached_item_ids) + " of " + money(p.catalog_total) + " items"];
    if (p.busy) parts.push("scanning " + money(p.processed) + " of " + money(p.total));
    else if (p.error) parts.push("scanning paused");
    if (counts.bm_with_bid != null) parts.push(money(counts.bm_with_bid) + " Black Market orders");
    return parts.join(" · ");
  }
  // Announce a new scanning problem once; repeating it every poll would hide other messages.
  function renderScanError() {
    const error = data.progress?.error || null;
    if (error && error !== shownScanError) toast("Scanning paused: " + error + " Saved prices are still used.", { tone: "bad" });
    shownScanError = error;
  }

  function renderDetail(force = false) {
    const aside = $("bm-detail");
    // Never rewrite a form you are typing in; the next poll or action redraws it.
    if (!force && document.activeElement?.closest?.("#bm-detail form")) return;
    const entry = selectedEntry();
    if (!entry) {
      aside.removeAttribute("data-item");
      aside.removeAttribute("data-state");
      setHTML(
        aside,
        html`<div class="panel__body"><div class="empty"><p class="empty__title">Pick an item</p><p class="empty__text">Choose an item in the list to see what to pay for it.</p></div></div>`,
      );
      return;
    }
    const { verdict, state } = detailFor(entry);
    aside.dataset.item = entry.itemId;
    aside.dataset.state = state;
    setHTML(aside, detailHTML(entry, verdict, state));
  }
  function actionsHTML(entry, verdict, state) {
    const cid = view.cid,
      row = entry.row;
    if (state === "buying") {
      const t = buyTarget,
        r = t.row;
      const title = t.route
        ? "Bought: " +
          r.name +
          " " +
          L.level(r, t.route.from_enchant) +
          " · " +
          r.quality_name +
          " quality in " +
          cityName(t.cid) +
          ", to upgrade to " +
          r.tier_enchant
        : "Bought: " + r.name + " · " + L.spec(r) + " quality in " + cityName(t.cid);
      return html`<form id="bm-buy-form" class="bm-form" novalidate><p class="bm-form__title">${title}</p><div class="bm-form__fields"><label class="field bm-form__qty"><span class="field__label">How many</span><input id="bm-buy-qty" class="input num" type="number" min="1" step="1" inputmode="numeric" value="${draft("bm-buy-qty", String(t.quantity || 1))}"></label><label class="field bm-form__grow"><span class="field__label">${t.route ? "Paid each, with upgrade materials (silver)" : "Price paid each (silver)"}</span><input id="bm-buy-price" class="input num" type="number" min="1" step="1" inputmode="numeric" value="${draft("bm-buy-price", t.price != null ? String(t.price) : "")}"></label></div><div class="btn-row"><button id="bm-buy-save" type="submit" class="btn btn--primary">Save</button><button id="bm-buy-cancel" type="button" class="btn btn--ghost">Cancel</button></div></form>`;
    }
    if (state === "done") {
      const now = data.now ?? Date.now() / 1000;
      const when = entry.at != null ? " " + ago(now - entry.at) : "";
      return html`<p class="small muted">${(entry.status === "skipped" ? "Skipped in " : "Checked in ") + cityName(cid) + when}</p><div class="btn-row"><button id="bm-recheck" type="button" class="btn">Check again</button></div>`;
    }
    if (state === "good")
      return html`<div class="btn-row"><button id="bm-bought" type="button" class="btn btn--primary">I bought this</button><button id="bm-next" type="button" class="btn">Next item</button></div>`;
    if (state === "bad")
      return html`<div class="btn-row"><button id="bm-next" type="button" class="btn btn--primary">Next item</button></div>`;
    if (state === "copied")
      return html`<p class="small t-2">Open it in the market in Albion; Siphoned reads the listings. Or type the cheapest one:</p><form id="bm-check-form" class="bm-form bm-form--inline" novalidate><label class="field bm-form__grow"><span class="field__label">${"Cheapest " + row.quality_name + " listing (silver)"}</span><input id="bm-check-price" class="input num" type="number" min="1" step="1" inputmode="numeric" placeholder="250000" value="${draft("bm-check-price", "")}"></label><button id="bm-check" type="submit" class="btn btn--primary">Check</button></form><div class="btn-row"><button id="bm-copy" type="button" class="btn btn--ghost">Copy again</button><button id="bm-skip" type="button" class="btn btn--ghost">Skip</button></div>`;
    return html`<div class="btn-row"><button id="bm-copy" type="button" class="btn btn--primary">Copy name</button><button id="bm-skip" type="button" class="btn btn--ghost">Skip</button></div>`;
  }
  function detailHTML(entry, verdict, state) {
    const cid = view.cid,
      name = cityName(cid),
      row = entry.row,
      s = entry.standing,
      q = s.q;
    const d = L.decision(row, cid, data.profile, name);
    const note = L.priceNote(row, q);
    const cheaper = L.cheaperElsewhere(row, cid);
    const facts = html`<dl class="facts"><dt>Black Market pays</dt><dd class="num">${money(row.bm_bid)}${sourceChip(row.bm_source)}${row.bm_fresh ? "" : chip("warn", "Old")}<span class="facts__sub">${ago(row.bm_age_seconds)} · ${row.bm_wanted ? money(row.bm_wanted) + " wanted" : "quantity unknown"}</span></dd><dt>${"Last seen in " + name}</dt><dd class="num">${q?.ask == null
      ? "Not seen yet"
      : html`${money(q.ask)}${sourceChip(q.source)}${q.fresh ? "" : chip("warn", "Old")}`}<span class="facts__sub">${q?.ask == null ? "" : ago(q.age_seconds) + " · "}<span class="${toneClass(note.tone)}">${note.text}</span></span></dd>${cheaper
      ? html`<dt>${"Cheaper in " + cheaper.city}</dt><dd class="num">${money(cheaper.ask)}<span class="facts__sub">${ago(cheaper.age_seconds)}</span></dd>`
      : ""}</dl>`;
    const showVerdict = !!verdict && state !== "done";
    const verdictHTML = html`<p id="bm-verdict" class="callout" role="status"${raw(showVerdict ? ' data-tone="' + (verdict.tone === "good" ? "good" : "bad") + '"' : " hidden")}>${showVerdict ? verdict.text : ""}</p>`;
    const up = d.upgrade;
    const upgrade =
      up && (up.text || up.route || up.missing?.length)
        ? html`<p class="small t-2 bm-upgrade">${up.text || ""}${up.route && state !== "buying" ? html` <button type="button" class="btn btn--ghost btn--sm" data-buy-route>${"I bought the " + up.from}</button>` : ""}${(up.missing || []).map((m) => html` <button type="button" class="btn btn--ghost btn--sm" data-copy="${m}">${"Copy " + m}</button>`)}</p>`
        : "";
    return html`<div class="panel__body bm-detail__head">${icon(row.item_id, row.quality, 64)}<div class="bm-detail__title"><h2 id="bm-detail-title">${row.name}</h2><span class="small t-2">${L.spec(row) + " quality"}</span></div></div><div class="panel__body bm-detail__main"><div id="bm-limit" class="decision"><span class="decision__label">${d.label}</span><span class="decision__value num">${d.value == null ? "—" : money(d.value)}</span>${d.note ? html`<span class="decision__note">${d.note}</span>` : ""}</div>${facts}${verdictHTML}<div id="bm-actions" class="bm-actions">${actionsHTML(entry, verdict, state)}</div>${upgrade}</div>${tablesHTML(entry)}<div class="panel__body"><details id="bm-manual" class="disclosure"${raw(manualOpen ? " open" : "")}><summary>Enter a price by hand</summary>${manualHTML(entry)}</details></div>`;
  }
  function tablesHTML(entry) {
    const cid = view.cid,
      row = entry.row;
    const parts = [];
    if (entry.rows.length > 1)
      parts.push(
        html`<section class="bm-detail__section"><h3 class="section-title">Other qualities</h3><table class="table table--compact"><thead><tr><th scope="col">Quality</th><th scope="col" class="num">Pays</th><th scope="col" class="num">Buy at most</th><th scope="col" class="num">Last seen here</th></tr></thead><tbody>${entry.rows.map((r) => {
          const q = L.quoteIn(r, cid);
          return html`<tr${raw(r === row ? ' aria-current="true"' : "")}><td>${r.quality_name}${r === row ? html` <span class="muted">(shown)</span>` : ""}</td><td class="num">${money(r.bm_bid)}</td><td class="num">${money(r.max_buy)}</td><td class="num">${q?.ask != null ? money(q.ask) : "—"}</td></tr>`;
        })}</tbody></table></section>`,
      );
    const others = (row.city_quotes || []).filter((q) => q.city_id !== cid);
    if (others.length)
      parts.push(
        html`<section class="bm-detail__section"><h3 class="section-title">Other cities</h3><table class="table table--compact"><thead><tr><th scope="col">City</th><th scope="col" class="num">Price</th><th scope="col">Age</th><th scope="col" class="num">Profit</th></tr></thead><tbody>${others.map(
          (q) =>
            html`<tr><td>${q.city}</td><td class="num">${q.ask != null ? money(q.ask) : "—"}</td><td>${q.ask != null ? html`${ago(q.age_seconds)}${q.fresh ? "" : html` ${chip("warn", "Old")}`}` : "Not seen yet"}</td><td class="num">${q.ask == null
              ? "—"
              : L.passes(row, q.ask)
                ? signed(q.net_profit)
                : row.max_buy == null
                  ? html`<span class="t-bad">pays too little</span>`
                  : html`<span class="t-bad">${money(q.ask - row.max_buy) + " over"}</span>`}</td></tr>`,
        )}</tbody></table></section>`,
      );
    if ((row.bm_levels || []).length > 1)
      parts.push(
        html`<section class="bm-detail__section"><h3 class="section-title">Order book</h3><table class="table table--compact"><thead><tr><th scope="col" class="num">Black Market pays</th><th scope="col" class="num">Amount</th></tr></thead><tbody>${row.bm_levels.map(
          (l) => html`<tr><td class="num">${money(l.price)}</td><td class="num">${"× " + money(l.amount)}</td></tr>`,
        )}</tbody></table></section>`,
      );
    return parts.length ? html`<div class="panel__body bm-detail__tables">${parts}</div>` : "";
  }
  const sideLabel = (cid) => (cid === L.BM_CITY ? "Highest Black Market order (silver)" : "Cheapest listing (silver)");
  function manualHTML() {
    const chosen = draft("bm-manual-city", view.cid || L.BM_CITY);
    const options = [{ id: L.BM_CITY, name: "Black Market" }, ...shopCities()];
    return html`<form id="bm-manual-form" class="bm-form" novalidate><p class="small t-2">Your own prices win over public prices for this item, quality and market; a newer one replaces it.</p><div class="bm-form__fields"><label class="field"><span class="field__label">Market</span><select id="bm-manual-city" class="select">${options.map(
      (c) => html`<option value="${c.id}"${raw(c.id === chosen ? " selected" : "")}>${c.name}</option>`,
    )}</select></label><label class="field bm-form__grow"><span class="field__label" data-side-label>${sideLabel(chosen)}</span><input id="bm-manual-price" class="input num" type="number" min="1" step="1" inputmode="numeric" value="${draft("bm-manual-price", "")}"></label><label class="field bm-form__grow"><span class="field__label">How many at that price (optional)</span><input id="bm-manual-qty" class="input num" type="number" min="1" step="1" inputmode="numeric" placeholder="Unknown" value="${draft("bm-manual-qty", "")}"></label></div><div class="btn-row"><button type="submit" class="btn">Save price</button></div></form>`;
  }

  /* ---------- Run: what you bought and what it should sell for ---------- */
  function setTab(name) {
    tab = name === "run" ? "run" : "find";
    $("bm-find").hidden = tab !== "find";
    $("bm-run").hidden = tab !== "run";
    $("bm-tab-find").setAttribute("aria-selected", String(tab === "find"));
    $("bm-tab-run").setAttribute("aria-selected", String(tab === "run"));
    $("bm-tab-find").tabIndex = tab === "find" ? 0 : -1;
    $("bm-tab-run").tabIndex = tab === "run" ? 0 : -1;
    if (tab === "run" && shown) void loadRun();
  }
  async function loadRun() {
    const sent = server;
    try {
      const res = await api("/api/bm/run?server=" + encodeURIComponent(sent));
      if (sent !== server) return;
      runData = res;
      if (data && res.totals) data.run_unsold = res.totals.unsold;
      renderCount();
      renderRun();
    } catch (err) {
      report(err);
    }
  }
  function runRowHTML(e) {
    const now = runData.now ?? Date.now() / 1000;
    const tier = String(e.tier_enchant).split(".")[0];
    const sold = e.sold_at != null;
    const spec = "T" + e.tier_enchant + " · " + e.quality_name;
    const bought = [
      "in " + e.city,
      e.upgraded_from != null ? "as " + tier + "." + e.upgraded_from + " + materials" : null,
      ago(now - e.bought_at),
    ]
      .filter(Boolean)
      .join(" · ");
    const sellFor = sold
      ? html`<span class="muted">—</span>`
      : e.order != null
        ? html`${money(e.order)}<span class="sub">${ago(e.order_age_seconds)} · ${L.sourceChip(e.order_source).label}</span>`
        : html`<span class="muted">No order seen</span>`;
    const profit = sold
      ? html`${signed(e.realized_profit)}<span class="sub">after tax and travel</span>`
      : e.est_profit_per_item != null
        ? html`${signed(e.est_profit_per_item * e.quantity)}<span class="sub">${chip("muted", "Estimate")}</span>`
        : html`<span class="muted">—</span>`;
    const value = soldDraft[e.entry_id] ?? (e.order != null ? String(Math.round(e.order)) : "");
    const action = sold
      ? html`<span class="num">${"Sold for " + money(e.sold_price)}</span><span class="sub">${ago(now - e.sold_at)}</span>`
      : html`<div class="bm-run__actions"><form class="bm-sold" data-sold="${e.entry_id}" novalidate><label class="sr-only" for="${"bm-sold-" + e.entry_id}">Sold for, each (silver)</label><input id="${"bm-sold-" + e.entry_id}" class="input input--sm num bm-sold__input" type="number" min="1" step="1" inputmode="numeric" placeholder="Price each" value="${value}"><button type="submit" class="btn btn--sm">Sold</button></form><button type="button" class="btn btn--ghost btn--sm" data-remove="${e.entry_id}">Remove</button></div>`;
    return html`<tr data-entry="${e.entry_id}"><td><div class="item">${icon(e.item_id, e.quality, 32)}<div class="item__text"><span class="item__name">${e.name}</span><span class="item__sub">${spec}</span></div></div>${e.todo ? html`<p class="small t-warn bm-run__note">${e.todo}</p>` : ""}${e.warning ? html`<p class="small t-bad bm-run__note">${e.warning}</p>` : ""}</td><td class="num">${money(e.buy_price)}${e.quantity > 1 ? " × " + money(e.quantity) : ""}<span class="sub">${bought}</span></td><td class="num">${sellFor}</td><td class="num">${profit}</td><td class="num">${action}</td></tr>`;
  }
  function renderRun() {
    if (!runData || !root) return;
    const t = runData.totals || {};
    const entries = runData.entries || [];
    const stat = (label, value, sub) =>
      html`<div class="stat"><span class="stat__label">${label}</span><span class="stat__value num">${value}</span><span class="stat__sub">${sub}</span></div>`;
    const stats = [
      stat("Items to sell", money(t.unsold), "still to sell"),
      stat("Silver spent", money(t.spent), "this run"),
      stat(
        "Black Market value after tax",
        money(t.expected_value),
        t.unpriced ? money(t.unpriced) + " without a Black Market order yet" : "estimate",
      ),
      stat("Expected profit", signed(t.expected_profit), "estimate"),
    ];
    if (entries.some((e) => e.sold_at != null))
      stats.push(stat("Profit from sales", signed(t.realized), "after tax and travel"));
    setHTML($("bm-run-summary"), stats.join(""));
    // Don't rewrite the table under a price you are typing.
    if (!document.activeElement?.closest?.("#bm-run-table"))
      setHTML(
        $("bm-run-body"),
        entries.length
          ? entries.map(runRowHTML).join("")
          : html`<tr><td colspan="5"><div class="empty"><p class="empty__title">Nothing bought in this run yet</p><p class="empty__text">Use “I bought this” under Find items.</p></div></td></tr>`,
      );
    $("bm-run-note").textContent = entries.length
      ? "Started " +
        ago((runData.now ?? Date.now() / 1000) - runData.started_at) +
        ". Expected values use the current Black Market orders and are estimates."
      : "";
  }
  async function sold(form) {
    const entryId = Number(form.dataset.sold);
    const input = $("bm-sold-" + entryId);
    const price = Number(input?.value);
    if (!input?.value.trim() || !Number.isFinite(price) || price < 1) {
      input?.setAttribute("aria-invalid", "true");
      toast("Type the price each one sold for.", { tone: "bad" });
      return;
    }
    // A retry after a lost reply reuses the id, so the sale is never counted twice.
    soldIds[entryId] ??= newId();
    try {
      await api("/api/bm/run/sold", { server, entry_id: entryId, price, request_id: soldIds[entryId] });
      delete soldDraft[entryId];
      document.activeElement?.blur?.();
      toast("Saved: sold for " + money(price) + " each.", { tone: "good" });
      await refreshRun();
    } catch (err) {
      report(err, "The sale was not saved: ");
    }
  }
  async function refreshRun() {
    await loadRun();
    lastFetch = 0;
    await load(true);
  }
  // Remove takes one click; the message offers Undo, which puts the item back unchanged.
  async function removeEntry(entryId, button) {
    const removedOn = server,
      name = runData?.entries?.find((e) => e.entry_id === entryId)?.name;
    if (button) button.disabled = true;
    try {
      await api("/api/bm/run/remove", { server: removedOn, entry_id: entryId });
      toast((name ? name + " removed" : "Removed") + " from your run.", {
        action: { label: "Undo", run: () => restoreEntry(entryId, removedOn) },
        timeout: 10000,
      });
      if (removedOn === server) await refreshRun();
    } catch (err) {
      if (button?.isConnected) button.disabled = false;
      report(err);
    }
  }
  async function restoreEntry(entryId, removedOn) {
    try {
      await api("/api/bm/run/restore", { server: removedOn, entry_id: entryId });
      toast("Put back in your run.", { tone: "good" });
      if (removedOn === server) await refreshRun();
    } catch (err) {
      report(err, "Undo did not work: ");
    }
  }
  async function finishRun() {
    const res = await api("/api/bm/run/finish", { server });
    undo = null;
    typed = null;
    buyTarget = null;
    if (data) data.searches = {};
    searchEpoch++;
    toast(
      "Run finished. " +
        (res.scan?.started ? "Scanning the Black Market again." : "Scanning starts again within a few minutes.") +
        " Open the Black Market in game so Siphoned sees today's orders.",
      { tone: "good" },
    );
    await refreshRun();
  }

  /* ---------- Data loading ---------- */
  async function load(force = false) {
    if (busy && force) reloadWanted = true;
    if (!shown || busy || (!force && Date.now() - lastFetch < 2800)) return;
    busy = true;
    reloadWanted = false;
    const sent = server,
      epoch = searchEpoch;
    try {
      const fresh = await api("/api/bm/state?server=" + encodeURIComponent(sent));
      // A reply for the previous game server is dropped; the reload below fetches the new one.
      if (server === sent) {
        // Keep local progress made while this request or any queued save was in flight.
        if (data && (epoch !== searchEpoch || pendingSaves > 0)) fresh.searches = data.searches;
        // Filter changes not saved yet stay applied.
        fresh.profile = { ...fresh.profile, ...pendingFilters };
        data = fresh;
        lastFetch = Date.now();
        shownError = null;
        render();
        if (tab === "run") await loadRun();
      }
    } catch (err) {
      // Show a failing reload once, not on every poll.
      if (!err?.offline && err?.message !== shownError) {
        shownError = err?.message;
        report(err);
      }
    } finally {
      busy = false;
    }
    // A settings change or saved price arrived during this request: fetch again with it.
    if (reloadWanted) await load(true);
  }
  function switchServer(name) {
    server = name;
    data = null;
    runData = null;
    view = null;
    selected = null;
    picked = false;
    typed = null;
    buyTarget = null;
    city = null;
    undo = null;
    lastFetch = 0;
    shownError = null;
    shownScanError = null;
    listSig = null;
    drafts = {};
    flushFilters.cancel();
    pendingFilters = {};
    if (!root) return;
    $("bm-loading").hidden = false;
    $("bm-list").hidden = true;
    $("bm-empty").hidden = true;
    $("bm-recent").hidden = true;
    $("bm-list-body").innerHTML = "";
    $("bm-progress").textContent = "";
    setHTML($("bm-detail"), "");
    $("bm-detail").removeAttribute("data-item");
    $("bm-detail").removeAttribute("data-state");
    setHTML($("bm-run-summary"), "");
    setHTML($("bm-run-body"), "");
    $("bm-run-note").textContent = "";
    renderCount();
  }

  /* ---------- Selection ---------- */
  function select(itemId, focus = false) {
    if (!itemId || !data) return;
    if (itemId !== selected) {
      if (typed && typed.itemId !== itemId) typed = null;
      if (buyTarget && buyTarget.itemId !== itemId) buyTarget = null;
    }
    selected = itemId;
    picked = true;
    renderList();
    renderDetail(true);
    if (focus) $("bm-list-body").querySelector('tr[data-item="' + CSS.escape(itemId) + '"]')?.focus();
  }

  /* ---------- Markup and events ---------- */
  function mount(el) {
    root = el;
    root.innerHTML = String(html`<header class="screen__head bm-head">
  <h1>Black Market</h1>
  <div class="seg" id="bm-tabs" role="tablist" aria-label="Black Market views">
    <button type="button" class="seg__tab" role="tab" id="bm-tab-find" aria-selected="true" aria-controls="bm-find">Find items</button>
    <button type="button" class="seg__tab" role="tab" id="bm-tab-run" aria-selected="false" aria-controls="bm-run" tabindex="-1">Run <span id="bm-run-count" class="chip chip--accent num" hidden>0</span></button>
  </div>
  <div class="screen__tools">
    <label class="field field--inline"><span class="field__label">Shop in</span><select id="bm-city" class="select"></select></label>
  </div>
</header>
<div id="bm-find" class="bm-find" role="tabpanel" aria-labelledby="bm-tab-find">
  <div class="bm-filters" role="group" aria-label="Filters">
    <label class="field field--inline"><span class="field__label">Pays at least</span><select id="bm-min-value" class="select"></select></label>
    <label class="field field--inline"><span class="field__label">Min. profit</span><select id="bm-min-profit" class="select"></select></label>
    <button type="button" class="btn" id="bm-filter-tier" data-filter="tiers" aria-expanded="false">Tier: Any</button>
    <button type="button" class="btn" id="bm-filter-enchant" data-filter="enchantments" aria-expanded="false">Enchantment: Any</button>
    <button type="button" class="btn" id="bm-filter-type" data-filter="item_types" aria-expanded="false">Item type: Any</button>
    <button type="button" class="btn" id="bm-filter-quality" data-filter="qualities" aria-expanded="false">Quality: Any</button>
    <button type="button" class="btn btn--ghost" id="bm-reset-filters" data-reset-filters hidden>Reset filters</button>
    <input id="bm-search" class="input bm-filters__search" type="search" placeholder="Find an item" aria-label="Find an item" autocomplete="off">
  </div>
  <div id="bm-filter-panel" class="popover" popover="auto" role="dialog"></div>
  <p id="bm-recent" class="callout callout--info bm-recent" role="status" hidden></p>
  <div class="split bm-split">
    <div class="split__list bm-list-box">
      <div id="bm-loading" class="skeleton bm-loading" aria-label="Loading">${Array.from({ length: 8 }, () => raw('<div class="skeleton__bar"></div>'))}</div>
      <div id="bm-empty" class="empty bm-empty" hidden></div>
      <table id="bm-list" class="table bm-list" hidden>
        <colgroup><col class="bm-col-item"><col class="bm-col-pays"><col class="bm-col-limit"><col class="bm-col-seen"><col class="bm-col-profit"><col class="bm-col-status"></colgroup>
        <thead id="bm-list-head"></thead>
        <tbody id="bm-list-body"></tbody>
      </table>
      <p id="bm-progress" class="tiny muted bm-progress"></p>
    </div>
    <div class="split__detail">
      <aside id="bm-detail" class="panel bm-detail" aria-labelledby="bm-detail-title"></aside>
    </div>
  </div>
</div>
<div id="bm-run" class="bm-run" role="tabpanel" aria-labelledby="bm-tab-run" hidden>
  <div id="bm-run-summary" class="stats"></div>
  <div class="panel bm-run__table">
    <table id="bm-run-table" class="table">
      <colgroup><col class="bm-col-item"><col class="bm-col-bought"><col class="bm-col-sell"><col class="bm-col-profit"><col class="bm-col-action"></colgroup>
      <thead><tr><th scope="col">Item</th><th scope="col" class="num">Bought</th><th scope="col" class="num">Sell for now</th><th scope="col" class="num">Profit</th><th scope="col" class="num">Action</th></tr></thead>
      <tbody id="bm-run-body"></tbody>
    </table>
  </div>
  <p id="bm-run-note" class="small muted"></p>
  <div class="bm-run__finish">
    <button type="button" id="bm-finish" class="btn btn--danger"><span data-label>Finish run and rescan</span></button>
    <p class="small t-2">Closes this run once something is sold (unsold items move to the next one), forgets what you checked in every city and scans the Black Market again.</p>
  </div>
</div>`);

    resetCityButton = document.createElement("button");
    resetCityButton.type = "button";
    resetCityButton.id = "bm-reset-city";
    resetCityButton.className = "btn btn--ghost btn--sm";
    resetCityButton.innerHTML = '<span data-label>Reset</span>';
    armTwoStep(resetCityButton, { armedLabel: "Click again to reset", run: resetCity });
    armTwoStep($("bm-finish"), { armedLabel: "Click again to finish", run: finishRun });

    // Tabs change the address; the shell then calls show(sub).
    $("bm-tab-find").addEventListener("click", () => {
      setTab("find");
      if (location.hash !== "#/black-market") location.hash = "#/black-market";
    });
    $("bm-tab-run").addEventListener("click", () => {
      setTab("run");
      if (location.hash !== "#/black-market/run") location.hash = "#/black-market/run";
    });
    $("bm-tabs").addEventListener("keydown", (event) => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      event.preventDefault();
      const to = tab === "find" ? $("bm-tab-run") : $("bm-tab-find");
      to.click();
      to.focus();
    });

    $("bm-city").addEventListener("change", (event) => {
      city = event.target.value;
      try {
        localStorage.setItem(cityKey(server), city);
      } catch (_) {}
      selected = null;
      picked = false;
      typed = null;
      buyTarget = null;
      render(true);
    });
    $("bm-min-value").addEventListener("change", (event) => {
      const value = Number(event.target.value);
      data.profile.min_bm_price = value;
      void saveProfile({ min_bm_price: value });
    });
    $("bm-min-profit").addEventListener("change", (event) => {
      const value = Number(event.target.value);
      data.profile.min_profit = value;
      render();
      void saveProfile({ min_profit: value });
    });
    $("bm-search").addEventListener("input", (event) => {
      search = event.target.value;
      if (data && view) renderList();
    });

    const panel = $("bm-filter-panel");
    panel.addEventListener("change", (event) => {
      if (event.target.matches("input[type=checkbox]") && data) readFilterPanel(panel);
    });
    panel.addEventListener("click", (event) => {
      if (!event.target.closest("[data-filter-any]") || !data) return;
      for (const input of panel.querySelectorAll("input[type=checkbox]")) input.checked = false;
      readFilterPanel(panel);
    });

    const body = $("bm-list-body");
    body.addEventListener("keydown", (event) => {
      const tr = event.target.closest?.("tr[data-item]");
      if (!tr || event.target !== tr) return;
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        select(tr.dataset.item, true);
      } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const rows = [...body.querySelectorAll("tr[data-item]")];
        const to = rows[rows.indexOf(tr) + (event.key === "ArrowDown" ? 1 : -1)];
        if (to) select(to.dataset.item, true);
      }
    });

    const detail = $("bm-detail");
    detail.addEventListener("input", (event) => {
      const id = event.target.id;
      if (!id || !selected) return;
      drafts[id + "|" + selected] = event.target.value;
      event.target.removeAttribute("aria-invalid");
    });
    detail.addEventListener("change", (event) => {
      if (event.target.id !== "bm-manual-city") return;
      drafts["bm-manual-city|" + selected] = event.target.value;
      const label = event.target.closest("form")?.querySelector("[data-side-label]");
      if (label) label.textContent = sideLabel(event.target.value);
    });
    detail.addEventListener("toggle", (event) => {
      if (event.target.id === "bm-manual") manualOpen = event.target.open;
    }, true);

    $("bm-run-body").addEventListener("input", (event) => {
      const form = event.target.closest?.("form[data-sold]");
      if (form) {
        soldDraft[form.dataset.sold] = event.target.value;
        event.target.removeAttribute("aria-invalid");
      }
    });

    root.addEventListener("submit", (event) => {
      const form = event.target;
      if (form.id === "bm-check-form") {
        event.preventDefault();
        void checkPrice();
      } else if (form.id === "bm-buy-form") {
        event.preventDefault();
        void saveBuy();
      } else if (form.id === "bm-manual-form") {
        event.preventDefault();
        void saveManual();
      } else if (form.dataset.sold) {
        event.preventDefault();
        void sold(form);
      }
    });

    root.addEventListener("click", (event) => {
      if (!data) return;
      const target = event.target;
      const button = target.closest("button");
      if (button) {
        const id = button.id;
        if (button.dataset.filter) return openFilter(button);
        if (id === "bm-copy") return void copyName();
        if (id === "bm-skip") return void finish("skipped", { undoable: true });
        if (id === "bm-next") return void finish("checked", { undoable: true });
        if (id === "bm-bought") return buyFromState();
        if (id === "bm-recheck") return recheck();
        if (id === "bm-buy-cancel") {
          buyTarget = null;
          return renderDetail(true);
        }
        if (button.hasAttribute("data-buy-route")) return buyRoute();
        if (button.dataset.copy !== undefined) {
          const name = button.dataset.copy;
          return void copyText(name).then((ok) =>
            toast(ok ? 'Copied "' + name + '".' : 'Copying was blocked. Type "' + name + '" in the market.', {
              tone: ok ? "info" : "bad",
            }),
          );
        }
        if (button.hasAttribute("data-reset-filters")) return void resetFilters();
        if (button.dataset.showFrom !== undefined) {
          const value = Number(button.dataset.showFrom);
          data.profile.min_bm_price = value;
          render();
          return void saveProfile({ min_bm_price: value });
        }
        if (button.hasAttribute("data-recent-more")) {
          recentOpen = !recentOpen;
          return renderRecent();
        }
        if (button.dataset.remove) return void removeEntry(Number(button.dataset.remove), button);
        if (button.dataset.sort) {
          const key = button.dataset.sort;
          // Descending, then ascending, then back to the recommended order.
          if (sortKey !== key) [sortKey, sortDir] = [key, "desc"];
          else if (sortDir === "desc") sortDir = "asc";
          else sortKey = null;
          return renderList();
        }
        if (button.dataset.toggle) {
          collapsed[button.dataset.toggle] = !collapsed[button.dataset.toggle];
          return renderList();
        }
        return;
      }
      const tr = target.closest("#bm-list-body tr[data-item]");
      if (tr) select(tr.dataset.item);
    });

    statePoll = poll(() => load(), 4000);
  }

  Siph.screens["black-market"] = {
    mount,
    show(sub) {
      const first = !shown;
      shown = true;
      if (Siph.state.server && Siph.state.server !== server) switchServer(Siph.state.server);
      setTab(sub === "run" ? "run" : "find");
      // Switching tabs keeps polling; a new visit loads at once.
      if (first) {
        lastFetch = 0;
        statePoll.start();
      }
    },
    hide() {
      shown = false;
      statePoll.stop();
      Siph.closePopover($("bm-filter-panel"));
    },
    sync(name) {
      if (!name || name === server) return;
      switchServer(name);
      if (shown) void load(true);
    },
  };
})();
