/* Black Market decision rules: which items to look for, what to pay at most, and what a price
   seen in game means. Pure functions on the /api/bm/state reply; no DOM. Every text follows the
   copy rules and never contains a negative number: losses read "loses X" or "X over your limit". */
(() => {
  "use strict";
  const Fmt = window.Fmt;
  const money = Fmt.money;
  const short = Fmt.compact;

  const BM_CITY = "3003";
  const CITY_DEFAULT = "3005";
  // An item leaves a city's list once it is checked or skipped; "copied" marks the item being searched.
  const DONE = ["checked", "skipped"];
  const PROFITS = [0, 100000, 500000, 1000000, 5000000];
  const THRESHOLDS = [100000, 1000000, 5000000, 10000000];

  /* ---------- Filters (saved in the server profile; the server applies them too) ---------- */
  const FILTERS = {
    tiers: ["Tier", [4, 5, 6, 7, 8].map((v) => [v, "T" + v])],
    enchantments: ["Enchantment", [0, 1, 2, 3, 4].map((v) => [v, "." + v])],
    item_types: [
      "Item type",
      [
        ["weapon", "Weapons"],
        ["offhand", "Off-hands"],
        ["head", "Helmets"],
        ["armor", "Armor"],
        ["shoes", "Shoes"],
        ["bag", "Bags"],
        ["cape", "Capes"],
      ],
    ],
    qualities: [
      "Quality",
      ["Normal", "Good", "Outstanding", "Excellent", "Masterpiece"].map((name, i) => [i + 1, name]),
    ],
  };
  const ROW_FIELD = { tiers: "tier", enchantments: "enchant", item_types: "item_type", qualities: "quality" };
  const FILTER_WORDS = { tiers: "tier", enchantments: "enchantment", item_types: "item type", qualities: "quality" };
  const allValues = (key) => FILTERS[key][1].map(([v]) => v);
  // A missing list (older replies) means everything is allowed.
  const chosen = (profile, key) => profile?.[key] || allValues(key);
  const narrowed = (profile, key) => chosen(profile, key).length < allValues(key).length;
  const allowed = (row, profile) =>
    Object.keys(FILTERS).every(
      (key) => row[ROW_FIELD[key]] === undefined || chosen(profile, key).includes(row[ROW_FIELD[key]]),
    );
  // Short words for the active filters: "Tier T7, T8", "profit at least 1M".
  function activeFilters(profile) {
    const parts = Object.keys(FILTERS)
      .filter((key) => narrowed(profile, key))
      .map(
        (key) =>
          FILTERS[key][0] +
          " " +
          FILTERS[key][1]
            .filter(([v]) => chosen(profile, key).includes(v))
            .map(([, label]) => label)
            .join(", "),
      );
    if (profile?.min_profit > 0) parts.push("profit at least " + short(profile.min_profit));
    return parts;
  }

  /* ---------- Prices and limits ---------- */
  const quoteIn = (row, cityId) => row.city_quotes?.find((q) => q.city_id === cityId) || null;
  const orderValue = (row) => row.bm_order_value ?? row.bm_bid;
  const wanted = (row) => row.bm_wanted || 1;
  const passes = (row, price) => row.max_buy != null && price <= row.max_buy;
  // Mirrors unit_profit in black_market.py, for the instant verdict on a typed price.
  const profitAt = (row, price, profile) =>
    row.bm_bid * (1 - profile.tax_rate - profile.buffer) - price - profile.transport_per_item;
  // A profit in words that never shows a minus sign.
  const gain = (x) => (x < 0 ? "loses " + money(-x) : "about " + money(x) + " profit");
  const overLimit = (row, price) =>
    row.max_buy == null
      ? "the Black Market pays too little after your limits"
      : money(price - row.max_buy) + " more than your limit";
  const level = (row, enchant) => row.tier + "." + enchant;
  const spec = (row) => "T" + row.tier_enchant + " · " + row.quality_name;
  const an = (word) => (/^8/.test(word) ? "an" : "a"); // "an 8.1", "a 7.1"
  const countOf = (name, count) => money(count) + " " + name + (count === 1 ? "" : "s");
  // "384 Elder's Souls" or "384 Elder's Runes and 384 Elder's Souls".
  const materialWords = (route) => route.materials.map((m) => countOf(m.name, m.count)).join(" and ");
  const upgradeCost = (route) => route.materials_cost + route.fee;
  function sourceChip(source) {
    if (source === "local") return { label: "Game", tone: "accent" };
    if (source === "checked manually") return { label: "Typed", tone: "accent" };
    return { label: "Public", tone: "muted" };
  }
  const confirmBm = (row) =>
    row.bm_fresh
      ? " Confirm the Black Market order before you travel."
      : " The Black Market price is " + Fmt.duration(row.bm_age_seconds) + " old, so confirm it first.";

  // What the newest prices in this city say: buying the item directly (max_buy from the server is
  // the highest price that still passes your limits) or, from the server's `upgrade` route, buying a
  // lower enchantment and upgrading it. "ready" carries the better way and its profit.
  // `plan` (server) is how many to buy here at once: the Black Market order book walked against
  // this city's listings. One unit when either side's quantity is unknown.
  function standing(row, cityId, profile) {
    const q = quoteIn(row, cityId);
    const route = q?.upgrade || null;
    if (
      (row.max_buy == null && row.volume_limit == null) ||
      orderValue(row) < profile.min_bm_price ||
      !allowed(row, profile)
    )
      return { kind: "never", q, route };
    const plan = q?.plan || null;
    const buysHere = q?.ask != null && q.fresh && (plan ? plan.passes : q.ask <= row.max_buy);
    const direct = buysHere && row.bm_fresh;
    const directProfit = plan ? plan.total_profit : q?.net_profit;
    const viaRoute = !!route?.passes && row.bm_fresh && (!direct || route.profit > directProfit);
    if (direct || viaRoute)
      return {
        kind: "ready",
        q,
        route,
        plan: viaRoute ? null : plan,
        units: viaRoute ? 1 : plan?.units || 1,
        via: viaRoute ? route : null,
        profit: viaRoute ? route.profit : directProfit,
      };
    // A recent direct price that fails only rules the item out when no upgrade could still pass.
    if (q?.ask != null && q.fresh && !buysHere && !route?.possible) return { kind: "too-expensive", q, route };
    return { kind: "check", q, route, plan };
  }

  /* ---------- The list: one entry per item, in four groups ---------- */
  const rank = (a, b) => a[0] - b[0] || a[1] - b[1];
  const rankKey = (row) => [row.bm_fresh ? 0 : 1, -orderValue(row)];
  const byItemId = (a, b) => (a.itemId < b.itemId ? -1 : a.itemId > b.itemId ? 1 : 0);
  const groupOf = (status, kind) =>
    DONE.includes(status) ? "done" : kind === "ready" ? "buy" : kind === "check" ? "check" : "out";
  function makeEntry(row, rows, cityId, profile, rec, s = standing(row, cityId, profile)) {
    const status = rec?.[row.item_id]?.status ?? null;
    return {
      itemId: row.item_id,
      row,
      rows: rows.filter((r) => r.item_id === row.item_id).sort((a, b) => a.quality - b.quality),
      standing: s,
      status,
      at: rec?.[row.item_id]?.at ?? null,
      group: groupOf(status, s.kind),
    };
  }
  // One search shows every quality, so each item appears once. Its row: the most profitable
  // quality that can be bought now; else the highest Black Market order (recent orders first);
  // qualities whose recent price fails only when nothing else is left.
  function buildList(rows, cityId, profile, cityRecord) {
    const groups = { buy: [], check: [], done: [], out: [] };
    if (!cityId) return { entries: [], groups };
    rows = rows || [];
    const items = new Map();
    for (const row of rows) {
      const s = standing(row, cityId, profile);
      if (s.kind === "never") continue;
      if (!items.has(row.item_id)) items.set(row.item_id, []);
      items.get(row.item_id).push({ row, s });
    }
    for (const options of items.values()) {
      const of = (kind) => options.filter((o) => o.s.kind === kind);
      const ready = of("ready").sort((a, b) => b.s.profit - a.s.profit);
      const best = (list) => list.sort((a, b) => rank(rankKey(a.row), rankKey(b.row)))[0];
      const pick = ready[0] || best(of("check")) || best(of("too-expensive"));
      const entry = makeEntry(pick.row, rows, cityId, profile, cityRecord, pick.s);
      groups[entry.group].push(entry);
    }
    groups.buy.sort((a, b) => b.standing.profit - a.standing.profit || byItemId(a, b));
    groups.check.sort((a, b) => rank(rankKey(a.row), rankKey(b.row)) || byItemId(a, b));
    groups.done.sort((a, b) => (b.at ?? 0) - (a.at ?? 0) || byItemId(a, b));
    groups.out.sort((a, b) => orderValue(b.row) - orderValue(a.row) || byItemId(a, b));
    return { entries: [...groups.buy, ...groups.check, ...groups.done, ...groups.out], groups };
  }
  // The item being searched is the most recently copied one still open. Once a price arrived after
  // the copy it stays with its verdict, even when that verdict is "too expensive".
  function current(list, cityRecord, rows, profile, cityId) {
    const copied = Object.entries(cityRecord || {})
      .filter(([, e]) => e?.status === "copied")
      .sort((a, b) => b[1].at - a[1].at);
    for (const [itemId, e] of copied) {
      const verdict = autoVerdict(rows, profile, itemId, cityId, e.at);
      const open = list.entries.find((x) => x.itemId === itemId && (x.group === "buy" || x.group === "check"));
      const entry =
        open ||
        (verdict
          ? list.entries.find((x) => x.itemId === itemId) ||
            makeEntry(verdict.row, rows || [], cityId, profile, cityRecord)
          : null);
      if (entry) return { entry, verdict };
    }
    return { entry: null, verdict: null };
  }

  /* ---------- Verdicts ---------- */
  const OWN = { local: "Seen in game just now: ", "checked manually": "Your price: " };
  // Your own price for this item in the city arrived after it was copied (a game capture or a price
  // you typed). One market search shows every enchantment, so a lower enchantment seen then counts
  // too, through its upgrade route (materials priced). Every allowed quality with a Black Market
  // order is judged; the best way that passes is reported (or the closest miss).
  function autoVerdict(rows, profile, itemId, cityId, since) {
    if (!cityId || since == null) return null;
    const options = [];
    for (const row of rows || []) {
      if (row.item_id !== itemId || !allowed(row, profile)) continue;
      const q = quoteIn(row, cityId);
      if (q?.ask != null && OWN[q.source] && q.observed > since) {
        // Several at once when the game data counted the listings (and the order book).
        const plan = q.plan;
        options.push({
          row,
          seen: q.source,
          route: null,
          plan,
          volume: !!plan && q.depth_known,
          cost: plan?.units ? plan.avg_price : q.ask,
          profit: plan ? plan.total_profit : q.net_profit,
          quantity: plan?.units || 1,
          ask: q.ask,
          ok: plan ? plan.passes : passes(row, q.ask),
          source: q.source,
        });
      }
      const r = q?.upgrade;
      if (r?.complete && OWN[r.source?.source] && r.source.observed > since)
        options.push({
          row,
          cost: r.total_cost,
          profit: r.profit,
          seen: r.source.source,
          route: r,
          plan: null,
          quantity: 1,
          ask: r.total_cost,
          ok: passes(row, r.total_cost),
          source: r.source.source,
        });
    }
    if (!options.length) return null;
    const what = ({ row, route, cost }) =>
      route
        ? "the " + level(row, route.from_enchant) + " (" + row.quality_name + ") at " + money(route.source.ask)
        : money(cost) + " (" + row.quality_name + ")";
    const result = (o, tone, text) => ({
      tone,
      text,
      row: o.row,
      route: o.route,
      plan: o.plan || null,
      price: o.cost,
      quantity: o.quantity,
      source: o.source,
    });
    const good = options.filter((o) => o.ok).sort((a, b) => b.profit - a.profit);
    if (good.length) {
      const best = good[0];
      const more = wanted(best.row) - best.quantity;
      return result(
        best,
        "good",
        best.route
          ? OWN[best.seen] +
              what(best) +
              ". Buy it with " +
              materialWords(best.route) +
              " ≈ " +
              money(upgradeCost(best.route)) +
              ", upgrade to " +
              best.row.tier_enchant +
              " at the Artifact Foundry: " +
              gain(best.profit) +
              " (estimate)." +
              confirmBm(best.row)
          : best.volume && (best.quantity > 1 || best.row.bm_wanted > 1)
            ? OWN[best.seen] +
              money(best.quantity) +
              (best.quantity === 1 ? " listing" : " listings") +
              " up to " +
              money(best.plan.max_price) +
              " (" +
              best.row.quality_name +
              "): buy " +
              money(best.quantity) +
              ", " +
              gain(best.profit) +
              " in total (estimate)." +
              (best.row.bm_wanted > 1 && more > 0
                ? " The Black Market still wants " + money(more) + " more."
                : "") +
              confirmBm(best.row)
            : OWN[best.seen] + what(best) + ". Buy it, " + gain(best.profit) + " (estimate)." + confirmBm(best.row),
      );
    }
    const limitOf = (o) => o.row.max_buy ?? o.row.volume_top_limit;
    const miss = (o) => (limitOf(o) == null ? Infinity : o.ask - limitOf(o));
    const closest = options.sort((a, b) => miss(a) - miss(b))[0];
    const { row, route, plan } = closest;
    return result(
      closest,
      "bad",
      limitOf(closest) == null
        ? "Too expensive: the Black Market pays too little after your limits."
        : route
          ? "Too expensive: " +
            what(closest) +
            " plus materials ≈ " +
            money(upgradeCost(route)) +
            " comes to " +
            money(closest.cost) +
            ", your limit " +
            money(row.max_buy) +
            "."
          : plan?.units
            ? "Not worth it: buying " +
              money(plan.units) +
              (plan.total_profit < 0
                ? " loses " + money(-plan.total_profit)
                : " earns about " + money(plan.total_profit) + " in total, less than your minimum profit of " +
                  money(profile.min_profit)) +
              "."
            : "Too expensive: cheapest " +
              money(closest.ask) +
              " (" +
              row.quality_name +
              "), your limit " +
              money(limitOf(closest)) +
              ".",
    );
  }
  // A price you typed for the item on screen.
  function typedVerdict(row, price, cityId, profile, cityName) {
    const start = row.name + " at " + money(price) + " in " + (cityName || "this city") + ": ";
    if (!passes(row, price))
      return {
        tone: "bad",
        text: start + overLimit(row, price) + (row.max_buy == null ? "." : " (" + money(row.max_buy) + ")."),
      };
    const profit = profitAt(row, price, profile);
    return {
      tone: "good",
      text:
        start +
        "buy it. " +
        (profit < 0 ? "It loses " + money(-profit) : "About " + money(profit) + " profit") +
        " per item (estimate)." +
        confirmBm(row),
    };
  }
  // What a city price means for this row, in words (its age is shown separately). A plan (several
  // at once) is judged as a whole, like standing() does.
  function priceNote(row, q) {
    if (q?.ask == null) return { text: "Look it up in the market", tone: null };
    if (!q.fresh) return { text: "too old to judge", tone: "warn" };
    const plan = q.plan || null;
    if (plan ? plan.passes : passes(row, q.ask)) {
      const profit = plan ? plan.total_profit : q.net_profit;
      const at = plan?.units > 1 ? " for " + money(plan.units) + " at these prices" : " at that price";
      return profit < 0
        ? { text: "loses " + money(-profit) + at, tone: "bad" }
        : { text: "about " + money(profit) + " profit" + at, tone: "good" };
    }
    return {
      text:
        row.max_buy == null || q.ask <= row.max_buy
          ? "the Black Market pays too little after your limits"
          : money(q.ask - row.max_buy) + " over your limit",
      tone: "bad",
    };
  }
  // Another city sells it cheaper than here, at a price that passes: that city's quote, else null.
  function cheaperElsewhere(row, cityId) {
    const best = row.best_city;
    const q = quoteIn(row, cityId);
    return best && best.city_id !== cityId && passes(row, best.ask) && !(q?.ask != null && q.ask <= best.ask)
      ? best
      : null;
  }

  /* ---------- The decision: the one number to look for ---------- */
  // The upgrade way to the same item: buy a lower enchantment and upgrade it at the Artifact Foundry.
  function upgradeWords(row, route, cityName) {
    const how =
      "with " +
      materialWords(route) +
      " (about " +
      money(upgradeCost(route)) +
      " in " +
      cityName +
      ") at the Artifact Foundry";
    const seen = route.source
      ? " Last seen at " +
        money(route.source.ask) +
        ", " +
        (route.source.fresh ? Fmt.ago(route.source.age_seconds) : "too old to judge") +
        "."
      : "";
    return { how, seen };
  }
  function decision(row, cityId, profile, cityName) {
    const city = cityName || "this city";
    const { q, route } = standing(row, cityId, profile);
    const buys = q?.plan ? q.plan.passes : q?.ask <= row.max_buy;
    const lead = !!route?.passes && q?.ask != null && q.fresh && !buys;
    const to = row.tier_enchant;
    if (lead) {
      const from = level(row, route.from_enchant);
      const { how, seen } = upgradeWords(row, route, city);
      return {
        kind: "upgrade-lead",
        label: "Buy " + an(from) + " " + from + " for at most",
        value: route.max_source_price,
        note: "Then upgrade it to " + to + " " + how + ". Direct " + to + " listings here are too expensive." + seen,
        upgrade: { text: null, from, route, missing: [] },
      };
    }
    let upgrade = null;
    if (route && (route.possible || route.passes)) {
      const from = level(row, route.from_enchant);
      if (route.materials_cost == null) {
        const missing = route.materials.filter((m) => m.unit_price == null).map((m) => m.name);
        upgrade = {
          text:
            "No cheap " +
            to +
            "? " +
            (an(from) === "an" ? "An " : "A ") +
            from +
            " could work with " +
            materialWords(route) +
            ": open " +
            missing.join(" and ") +
            " in the " +
            city +
            " market to price it.",
          from,
          route: null,
          missing,
        };
      } else {
        const { how, seen } = upgradeWords(row, route, city);
        upgrade = {
          text:
            "No cheap " +
            to +
            "? Buy " +
            an(from) +
            " " +
            from +
            " for at most " +
            money(route.max_source_price) +
            ", then upgrade it " +
            how +
            "." +
            seen,
          from,
          route,
          missing: [],
        };
      }
    }
    if (row.bm_wanted > 1 && row.volume_limit != null) {
      // Several at once: each unit may cost up to the limit at the lowest order level used; the
      // plan for this city (when the game data counted the listings) gives the total.
      const plan = q?.plan;
      const total =
        q?.ask != null && q.depth_known && plan?.units
          ? (plan.total_profit < 0
              ? "Buying " + money(plan.units) + " loses " + money(-plan.total_profit)
              : "About " + money(plan.total_profit) + " profit in total for " + money(plan.units)) +
            " (estimate), paying up to " +
            money(plan.max_price) +
            "."
          : "Open it in the market in Albion: Siphoned counts the listings.";
      const top =
        (row.bm_levels || []).length > 1 && row.volume_top_limit != null
          ? " Most profit: the first " +
            money(row.volume_top_units) +
            " at up to " +
            money(row.volume_top_limit) +
            " each."
          : "";
      return {
        kind: "volume",
        label: "Buy up to " + money(row.bm_wanted) + ", at most each",
        value: row.volume_limit,
        note: total + top,
        upgrade,
      };
    }
    return {
      kind: "single",
      label: "Buy at most",
      value: row.max_buy,
      note: row.max_buy == null ? "The Black Market pays too little after your limits." : null,
      upgrade,
    };
  }

  /* ---------- What the game data just saw at the Black Market ---------- */
  function captureLine(group, profile) {
    const when = group.minutes_ago < 1 ? "just now" : Fmt.ago(group.minutes_ago * 60);
    const reason = group.hidden_reason || {};
    const lowest = THRESHOLDS.filter((v) => v <= group.highest).at(-1) ?? 0;
    const text =
      when +
      ": " +
      group.name +
      " — " +
      money(group.orders) +
      " Black Market order" +
      (group.orders === 1 ? "" : "s") +
      (group.wanted > group.orders ? " (wants " + money(group.wanted) + ")" : "") +
      ", up to " +
      money(group.highest) +
      ".";
    if (group.shown) return { text, status: "In your list.", action: null };
    if (reason.kind === "threshold")
      return {
        text,
        status: "Hidden: they pay less than your " + short(reason.minimum) + " minimum.",
        action: { type: "show-from", value: lowest, label: lowest ? "Show from " + short(lowest) : "Show all" },
      };
    if (reason.kind === "filter")
      return {
        text,
        status: "Hidden by your " + (FILTER_WORDS[reason.filter] || "item") + " filter.",
        action: { type: "reset-filters", label: "Reset filters" },
      };
    return {
      text,
      status: reason.kind === "untracked" ? "Siphoned doesn't track this item." : "Not among the highest orders yet.",
      action: null,
    };
  }

  /* ---------- Nothing to show ---------- */
  function emptyState(cityName, profile, list, rows, progress) {
    const worth = "worth at least " + short(profile.min_bm_price);
    const filters = activeFilters(profile);
    const candidates = (list?.entries || []).filter(
      (e) => e.standing.kind === "ready" || e.standing.kind === "check",
    );
    let title, text;
    if (!cityName) [title, text] = ["Choose a city to shop in", "Pick at least one city in Settings."];
    else if (candidates.length)
      [title, text] = [
        "You have checked everything " +
          worth +
          (filters.length ? " that matches your filters" : "") +
          " in " +
          cityName,
        "New items appear as scanning continues. Pick another city or a lower value, or reset " +
          cityName +
          " to start over.",
      ];
    else if (filters.length)
      [title, text] = ["Nothing " + worth + " matches your filters in " + cityName, "Active filters: " + filters.join(" · ") + "."];
    else if ((rows || []).some((r) => r.bm_bid >= profile.min_bm_price))
      [title, text] = [
        "Nothing " + worth + " to check in " + cityName + " right now",
        "Recent prices here are above your limits. Try another city or a lower value.",
      ];
    else
      [title, text] = [
        progress?.busy ? "Finding Black Market orders " + worth + "…" : "No Black Market orders " + worth + " found yet",
        "Prices load while Siphoned runs and as soon as game data from the Black Market arrives.",
      ];
    return { title, text, action: filters.length && cityName ? "reset-filters" : null };
  }

  window.BMLogic = {
    FILTERS,
    ROW_FIELD,
    PROFITS,
    THRESHOLDS,
    BM_CITY,
    CITY_DEFAULT,
    DONE,
    quoteIn,
    orderValue,
    wanted,
    chosen,
    narrowed,
    allowed,
    activeFilters,
    passes,
    profitAt,
    level,
    spec,
    sourceChip,
    materialWords,
    upgradeCost,
    standing,
    buildList,
    current,
    autoVerdict,
    typedVerdict,
    decision,
    priceNote,
    cheaperElsewhere,
    captureLine,
    emptyState,
  };
})();
