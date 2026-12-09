// Black Market decision rules (siphoned/web/bm_logic.js): plain node, no dependencies.
const strict = require("node:assert/strict");
// Objects built inside the vm context have that context's prototypes: compare them as plain data.
const plain = (x) => (x === undefined ? x : JSON.parse(JSON.stringify(x)));
const assert = { ...strict, deepEqual: (a, b, message) => strict.deepEqual(plain(a), plain(b), message) };
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const web = path.join(__dirname, "..", "siphoned", "web");
const context = { window: {} };
vm.createContext(context);
for (const file of ["format.js", "bm_logic.js"])
  vm.runInContext(fs.readFileSync(path.join(web, file), "utf8"), context, { filename: file });
const L = context.window.BMLogic;
assert.ok(L, "window.BMLogic is defined");

// Same numbers as the server: profit = bid × (1 − tax − buffer) − price − transport; with no minimum
// profit or margin, max_buy = floor(bid × 0.94).
const profile = {
  min_bm_price: 100000,
  min_profit: 0,
  min_margin: 0,
  max_age_hours: 72,
  tax_rate: 0.04,
  buffer: 0.02,
  transport_per_item: 0,
  cities: ["3005", "3008"],
};
const CITY = { 3005: "Caerleon", 3008: "Martlock" };
const HOUR = 3600;
const TYPES = [
  ["MAIN_", "weapon"],
  ["2H_", "weapon"],
  ["OFF_", "offhand"],
  ["HEAD_", "head"],
  ["ARMOR_", "armor"],
  ["SHOES_", "shoes"],
  ["BAG", "bag"],
  ["CAPE", "cape"],
];
function row(item_id, name, quality, bid, asks, extra = {}) {
  const net = bid * (1 - profile.tax_rate - profile.buffer);
  const city_quotes = Object.keys(CITY).map((city_id) => {
    const a = asks[city_id];
    return a
      ? {
          city_id,
          city: CITY[city_id],
          ask: a.ask,
          net_profit: net - a.ask,
          margin: (net - a.ask) / a.ask,
          fresh: (a.age ?? 600) <= profile.max_age_hours * HOUR,
          source: a.source || "public",
          age_seconds: a.age ?? 600,
        }
      : { city_id, city: CITY[city_id], ask: null, net_profit: null, fresh: false, source: "missing" };
  });
  const viable = city_quotes.filter((q) => q.fresh).sort((a, b) => b.net_profit - a.net_profit);
  return {
    item_id,
    name,
    item_type: TYPES.find(([prefix]) => item_id.slice(3).startsWith(prefix))[1],
    tier: Number(item_id[1]),
    tier_enchant: item_id[1] + ".0",
    enchant: 0,
    quality,
    quality_name: ["", "Normal", "Good", "Outstanding", "Excellent", "Masterpiece"][quality],
    bm_bid: bid,
    bm_source: "public",
    bm_fresh: true,
    bm_age_seconds: 45 * 60,
    bm_depth: null,
    max_buy: Math.floor(net),
    best_city: viable[0] || null,
    net_profit: viable[0]?.net_profit ?? null,
    margin: viable[0]?.margin ?? null,
    eligible: !!viable[0] && viable[0].net_profit >= 0,
    city_quotes,
    ...extra,
  };
}
const CAPE = "Master's Fort Sterling Cape",
  SWORD = "Grandmaster's Broadsword",
  BOW = "Elder's Bow",
  JACKET = "Master's Mercenary Jacket",
  HELMET = "Elder's Soldier Helmet",
  SHOES = "Adept's Royal Shoes";
const baseRows = () => [
  // The highest order, but Caerleon's recent price is far above it.
  row("T6_CAPEITEM_FW_FORTSTERLING", CAPE, 3, 494950, {
    3005: { ask: 699981, age: 10.4 * HOUR },
    3008: { ask: 400000 },
  }),
  // Known to pass here, not seen in Martlock; quality 2 not seen anywhere.
  row("T7_MAIN_SWORD", SWORD, 1, 450000, { 3005: { ask: 300000 } }),
  row("T7_MAIN_SWORD", SWORD, 2, 440000, {}),
  // Unknown in Caerleon, too expensive in Martlock.
  row("T8_2H_BOW", BOW, 1, 480000, { 3008: { ask: 470000 } }),
  // Passes here at a price from the player's own scan.
  row("T6_ARMOR_LEATHER_SET1", JACKET, 1, 300000, { 3005: { ask: 250000, source: "local" } }),
  // Old Black Market price: worth a look, but after everything with a recent order.
  row("T8_HEAD_PLATE_SET1", HELMET, 1, 470000, {}, { bm_fresh: false, bm_age_seconds: 100 * HOUR }),
  // Old Caerleon price that would pass: still something to check, not a purchase.
  row("T5_SHOES_PLATE_ROYAL", SHOES, 1, 100000, { 3005: { ask: 80000, age: 100 * HOUR } }),
  // Below "Black Market pays at least": never suggested.
  row("T4_BAG", "Adept's Bag", 1, 60000, { 3005: { ask: 1000 } }),
];
const fixture = { profile, rows: baseRows() };
const reset = () => (fixture.rows = baseRows());
// The game data captures this item's city listing now (newer than any copy); a typed price
// arrives the same way with source "checked manually".
function capture(itemId, quality, ask, city = "3005", source = "local") {
  const r = fixture.rows.find((x) => x.item_id === itemId && x.quality === quality);
  const q = r.city_quotes.find((x) => x.city_id === city);
  const net = r.bm_bid * (1 - profile.tax_rate - profile.buffer);
  Object.assign(q, { ask, net_profit: net - ask, margin: (net - ask) / ask, fresh: true, source });
  Object.assign(q, { age_seconds: 5, observed: Date.now() / 1000 + 60 });
}

// Upgrades: no cheap 8.2 in Caerleon, but an 8.1 plus souls passes.
const STAFF = "Elder's Iron-clad Staff";
const staffRow = () =>
  row("T8_2H_IRONCLADEDSTAFF@2", STAFF, 4, 2000000, { 3005: { ask: 2500000 } }, { tier_enchant: "8.2", enchant: 2 });
const route = (over = {}) => ({
  city_id: "3005",
  city: "Caerleon",
  from_enchant: 1,
  to_enchant: 2,
  source: { item_id: "T8_2H_IRONCLADEDSTAFF@1", ask: 1000000, age_seconds: 600, observed: 1, source: "public", fresh: true },
  materials: [
    { item_id: "T8_SOUL", name: "Elder's Soul", count: 384, unit_price: 1000, age_seconds: 600, source: "public", fresh: true },
  ],
  materials_cost: 384000,
  fee: 0,
  total_cost: 1384000,
  profit: 496000,
  max_source_price: 1496000,
  complete: true,
  fresh: true,
  passes: true,
  possible: true,
  estimated: true,
  ...over,
});
const missingMaterial = (over = {}) =>
  route({
    source: null,
    materials: [{ ...route().materials[0], unit_price: null, source: null, fresh: false }],
    materials_cost: null,
    total_cost: null,
    profit: null,
    max_source_price: null,
    complete: false,
    fresh: false,
    passes: false,
    ...over,
  });
// Several at once: the Black Market wants 240 bags over three price levels.
const bagRow = () => {
  const bag = row(
    "T5_BAG",
    "Expert's Bag",
    1,
    31000,
    { 3005: { ask: 20000 } },
    {
      tier_enchant: "5.0",
      bm_source: "local",
      bm_wanted: 240,
      bm_levels: [
        { price: 31000, amount: 100 },
        { price: 28000, amount: 90 },
        { price: 25000, amount: 50 },
      ],
      bm_order_value: 6870000,
      volume_limit: 23500,
      volume_top_limit: 29140,
      volume_top_units: 100,
    },
  );
  const q = bag.city_quotes.find((x) => x.city_id === "3005");
  q.plan = { units: 1, total_cost: 20000, total_profit: 9140, avg_price: 20000, max_price: 20000, passes: true };
  q.depth_known = false;
  return bag;
};
const quote = (r, city) => r.city_quotes.find((q) => q.city_id === city);
const find = (id, quality) => fixture.rows.find((r) => r.item_id === id && r.quality === quality);

// Every sentence the module produced; none may contain a negative number.
const texts = [];
const keep = (...values) => {
  for (const v of values) if (typeof v === "string") texts.push(v);
};
const keepDecision = (d) => keep(d.label, d.note, d.upgrade?.text);
const keepVerdict = (v) => v && keep(v.text);
let passed = 0;
function test(name, fn) {
  reset();
  fn();
  passed++;
  console.log("ok  " + name);
}

test("standing: ready, too expensive, check, never", () => {
  const jacket = find("T6_ARMOR_LEATHER_SET1", 1);
  const ready = L.standing(jacket, "3005", profile);
  assert.equal(ready.kind, "ready");
  assert.equal(ready.profit, 300000 * 0.94 - 250000);
  assert.equal(ready.units, 1);
  assert.equal(ready.via, null);
  assert.equal(L.standing(find("T6_CAPEITEM_FW_FORTSTERLING", 3), "3005", profile).kind, "too-expensive");
  // Not seen here, or seen too long ago.
  assert.equal(L.standing(find("T8_2H_BOW", 1), "3005", profile).kind, "check");
  assert.equal(L.standing(find("T5_SHOES_PLATE_ROYAL", 1), "3005", profile).kind, "check");
  // An old Black Market order is never "ready", even at a price that passes.
  const oldOrder = row("T6_ARMOR_LEATHER_SET1", JACKET, 2, 300000, { 3005: { ask: 250000 } }, { bm_fresh: false });
  assert.equal(L.standing(oldOrder, "3005", profile).kind, "check");
  // Below the value threshold, or filtered out.
  assert.equal(L.standing(find("T4_BAG", 1), "3005", profile).kind, "never");
  assert.equal(L.standing(jacket, "3005", { ...profile, tiers: [7, 8] }).kind, "never");
  assert.equal(L.standing(jacket, "3005", { ...profile, item_types: ["weapon"] }).kind, "never");
  // An upgrade that passes makes a too-expensive direct price "ready" through the route.
  const staff = staffRow();
  quote(staff, "3005").upgrade = route();
  const via = L.standing(staff, "3005", profile);
  assert.equal(via.kind, "ready");
  assert.equal(via.via.from_enchant, 1);
  assert.equal(via.profit, 496000);
  // A failing direct price with a still possible upgrade is something to check, not ruled out.
  quote(staff, "3005").upgrade = route({ passes: false, possible: true });
  assert.equal(L.standing(staff, "3005", profile).kind, "check");
  quote(staff, "3005").upgrade = route({ passes: false, possible: false });
  assert.equal(L.standing(staff, "3005", profile).kind, "too-expensive");
});

test("buildList: one entry per item, groups and their order", () => {
  const list = L.buildList(fixture.rows, "3005", profile, {});
  const ids = (g) => list.groups[g].map((e) => e.itemId);
  assert.equal(list.entries.filter((e) => e.itemId === "T7_MAIN_SWORD").length, 1);
  const sword = list.entries.find((e) => e.itemId === "T7_MAIN_SWORD");
  assert.equal(sword.rows.length, 2);
  assert.equal(sword.row.quality, 1, "the quality that can be bought represents the item");
  assert.deepEqual(ids("buy"), ["T7_MAIN_SWORD", "T6_ARMOR_LEATHER_SET1"]);
  assert.deepEqual(ids("check"), ["T8_2H_BOW", "T5_SHOES_PLATE_ROYAL", "T8_HEAD_PLATE_SET1"]);
  assert.deepEqual(ids("out"), ["T6_CAPEITEM_FW_FORTSTERLING"]);
  assert.deepEqual(ids("done"), []);
  assert.ok(!list.entries.some((e) => e.itemId === "T4_BAG"), "never-kind items are left out");
  assert.deepEqual(
    list.entries.map((e) => e.group),
    ["buy", "buy", "check", "check", "check", "out"],
  );
  assert.equal(list.entries[0].status, null);

  const rec = {
    T8_2H_BOW: { status: "checked", at: 10 },
    T5_SHOES_PLATE_ROYAL: { status: "skipped", at: 20 },
    T7_MAIN_SWORD: { status: "copied", at: 30 },
  };
  const later = L.buildList(fixture.rows, "3005", profile, rec);
  assert.deepEqual(later.groups.done.map((e) => e.itemId), ["T5_SHOES_PLATE_ROYAL", "T8_2H_BOW"]);
  assert.deepEqual(later.groups.done.map((e) => e.status), ["skipped", "checked"]);
  assert.deepEqual(later.groups.check.map((e) => e.itemId), ["T8_HEAD_PLATE_SET1"]);
  const copied = later.groups.buy.find((e) => e.itemId === "T7_MAIN_SWORD");
  assert.deepEqual([copied.status, copied.at], ["copied", 30]);

  // Ties in "check" fall back to the item id; "out" by order value.
  const rows = [
    row("T8_MAIN_SPEAR", "Spear", 1, 300000, {}),
    row("T8_MAIN_AXE", "Axe", 1, 300000, {}),
    row("T8_HEAD_CLOTH_SET1", "Cowl", 1, 200000, { 3005: { ask: 900000 } }),
    row("T8_HEAD_CLOTH_SET2", "Hood", 1, 500000, { 3005: { ask: 900000 } }),
  ];
  const tie = L.buildList(rows, "3005", profile, {});
  assert.deepEqual(tie.groups.check.map((e) => e.itemId), ["T8_MAIN_AXE", "T8_MAIN_SPEAR"]);
  assert.deepEqual(tie.groups.out.map((e) => e.itemId), ["T8_HEAD_CLOTH_SET2", "T8_HEAD_CLOTH_SET1"]);
  // No city: nothing to list.
  assert.deepEqual(L.buildList(fixture.rows, null, profile, {}).entries, []);
});

test("autoVerdict: game captures after the copy decide", () => {
  const since = Date.now() / 1000;
  assert.equal(L.autoVerdict(fixture.rows, profile, "T8_2H_BOW", "3005", since), null);
  capture("T8_2H_BOW", 1, 400000);
  const good = L.autoVerdict(fixture.rows, profile, "T8_2H_BOW", "3005", since);
  keepVerdict(good);
  assert.equal(good.tone, "good");
  assert.equal(good.price, 400000);
  assert.equal(good.quantity, 1);
  assert.equal(good.row.quality, 1);
  assert.equal(good.source, "local");
  assert.match(good.text, /^Seen in game just now: 400,000 \(Normal\)\. Buy it, about 51,200 profit \(estimate\)\./);
  // Over the limit: names the cheapest price and the limit.
  capture("T8_2H_BOW", 1, 470000);
  const bad = L.autoVerdict(fixture.rows, profile, "T8_2H_BOW", "3005", since);
  keepVerdict(bad);
  assert.equal(bad.tone, "bad");
  assert.equal(bad.text, "Too expensive: cheapest 470,000 (Normal), your limit 451,200.");
  // A typed price counts too.
  capture("T8_2H_BOW", 1, 400000, "3005", "checked manually");
  const typed = L.autoVerdict(fixture.rows, profile, "T8_2H_BOW", "3005", since);
  assert.match(typed.text, /^Your price: 400,000/);
  // Captures older than the copy are ignored; public prices never count.
  assert.equal(L.autoVerdict(fixture.rows, profile, "T8_2H_BOW", "3005", since + 3600), null);
  capture("T8_2H_BOW", 1, 400000, "3005", "public");
  assert.equal(L.autoVerdict(fixture.rows, profile, "T8_2H_BOW", "3005", since), null);
  // Filtered-out qualities are not judged.
  capture("T8_2H_BOW", 1, 400000);
  assert.equal(L.autoVerdict(fixture.rows, { ...profile, qualities: [2, 3] }, "T8_2H_BOW", "3005", since), null);
});

test("autoVerdict: several at once, and the still-wanted rest", () => {
  const since = Date.now() / 1000;
  const bag = bagRow();
  const q = quote(bag, "3005");
  Object.assign(q, { source: "local", observed: since + 60, depth_known: true });
  q.plan = { units: 63, total_cost: 1386000, total_profit: 410000, avg_price: 22000, max_price: 27900, passes: true, levels: [] };
  const v = L.autoVerdict([bag], profile, "T5_BAG", "3005", since);
  keepVerdict(v);
  assert.equal(v.tone, "good");
  assert.equal(v.quantity, 63);
  assert.equal(v.price, 22000);
  assert.match(
    v.text,
    /^Seen in game just now: 63 listings up to 27,900 \(Normal\): buy 63, about 410,000 profit in total \(estimate\)\. The Black Market still wants 177 more\./,
  );
  // A plan that does not reach the minimum profit.
  q.plan = { units: 4, total_cost: 88000, total_profit: 20000, avg_price: 22000, max_price: 22000, passes: false };
  const low = L.autoVerdict([bag], { ...profile, min_profit: 50000 }, "T5_BAG", "3005", since);
  keepVerdict(low);
  assert.equal(low.tone, "bad");
  assert.match(low.text, /^Not worth it: buying 4 earns about 20,000 in total, less than your minimum profit of 50,000\.$/);
});

test("autoVerdict: upgrade through a captured lower enchantment; missing material price gives none", () => {
  const since = Date.now() / 1000;
  const staff = staffRow();
  quote(staff, "3005").upgrade = route({
    source: { ...route().source, ask: 900000, source: "local", observed: since + 60 },
    total_cost: 1284000,
    profit: 596000,
  });
  const v = L.autoVerdict([staff], profile, "T8_2H_IRONCLADEDSTAFF@2", "3005", since);
  keepVerdict(v);
  assert.equal(v.tone, "good");
  assert.equal(v.route.from_enchant, 1);
  assert.equal(v.price, 1284000);
  assert.match(
    v.text,
    /^Seen in game just now: the 8\.1 \(Excellent\) at 900,000\. Buy it with 384 Elder's Souls ≈ 384,000, upgrade to 8\.2 at the Artifact Foundry: about 596,000 profit \(estimate\)\./,
  );
  // Too expensive through the route.
  quote(staff, "3005").upgrade = route({
    source: { ...route().source, ask: 1700000, source: "local", observed: since + 60 },
    total_cost: 2084000,
    profit: -204000,
    passes: false,
  });
  const bad = L.autoVerdict([staff], profile, "T8_2H_IRONCLADEDSTAFF@2", "3005", since);
  keepVerdict(bad);
  assert.equal(bad.tone, "bad");
  assert.equal(
    bad.text,
    "Too expensive: the 8.1 (Excellent) at 1,700,000 plus materials ≈ 384,000 comes to 2,084,000, your limit 1,880,000.",
  );
  // The lower item was seen but a material price is missing: no verdict from that route.
  quote(staff, "3005").upgrade = missingMaterial({
    source: { ...route().source, ask: 900000, source: "local", observed: since + 60 },
  });
  assert.equal(L.autoVerdict([staff], profile, "T8_2H_IRONCLADEDSTAFF@2", "3005", since), null);
});

test("current: the copied item and its verdict", () => {
  const since = Date.now() / 1000;
  const rec = { T8_2H_BOW: { status: "copied", at: since }, T5_SHOES_PLATE_ROYAL: { status: "copied", at: since - 50 } };
  let list = L.buildList(fixture.rows, "3005", profile, rec);
  let now = L.current(list, rec, fixture.rows, profile, "3005");
  assert.equal(now.entry.itemId, "T8_2H_BOW");
  assert.equal(now.verdict, null);
  // Seen too expensive: it leaves "check" but stays the item on screen with its verdict.
  capture("T8_2H_BOW", 1, 470000);
  list = L.buildList(fixture.rows, "3005", profile, rec);
  now = L.current(list, rec, fixture.rows, profile, "3005");
  assert.equal(now.entry.itemId, "T8_2H_BOW");
  assert.equal(now.entry.group, "out");
  assert.equal(now.verdict.tone, "bad");
  assert.deepEqual(L.current(list, {}, fixture.rows, profile, "3005"), { entry: null, verdict: null });
});

test("typedVerdict: over the limit and a good price", () => {
  const bow = find("T8_2H_BOW", 1);
  const bad = L.typedVerdict(bow, 500000, "3005", profile, "Caerleon");
  keepVerdict(bad);
  assert.equal(bad.tone, "bad");
  assert.match(bad.text, /more than your limit/);
  assert.equal(bad.text, "Elder's Bow at 500,000 in Caerleon: 48,800 more than your limit (451,200).");
  const good = L.typedVerdict(bow, 400000, "3005", profile, "Caerleon");
  keepVerdict(good);
  assert.equal(good.tone, "good");
  assert.match(good.text, /buy it\. About 51,200 profit per item \(estimate\)\. Confirm the Black Market order/);
  const pricey = row("T8_2H_BOW", BOW, 1, 480000, {}, { max_buy: null });
  keepVerdict(L.typedVerdict(pricey, 500000, "3005", profile, "Caerleon"));
});

test("decision: single, volume, upgrade lead, upgrade sentences", () => {
  const jacket = find("T6_ARMOR_LEATHER_SET1", 1);
  const single = L.decision(jacket, "3005", profile, "Caerleon");
  keepDecision(single);
  assert.deepEqual([single.kind, single.label, single.value, single.upgrade], ["single", "Buy at most", 282000, null]);

  const bag = bagRow();
  const volume = L.decision(bag, "3005", profile, "Caerleon");
  keepDecision(volume);
  assert.equal(volume.kind, "volume");
  assert.equal(volume.value, 23500);
  assert.equal(volume.label, "Buy up to 240, at most each");
  assert.match(volume.note, /counts the listings\. Most profit: the first 100 at up to 29,140 each\./);
  Object.assign(quote(bag, "3005"), { depth_known: true });
  quote(bag, "3005").plan = { units: 63, total_profit: 410000, avg_price: 22000, max_price: 27900, passes: true };
  const counted = L.decision(bag, "3005", profile, "Caerleon");
  keepDecision(counted);
  assert.match(counted.note, /^About 410,000 profit in total for 63 \(estimate\), paying up to 27,900\./);
  // Older databases lack the order book levels.
  const plain = { ...bagRow() };
  delete plain.bm_levels;
  keepDecision(L.decision(plain, "3005", profile, "Caerleon"));

  const staff = staffRow();
  quote(staff, "3005").upgrade = route();
  const lead = L.decision(staff, "3005", profile, "Caerleon");
  keepDecision(lead);
  assert.equal(lead.kind, "upgrade-lead");
  assert.equal(lead.value, 1496000);
  assert.equal(lead.label, "Buy an 8.1 for at most");
  assert.match(
    lead.note,
    /^Then upgrade it to 8\.2 with 384 Elder's Souls \(about 384,000 in Caerleon\) at the Artifact Foundry\. Direct 8\.2 listings here are too expensive\./,
  );
  assert.equal(lead.upgrade.route.from_enchant, 1);

  // Not seen directly in Martlock: the direct limit leads, the upgrade is the second way.
  quote(staff, "3008").upgrade = route({ city_id: "3008", city: "Martlock" });
  const second = L.decision(staff, "3008", profile, "Martlock");
  keepDecision(second);
  assert.equal(second.kind, "single");
  assert.equal(second.value, 1880000);
  assert.match(second.upgrade.text, /^No cheap 8\.2\? Buy an 8\.1 for at most 1,496,000, then upgrade it with 384 Elder's Souls/);
  assert.equal(second.upgrade.from, "8.1");
  assert.ok(second.upgrade.route);
  assert.deepEqual(second.upgrade.missing, []);

  quote(staff, "3008").upgrade = missingMaterial({ city_id: "3008", city: "Martlock" });
  const missing = L.decision(staff, "3008", profile, "Martlock");
  keepDecision(missing);
  assert.equal(missing.upgrade.route, null);
  assert.deepEqual(missing.upgrade.missing, ["Elder's Soul"]);
  assert.equal(
    missing.upgrade.text,
    "No cheap 8.2? An 8.1 could work with 384 Elder's Souls: open Elder's Soul in the Martlock market to price it.",
  );
  // A route that can no longer pass is not mentioned.
  quote(staff, "3008").upgrade = route({ possible: false, passes: false });
  assert.equal(L.decision(staff, "3008", profile, "Martlock").upgrade, null);
});

test("priceNote, spec and source chips", () => {
  const cape = find("T6_CAPEITEM_FW_FORTSTERLING", 3);
  const over = L.priceNote(cape, quote(cape, "3005"));
  keep(over.text);
  assert.deepEqual(over, { text: "234,728 over your limit", tone: "bad" });
  const jacket = find("T6_ARMOR_LEATHER_SET1", 1);
  assert.deepEqual(L.priceNote(jacket, quote(jacket, "3005")), { text: "about 32,000 profit at that price", tone: "good" });
  const shoes = find("T5_SHOES_PLATE_ROYAL", 1);
  assert.equal(L.priceNote(shoes, quote(shoes, "3005")).tone, "warn");
  assert.equal(L.spec(staffRow()), "T8.2 · Excellent");
  assert.equal(L.level(staffRow(), 1), "8.1");
  assert.deepEqual(L.sourceChip("local"), { label: "Game", tone: "accent" });
  assert.equal(L.sourceChip("checked manually").label, "Typed");
  assert.equal(L.sourceChip("public").label, "Public");
  assert.deepEqual(Array.from(L.activeFilters({ ...profile, tiers: [7, 8], min_profit: 1000000 })), [
    "Tier T7, T8",
    "profit at least 1M",
  ]);
});

test("priceNote: a plan of several passes even when one alone does not", () => {
  // Min. profit 1M: one bag alone earns too little (max_buy is null), 100 at once earn about 1.48M.
  const strictProfile = { ...profile, min_profit: 1000000 };
  const bag = bagRow();
  bag.max_buy = null;
  const q = quote(bag, "3005");
  Object.assign(q, { ask: 20000, depth_known: true });
  q.plan = { units: 100, total_cost: 2000000, total_profit: 1480000, avg_price: 20000, max_price: 20000, passes: true };
  assert.equal(L.standing(bag, "3005", strictProfile).kind, "ready");
  const note = L.priceNote(bag, q);
  keep(note.text);
  assert.equal(note.tone, "good");
  assert.doesNotMatch(note.text, /pays too little/);
  assert.equal(note.text, "about 1,480,000 profit for 100 at these prices");
  // The same plan short of the minimum: too little, never a sum over a limit that does not exist.
  q.plan = { ...q.plan, total_profit: 900000, passes: false };
  assert.deepEqual(L.priceNote(bag, q), { text: "the Black Market pays too little after your limits", tone: "bad" });
});

test("captureLine: show from a lower value, reset filters, or nothing to do", () => {
  const group = (extra) => ({ name: "Expert's Bag", orders: 1, highest: 2000000, minutes_ago: 3, shown: true, hidden_reason: null, ...extra });
  const shown = L.captureLine(group(), profile);
  keep(shown.text, shown.status);
  assert.equal(shown.text, "3 min ago: Expert's Bag — 1 Black Market order, up to 2,000,000.");
  assert.equal(shown.action, null);
  const hidden = L.captureLine(
    group({ orders: 30, highest: 904487, minutes_ago: 1.2, shown: false, hidden_reason: { kind: "threshold", minimum: 1000000 } }),
    profile,
  );
  keep(hidden.text, hidden.status);
  assert.equal(hidden.status, "Hidden: they pay less than your 1M minimum.");
  assert.equal(hidden.action.type, "show-from");
  assert.equal(hidden.action.value, 100000);
  const big = L.captureLine(group({ highest: 7200000, shown: false, hidden_reason: { kind: "threshold", minimum: 10000000 } }), profile);
  assert.equal(big.action.value, 5000000);
  const all = L.captureLine(group({ highest: 50000, shown: false, hidden_reason: { kind: "threshold", minimum: 100000 } }), profile);
  assert.deepEqual([all.action.type, all.action.value], ["show-from", 0]);
  const filtered = L.captureLine(group({ shown: false, hidden_reason: { kind: "filter", filter: "tiers" } }), profile);
  keep(filtered.status);
  assert.equal(filtered.status, "Hidden by your tier filter.");
  assert.equal(filtered.action.type, "reset-filters");
  assert.equal(L.captureLine(group({ shown: false, hidden_reason: { kind: "untracked" } }), profile).action, null);
});

test("emptyState: every branch", () => {
  const rows = fixture.rows;
  const list = L.buildList(rows, "3005", profile, {});
  const states = [
    L.emptyState(null, profile, { entries: [] }, rows, {}),
    L.emptyState("Caerleon", profile, list, rows, {}),
    L.emptyState("Caerleon", { ...profile, tiers: [4] }, { entries: [] }, rows, {}),
    L.emptyState("Caerleon", profile, { entries: [] }, rows, {}),
    L.emptyState("Caerleon", { ...profile, min_bm_price: 1e8 }, { entries: [] }, rows, { busy: true }),
  ];
  for (const s of states) keep(s.title, s.text);
  assert.equal(states[0].title, "Choose a city to shop in");
  assert.match(states[1].title, /^You have checked everything worth at least 100k in Caerleon$/);
  assert.equal(states[2].action, "reset-filters");
  assert.equal(states[2].text, "Active filters: Tier T4.");
  assert.match(states[3].title, /to check in Caerleon right now$/);
  assert.equal(states[3].action, null);
  assert.equal(states[4].title, "Finding Black Market orders worth at least 100M…");
});

test("no negative numbers anywhere", () => {
  // Loss cases on top of every text collected above.
  const cape = find("T6_CAPEITEM_FW_FORTSTERLING", 3);
  keepVerdict(L.typedVerdict(cape, 699981, "3005", profile, "Caerleon"));
  keepDecision(L.decision(cape, "3005", profile, "Caerleon"));
  keep(L.priceNote(cape, quote(cape, "3005")).text);
  for (const r of fixture.rows)
    for (const city of ["3005", "3008"]) {
      keepDecision(L.decision(r, city, profile, CITY[city]));
      const q = quote(r, city);
      if (q) keep(L.priceNote(r, q).text);
    }
  assert.ok(texts.length > 40, "collected " + texts.length + " texts");
  const negative = /(^|[^\w])[-−]\d/;
  for (const t of texts) assert.doesNotMatch(t, negative, t);
});

console.log("PASS: " + passed + " groups of Black Market rules.");
