/* Records screen: finished Black Market runs and sale mails from the game. */
(() => {
  "use strict";
  const { $, api, html, raw, setHTML, toast, icon, on, emit, poll, openPopover, closePopover, state, SERVER_NAMES } = Siph;
  const PAGE = 100;
  const HASH = { runs: "#/records", mails: "#/records/mails" };
  const NATIVE_POPOVER = "togglePopover" in HTMLElement.prototype;

  let root = null,
    tab = "runs",
    shown = false,
    skew = 0, // server clock minus this clock, from /api/app
    runs = null,
    runsSerial = 0,
    mails = null,
    mailsSerial = 0,
    pages = 1,
    lastError = "";
  const busy = new Set(); // sale mail ids being marked as counted
  const task = poll(refresh, 15000);

  on("app", (app) => {
    const time = Number(app?.connection?.server_time);
    if (Number.isFinite(time)) skew = time - Date.now() / 1000;
  });
  const serverNow = () => Date.now() / 1000 + skew;

  /* ---------- Small formatters ---------- */
  const finite = (x) => x != null && x !== "" && Number.isFinite(Number(x));
  const dash = html`<span class="t-3">—</span>`;
  // Non-negative silver for lists: short value, exact value on hover.
  const short = (x) => (finite(x) ? html`<span class="num" title="${Fmt.money(x)}">${Fmt.compact(x)}</span>` : dash);
  // Profit without a minus sign: "+1.2M" in good color, "loses 1.2M" in bad color.
  function signed(x, exact = false) {
    if (!finite(x)) return dash;
    const value = Number(x),
      size = Math.abs(value),
      full = Fmt.money(size),
      text = exact ? full : Fmt.compact(size);
    if (Math.round(value) === 0) return html`<span class="num">0</span>`;
    return value > 0
      ? html`<span class="num t-good" title="+${full}">+${text}</span>`
      : html`<span class="num t-bad" title="loses ${full}">loses ${text}</span>`;
  }
  const date = (t, options) => (finite(t) ? new Date(Number(t) * 1000).toLocaleString(undefined, options) : "—");
  const fullDate = (t) => date(t, { dateStyle: "medium", timeStyle: "short" });
  const shortDate = (t) => date(t, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  const since = (now, t) => (finite(t) ? Fmt.ago(now - Number(t)) : "time unknown");

  // setHTML redraws only when the markup changed; lists of parts are joined first.
  const put = (el, content) => setHTML(el, Array.isArray(content) ? html`${content}` : content);
  const stat = (label, value, sub) =>
    html`<div class="stat"><span class="stat__label">${label}</span><span class="stat__value">${value}</span>${
      sub ? html`<span class="stat__sub">${sub}</span>` : ""
    }</div>`;
  const loading = html`<div class="skeleton" aria-label="Loading">${Array.from({ length: 5 }, () => raw('<span class="skeleton__bar"></span>'))}</div>`;
  const empty = (title, text, action) =>
    html`<div class="panel__body"><div class="empty"><p class="empty__title">${title}</p><p class="empty__text">${text}</p>${action || ""}</div></div>`;

  /* ---------- Markup ---------- */
  function mount(el) {
    root = el;
    root.innerHTML = String(html`
      <header class="screen__head">
        <h1>Records</h1>
        <div class="seg" role="tablist" aria-label="Records" id="rec-tabs">
          <button type="button" class="seg__tab" role="tab" id="rec-tab-runs" aria-controls="rec-pane-runs" aria-selected="true">Black Market runs</button>
          <button type="button" class="seg__tab" role="tab" id="rec-tab-mails" aria-controls="rec-pane-mails" aria-selected="false" tabindex="-1">Sale mails <span class="chip chip--accent num" id="rec-mails-count" hidden></span></button>
        </div>
        <div class="screen__tools">
          <button type="button" class="btn" id="rec-download" aria-expanded="false">Download</button>
          <div id="rec-download-menu" popover="auto" hidden>
            <div class="menu" role="menu" aria-label="Download">
              <a role="menuitem" href="/api/trades/export" download>Sale mails</a>
              <a role="menuitem" href="/api/arb/export" download>Energy records</a>
              <a role="menuitem" id="rec-download-leather" href="/api/refining/export" download>Leather profile</a>
            </div>
          </div>
        </div>
      </header>
      <div class="rec-pane" id="rec-pane-runs" role="tabpanel" aria-labelledby="rec-tab-runs">
        <div class="stats" id="rec-runs-stats"></div>
        <section class="panel">
          <div class="panel__head"><h2>Finished runs</h2></div>
          <div class="rec-table" id="rec-runs-body"></div>
        </section>
      </div>
      <div class="rec-pane" id="rec-pane-mails" role="tabpanel" aria-labelledby="rec-tab-mails" hidden>
        <div class="stats" id="rec-mails-stats"></div>
        <section class="panel">
          <div class="panel__head"><h2>Sale mails</h2><span class="small t-3 num" id="rec-mails-shown"></span></div>
          <div class="rec-table" id="rec-mails-body"></div>
          <div class="panel__body" id="rec-mails-foot" hidden><button type="button" class="btn" id="rec-more">Load more</button></div>
        </section>
      </div>`);
    // With native popovers the popover attribute hides the menu; the fallback in core.js keeps it hidden itself.
    if (NATIVE_POPOVER) $("rec-download-menu").hidden = false;
    root.addEventListener("click", onClick);
    $("rec-tabs").addEventListener("keydown", onTabKey);
    renderRuns();
    renderMails();
  }

  /* ---------- Tabs, menu and buttons ---------- */
  function setTab(name) {
    tab = name;
    for (const key of ["runs", "mails"]) {
      const button = $("rec-tab-" + key),
        active = key === name;
      button.setAttribute("aria-selected", String(active));
      button.tabIndex = active ? 0 : -1;
      $("rec-pane-" + key).hidden = !active;
    }
  }
  // Tabs change the hash; the shell then calls show(sub).
  function go(name) {
    if (location.hash !== HASH[name]) location.hash = HASH[name];
    else setTab(name);
  }
  function onTabKey(event) {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === "Home" ? "runs" : event.key === "End" ? "mails" : tab === "runs" ? "mails" : "runs";
    go(next);
    $("rec-tab-" + next).focus();
  }
  function onClick(event) {
    const target = event.target.closest("button, a");
    if (!target || !root.contains(target)) return;
    if (target.id === "rec-tab-runs" || target.id === "rec-tab-mails") go(target.id === "rec-tab-mails" ? "mails" : "runs");
    else if (target.id === "rec-download") openPopover(target, $("rec-download-menu"));
    else if (target.closest("#rec-download-menu")) closePopover($("rec-download-menu")); // the link still downloads
    else if (target.id === "rec-more") loadMore(target);
    else if (target.dataset.count) count(target.dataset.count);
  }
  function updateLeatherLink() {
    $("rec-download-leather").href = "/api/refining/export?server=" + encodeURIComponent(state.server);
  }

  /* ---------- Loading ---------- */
  function report(err) {
    if (err?.offline) return;
    const message = err?.message || String(err);
    if (message !== lastError) toast(message, { tone: "bad" });
    lastError = message;
  }
  async function refresh() {
    try {
      await Promise.all([loadRuns(), loadMails()]);
      lastError = "";
    } catch (err) {
      report(err);
    }
  }
  async function loadRuns() {
    const server = state.server,
      serial = ++runsSerial;
    const data = await api("/api/bm/run?server=" + encodeURIComponent(server));
    if (serial !== runsSerial || server !== state.server) return;
    runs = data;
    renderRuns();
  }
  // Loads every page shown so far (100 mails each), so new mails and status changes appear on every poll.
  async function loadMails() {
    const serial = ++mailsSerial,
      count = pages,
      trades = [],
      seen = new Set();
    let data = null;
    for (let page = 0; page < count; page++) {
      data = await api("/api/trades?limit=" + PAGE + "&offset=" + page * PAGE);
      for (const trade of data.trades || []) {
        if (seen.has(trade.id)) continue;
        seen.add(trade.id);
        trades.push(trade);
      }
      if ((page + 1) * PAGE >= (Number(data.total) || 0)) break;
    }
    if (serial !== mailsSerial) return;
    mails = { ...data, trades };
    emit("pending-mails", Number(data.stats?.pending_count) || 0);
    renderMails();
  }
  async function loadMore(button) {
    button.setAttribute("aria-busy", "true");
    button.disabled = true;
    pages += 1;
    try {
      await loadMails();
    } catch (err) {
      pages -= 1;
      report(err);
    } finally {
      button.removeAttribute("aria-busy");
      button.disabled = false;
    }
  }
  async function count(id) {
    if (busy.has(id)) return;
    busy.add(id);
    renderMails();
    try {
      await api("/api/trades/review", { id: Number(id), action: "record_only" });
      toast("Marked as counted.", { tone: "good" });
    } catch (err) {
      if (!err?.offline) toast(err?.message || String(err), { tone: "bad" });
    } finally {
      busy.delete(id);
      renderMails();
    }
    try {
      await loadMails();
    } catch (err) {
      report(err);
    }
  }

  /* ---------- Black Market runs ---------- */
  function renderRuns() {
    if (!root) return;
    const statsEl = $("rec-runs-stats"),
      body = $("rec-runs-body");
    if (!runs) {
      put(statsEl, [stat("Profit from finished runs", "—"), stat("Items to sell", "—"), stat("Expected profit", "—")]);
      put(body, loading);
      return;
    }
    const past = runs.past_runs || [],
      totals = runs.totals || {},
      entries = runs.entries || [],
      now = finite(runs.now) ? Number(runs.now) : serverNow();
    const realized = past.reduce((sum, run) => sum + (Number(run.realized) || 0), 0);
    const unsold = Number(totals.unsold) || 0,
      unpriced = Number(totals.unpriced) || 0;
    // Server keeps the last 10 finished runs.
    const pastSub = !past.length ? "No finished runs yet" : past.length >= 10 ? "Your last 10 runs" : "From " + Fmt.plural(past.length, "run");
    const estimate = entries.some((entry) => entry.sold_at == null && entry.order_source === "public");
    const expectedSub = [
      estimate ? html`<span class="chip chip--muted">Estimate</span> ` : "",
      unpriced ? "No Black Market order seen for " + Fmt.plural(unpriced, "item") : "",
    ].filter(Boolean);
    put(statsEl, [
      stat("Profit from finished runs", signed(realized, true), pastSub),
      stat(
        "Items to sell",
        html`<span class="num">${Fmt.money(unsold)}</span>`,
        html`<a href="#/black-market/run">Open the current run</a>`,
      ),
      stat(
        "Expected profit",
        unsold ? signed(totals.expected_profit, true) : dash,
        unsold ? (expectedSub.length ? expectedSub : null) : "Nothing to sell right now",
      ),
    ]);
    if (!past.length) {
      put(body, empty("No finished runs yet", "When you finish a run on the Black Market screen, its profit is saved here."));
      return;
    }
    put(
      body,
      html`<table class="table" id="rec-runs">
        <thead><tr><th scope="col">Finished on</th><th scope="col" class="num">Items</th><th scope="col" class="num">Silver spent</th><th scope="col" class="num">Profit</th></tr></thead>
        <tbody>${past.map(
          (run) => html`<tr data-run="${run.id}">
            <td><span class="num" title="${fullDate(run.ended_at)}">${shortDate(run.ended_at)}</span><span class="sub">${since(now, run.ended_at)}</span></td>
            <td class="num">${Fmt.money(run.quantity)}</td>
            <td class="num">${short(run.spent)}</td>
            <td class="num">${signed(run.realized)}</td>
          </tr>`,
        )}</tbody>
      </table>`,
    );
  }

  /* ---------- Sale mails ---------- */
  function mailStatus(trade) {
    if (trade.conflict) return { tone: "bad", label: "Conflict", title: trade.warning || "This mail arrived twice with different contents." };
    if (trade.type === "expiry" || trade.status === "informational")
      return { tone: "muted", label: "Expired", title: "A listing that expired. It is not a sale." };
    if (trade.status === "pending") return { tone: "accent", label: "New", title: "Not counted yet." };
    if (trade.status === "recorded" || trade.status === "applied") return { tone: "muted", label: "Counted", title: "" };
    return { tone: "muted", label: "Seen", title: "" };
  }
  function mailRow(trade, now) {
    const id = String(trade.id);
    let itemId = String(trade.item_id || "");
    const enchant = Number(trade.enchantment) || 0;
    if (enchant > 0 && itemId && !itemId.includes("@")) itemId += "@" + enchant;
    const name = trade.item_name || trade.item_id || "Unknown item";
    const otherServer = trade.server && trade.server !== state.server ? SERVER_NAMES[trade.server] || trade.server : null;
    const status = mailStatus(trade);
    const canCount = trade.type === "sale" && trade.status === "pending" && !trade.conflict;
    const working = busy.has(id);
    return html`<tr data-mail="${id}">
      <td><span class="num" title="${fullDate(trade.observed_at)}">${since(now, trade.observed_at)}</span></td>
      <td><div class="item rec-item">${itemId ? icon(itemId, trade.quality, 32) : ""}<div class="item__text"><span class="item__name" title="${name}">${name}</span>${
        otherServer ? html`<span class="item__sub">${otherServer}</span>` : ""
      }</div></div></td>
      <td class="num">${Fmt.money(trade.quantity)}</td>
      <td class="num">${short(trade.unit_price)}</td>
      <td class="num">${trade.type === "sale" ? short(trade.estimated_net) : dash}</td>
      <td>${trade.city || trade.city_id || "—"}</td>
      <td><div class="rec-status"><span class="chip chip--${status.tone}"${status.title ? raw(' title="' + Siph.esc(status.title) + '"') : ""}>${status.label}</span>${
        canCount
          ? html`<button type="button" class="btn btn--sm" data-count="${id}"${working ? raw(' aria-busy="true" disabled') : ""}>Mark as counted</button>`
          : ""
      }</div></td>
    </tr>`;
  }
  function renderMails() {
    if (!root) return;
    const statsEl = $("rec-mails-stats"),
      body = $("rec-mails-body"),
      chip = $("rec-mails-count");
    if (!mails) {
      put(statsEl, [stat("Sales seen", "—"), stat("Total after tax", "—"), stat("New", "—")]);
      put(body, loading);
      $("rec-mails-foot").hidden = true;
      $("rec-mails-shown").textContent = "";
      return;
    }
    const stats = mails.stats || {},
      trades = mails.trades || [],
      total = Number(mails.total) || 0,
      pending = Number(stats.pending_count) || 0,
      now = serverNow();
    chip.textContent = Fmt.money(pending);
    chip.hidden = !(pending > 0);
    chip.title = pending > 0 ? Fmt.plural(pending, "new sale mail") : "";
    put(statsEl, [
      stat(
        "Sales seen",
        html`<span class="num">${Fmt.money(stats.sales_count || 0)}</span>`,
        finite(mails.last_private_ingest) ? "Last sale mail " + since(now, mails.last_private_ingest) : "No sale mail yet",
      ),
      stat("Total after tax", html`<span class="num">${Fmt.money(stats.estimated_net_sales || 0)}</span>`, "Price × quantity minus sales tax"),
      stat("New", html`<span class="num">${Fmt.money(pending)}</span>`, pending ? "Not counted yet" : "All counted"),
    ]);
    $("rec-mails-shown").textContent = total > trades.length ? "Showing " + Fmt.money(trades.length) + " of " + Fmt.money(total) : "";
    $("rec-mails-foot").hidden = !(trades.length < total);
    if (mails.mode === "demo") {
      put(body, empty("No sale mails in demo mode", mails.note || "Sale mails are saved only with live game data."));
      return;
    }
    if (!trades.length) {
      put(
        body,
        empty(
          "No sale mails yet",
          "Open a sold-item mail in Albion while game data is on, and it shows here.",
          html`<a class="btn" href="#/settings/data-client">Game data settings</a>`,
        ),
      );
      return;
    }
    put(
      body,
      html`<table class="table" id="rec-mails">
        <thead><tr>
          <th scope="col">When</th><th scope="col">Item</th><th scope="col" class="num">Quantity</th><th scope="col" class="num">Price each</th>
          <th scope="col" class="num">Total after tax</th><th scope="col">City</th><th scope="col">Status</th>
        </tr></thead>
        <tbody>${trades.map((trade) => mailRow(trade, now))}</tbody>
      </table>`,
    );
  }

  /* ---------- Screen ---------- */
  Siph.screens.records = {
    mount,
    show(sub) {
      shown = true;
      setTab(sub === "mails" ? "mails" : "runs");
      updateLeatherLink();
      task.start();
    },
    hide() {
      shown = false;
      task.stop();
      closePopover($("rec-download-menu"));
    },
    sync() {
      runs = null;
      runsSerial++;
      updateLeatherLink();
      renderRuns();
      renderMails(); // the server name beside each mail depends on the current server
      if (shown) task.run();
    },
  };
})();
