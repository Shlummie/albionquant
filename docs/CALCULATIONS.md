# How Siphoned calculates

This page explains every number Siphoned shows. All figures are **planning estimates**: Siphoned never places orders, and no price it shows is a promise that an order still exists when you arrive.

## Prices, timestamps and labels

- **Your scans** come from the Albion Data Client running on your PC. They show the orders you looked at, with the time you saw them. Only these carry order quantities you have actually seen.
- **Public prices** come from the Albion Online Data Project API (other players' uploads). They have prices and dates but no reliable quantity.
- Each market side (best buy order, cheapest sell listing, Black Market order) is chosen separately. **Your own price always wins**: a Data Client scan or a price you typed is used however old it is, and its age is shown, so an old one asks you to look again in game. A public price is used only for a side you never scanned yourself.
- Every price keeps its **original observation time**. A download made a minute ago does not make a three-hour-old price fresh.
- A public price of zero, or the API's "year 0001" date, means "no data", never "free".
- Labels:
  - **Confirmed** — sized from order quantities you scanned and that are still within your quote-age limit.
  - **Estimate** — built from public prices or public order-book snapshots. Quantities come from your cash, focus, volume limits and settings, not from known orders.
  - **Price comparison / reference** — prices are too old or a sizing input is missing. Shown for orientation only, never as a trade plan.

Fees used everywhere (Albion rules): placing a buy or sell order costs a **2.5% setup fee**; every sale pays **sales tax** (4% with Premium, 8% without). Buying from a sell listing or selling into a buy order has no setup fee.

## Siphoned Energy

The dashboard no longer shows Energy screens. These rules still apply to the Energy data saved in `data` (download it from **Records → Download → Energy records**).

### Three trading methods

| Method | Buy | Sell | Setup fees |
|---|---|---|---|
| Buy now, sell now | Cheapest sell listing (source city) | Highest buy order (destination) | none; sales tax and travel apply |
| Buy now, list | Cheapest sell listing | Your sell order, one tick under the cheapest listing | sell order |
| Buy & sell orders | Your buy order, one tick over the best buy order | Your sell order, one tick under the cheapest listing | buy and sell orders |

Six cities (Bridgewatch, Fort Sterling, Lymhurst, Martlock, Thetford, Brecilien) give 30 cross-city and 6 same-city pairs per method: 108 scenarios. Same-city trades have zero travel. A crossed or locked same-city book is rejected. Your own matching orders are not out-bid and are excluded from the liquidity you can trade against. Routes are alternatives for the same money: do not add their quantities.

### Quantity, cash and profit

For quantity `q`, buy price `b`, sale price `s`, setup rates `fb`/`fs` (0 when not used), sales tax `t`, travel `T` and price buffer `u`:

```text
Cash required        = q × b × (1 + fb) + q × s × fs + T
Profit before buffer = q × s × (1 − t − fs) − q × b × (1 + fb) − T
Price buffer         = q × s × u
Profit after buffer  = profit before buffer − price buffer
Return               = profit after buffer / cash required
```

Quantity is rounded down after every limit:

- **Cash:** `min(free silver, cash budget) − cash budget × reserve fraction`, minus travel and setup fees. Free silver already excludes silver held in your buy orders.
- **Energy limit:** maximum Energy minus everything you own (listed units included) and pending buy units on this server.
- **Immediate trades:** only the quantity seen at the best price.
- **Waiting orders:** expected turnover: your own sales-per-day estimate first, then your timestamped logged sales, then your share of fresh public history. Missing history never invents volume.

### Ranking

Routes that pass every limit ("ready") come first, ordered by profit after buffer. Below them come reference comparisons whose prices are all inside your quote-age limit, then references built on older prices, each ordered by margin per Energy. Ties go to the route whose oldest required price is youngest.

### Market maker (quote both sides in one city)

Best bid = highest buy order; best ask = cheapest sell listing; midpoint = `(bid + ask) / 2`. To lead both sides your buy must be above the best bid and below the best ask, and your sell must be below the best ask and above the best bid.

| Pricing method | Calculation |
|---|---|
| Beat both market prices | best bid + your buy step; best ask − your sell step |
| Tightest profitable spread | narrowest tick-aligned pair around the chosen centre that clears fees, buffer, minimum margin and return target while improving both sides; otherwise "no quote" with a reference pair |
| Spread around fair value | your centre and spread, rounded outward to ticks |
| Spread from volatility | `2 × centre × daily volatility × multiplier × √horizon days`, widened to the fee/margin floor if needed |
| Enter prices | your prices, checked against the same rules |

The centre is the market midpoint, the historical fair value, or your manual price.

```text
Net margin per Energy = s × (1 − t − fs − u) − b × (1 + fb)
Cash per new cycle    = b × (1 + fb) + s × fs
```

**Turnover sizing** uses the demand/holding-period cap. **Capital sizing** buys as much as free silver allows after the reserve and both setup fees (it may take long to fill). **Sell existing stock** lists owned, unlisted Energy and only needs cash for the sell setup fee.

### Fair value and volatility

Over the selected number of completed UTC days (default 28, 1–365):

```text
Fair value       = Σ(daily average price × daily volume) / Σ(daily volume)
Daily return     = ln(today's average / yesterday's average)
Daily volatility = sample standard deviation of the daily returns
```

Only adjacent complete days with volume create returns; missing days are not filled in. At least three returns are needed. Public daily data wins over local captures for the same day, and hourly and six-hour captures are never counted twice. The public history covers sell-order activity only, so this volatility is a daily-average proxy, not intraday risk.

## Leather refining (hide → leather)

### Recipes and game data

Checked against ao-bin-dumps commit `1a469e53de028c5f85cdd80505f10cbd0a2515cf`: 27 recipes (T2, T3, and T4–T8 at .0–.4). Hide per leather: T2 1, T3 2, T4 2, T5 3, T6 4, T7 5, T8 5, plus one lower-tier leather (T4 enchanted uses plain T3 leather; T5+ uses the lower tier of the same enchantment).

```text
Return without focus = P / (1 + P)
Return with focus    = (P + 0.59) / (1 + P + 0.59)
Station fee / leather = item value × 0.1125 × usage fee per 100 nutrition / 100   (T3–T8; T2 is free)
Efficiency           = 30 × (sum of your five T4–T8 refiner levels) + 250 × (level of this tier)
Focus / leather      = base focus × 2^(−efficiency / 10000)
Batch focus          = ceiling(batch leather × focus per leather)
```

`P` is the production bonus: 18% in every city, +40% for leather in Martlock, plus the confirmed daily hide bonus (COMMON_HIDE +10%, RARE_HIDE +20%) while it is active. A city override replaces the city's bonus. A blank station fee means "unknown" and blocks refining in that city; `0` means a free station.

### Profit and ranking

Each plan is one refining pass: buy hide and lower-tier leather at the cheapest listings in one city, refine (with focus), sell the leather into the highest buy order at the destination, and by default sell the expected returned materials into buy orders in the refining city.

```text
Cash profit     = leather sale after tax + returned-material sales after tax
                  − materials − station fee − transport
Ranked profit   = cash profit − price buffer
Focus value     = ranked profit − max(0, ranked profit of the same batch without focus)
Silver / focus  = focus value / batch focus
```

Plans are ranked by **silver per focus**: the extra silver that spending focus earns compared with your best alternative without focus (refining without focus, or not refining at all). Version 4.0 corrected this: earlier versions credited focus with the return-rate gain even when refining without focus would lose silver, which overstated some plans.

Batch size is the smallest of: your focus, your silver, the maximum share of daily sales for every leg, observed best-price depth (confirmed plans), your load limit and the batch cap. Plans fail when a price is older than its limit, history is thin or too volatile, a station fee is unknown, or the profit is negative; failed plans are listed with their reasons and never shown as a recommendation.

## Caerleon Black Market

```text
Estimated profit per item = Black Market buy order × (1 − sales tax − buffer)
                            − cheapest city sell listing − transport per item

net                        = Black Market buy order × (1 − sales tax − buffer) − transport per item
Buy at most (max_buy)      = floor(min(net − minimum profit, net / (1 + minimum % of cost)))
                             (none when that is 0 or less)
```

There is no setup fee (you sell into an existing order) and no fee for buying from a listing. Item, tier, enchantment and quality must match; a higher-quality item can fill a lower-quality order, but estimates only compare the same quality. Per item, quality and city your own price always wins over public data, however old: the newest of your Data Client scans and typed checks is used (a typed check wins a tie), and public data only fills what you never saw yourself. The shortlist holds the 250 highest Black Market orders plus up to 250 more qualifying items ranked by estimated profit. Public data has no reliable quantity: confirm the order in game before buying.

"Buy at most" is the highest whole-silver city price at which the item still passes both of your limits: a listing at that price passes and one silver more fails. Only items whose Black Market order is at least *Black Market pays at least* (default 1,000,000) are listed. The search list for the city you shop in orders items by Black Market order, highest first, with orders older than your age limit last; items whose recent price in that city already fails your limits are not suggested. Scans fetch public city prices first for items with such an order whose prices are missing or older than 30 minutes.

Filters (tier, enchantment, item type, quality, minimum profit) apply before the shortlist is cut.

```text
Run, held item:  estimated profit = Black Market order now × (1 − sales tax − buffer) − price paid − transport
Run, sold item:  real profit      = (sale price × (1 − sales tax) − price paid − transport) × quantity
```

Upgrade route (targets .1–.3, same item and quality, bought in the city you shop in):

```text
materials(s → e)   = Σ for each step L = s+1 … e:  count × price of T{tier} material L
                     (L = 1 Runes, 2 Souls, 3 Relics; count per item from the game data)
cost               = price of the .s item + materials + Artifact Foundry fee × (e − s)
profit             = Black Market order × (1 − sales tax − buffer) − transport − cost
Buy the .s item at most = max_buy − materials − fee × (e − s)   (none when 0 or less)
```

The route passes on the same minimum profit and minimum % of cost as a direct buy, and only when the lower item and every material price are recent. It is an estimate unless the Black Market order, the lower item and every material price are your own fresh observations. .4 items cannot be reached by upgrading.

Buying several at once (Black Market order books from your Data Client):

```text
order value         = Σ order price × quantity
per unit            : profit = order level × (1 − sales tax − buffer) − listing − transport
                      take the unit while profit > 0 and profit ÷ listing ≥ minimum % of cost
                      (best order level and cheapest listing first)
plan passes         = total profit ≥ minimum profit   (for one item: the single-item rule)
At most X each      = highest per-item price that still earns at the lowest order level used
```

*Black Market pays at least* compares with max(highest order, order value). Public and typed prices count as one item of unknown quantity.

"Finish run and rescan" ignores every Black Market order observed before that moment (your captures, typed prices and public data) until it is seen again; city prices are kept.

## Portfolio and trade records

- **FIFO costs:** sales use the oldest purchase lots first. Unknown purchase costs stay unknown, and realized profit is marked incomplete instead of guessing.
- **Moves between cities** keep each lot's cost, original order and unknown-cost status. Travel is an expense at the source; a move creates no sale and no profit.
- **Orders** reserve silver or stock. Partial fills, repricing and cancellation are supported; setup fees are charged once and stay paid after a cancel.
- **Sale mails** captured from the Data Client change nothing until you review them. The dashboard's **Records → Sale mails** offers **Mark as counted** (keep the mail only; stock is already correct). Duplicate mails and retries are recognised and never booked twice.
- Every action carries a request id and the record's revision, so a double click, a retry or two open tabs cannot apply the same change twice.
