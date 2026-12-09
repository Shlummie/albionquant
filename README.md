# Siphoned

A local-first trading workspace for Albion Online on Windows. It finds profitable trades, suggests prices and quantities, and keeps your trade records, all on your own PC. It uses only the Python standard library.

| Tool | What it does |
|---|---|
| **Black Market** | High-value Caerleon Black Market buy orders compared with city listings: one list of what to buy now and what to check, a clear *Buy at most* price per item, and your run of bought items. |
| **Leather refining** | The best hide → leather plan for your focus, skills, station fees and city/daily bonuses, ranked by silver earned per focus point. |
| **Records** | Your finished Black Market runs and the sale mails captured from the game, with downloads of your saved data. |
| **Albion Multiboxer** | A separate window with live previews of all your Albion clients. Select a preview or press a hotkey to play that client, with Black Market opportunities beside it. |

Siphoned never places orders or plays for you. Every number is a planning estimate; see [How Siphoned calculates](docs/CALCULATIONS.md).

## Requirements

- Windows 10 or 11
- Python 3.10 or newer
- Optional: the [Albion Data Client](https://www.albion-online-data.com/client/) for your own live market scans and sale-mail capture (public prices work without it)
- Optional, only to build the multiboxer or a release ZIP: the [.NET SDK](https://dotnet.microsoft.com/download)

## Install

1. Install **Python 3.10 or newer** from [python.org](https://www.python.org/downloads/) (keep the default "py launcher" option).
2. Install the **Albion Data Client** from [albion-online-data.com/client](https://www.albion-online-data.com/client/). It is optional, but you need it for your own live market scans and for sale-mail capture.
3. Clone or download this repository into a folder of your own, ideally one that a cloud-sync tool such as OneDrive does not sync, for example `C:\Siphoned`. Alternatively build a release ZIP with `py -3 tools\build_release.py` (see *For developers*) and extract that.
4. Double-click **`Siphoned.bat`**, or run `py -3 -m siphoned` from the folder.

Siphoned starts **in the background**: a short window shows the dashboard address and closes by itself, and your browser opens the dashboard. Siphoned also starts the Albion Data Client in local-only mode and hides the client's own dashboard window (its tray icon still opens it). If the Data Client crashes, Siphoned starts it again. If you quit it from its tray icon, it stays off: open **Settings → Albion Data Client** (or select the game-data status at the bottom left of the dashboard), then **Start Data Client** (or **Stop Data Client**). Double-clicking `Siphoned.bat` again while Siphoned runs only opens the dashboard.

- **Stop Siphoned:** select **Stop Siphoned** at the bottom left of the dashboard, then select it again within 5 seconds. The Data Client stops too.
- **Start at Windows sign-in (optional):** in **Settings → Albion Data Client**, turn on *Start Siphoned in the background when I sign in to Windows*. Turn it off there too. It adds one entry for your Windows user only and opens nothing until you open the dashboard yourself.
- `Siphoned.pyw` starts Siphoned with no window at all; Windows sign-in uses it. Messages go to `data\siphoned.log`.

## Upgrade from an older version

Your settings, trades, refining profile, Black Market progress and captured prices are all in the `data` folder.

1. Stop the old Siphoned: close its window, or select **Stop** in its dashboard.
2. Extract the new ZIP to a **new** folder.
3. Copy the `data` folder from your old Siphoned folder into the new `Siphoned` folder (next to `Siphoned.bat`).
4. Double-click `Siphoned.bat` in the new folder. When everything looks right, delete the old folder.

Siphoned updates the database in place on first start and keeps every existing record. `start_albion_quant.bat` is replaced by `Siphoned.bat`. If the dashboard opens on a different address than before, browser-only preferences (theme, last screen, chosen shop city) start fresh once.

## Using Siphoned

The dashboard is made for a wide window, for example full screen on a second monitor beside the game. The menu on the left has the three tools and **Settings**; below it, the game-data status (*Live game data*, *No new game data*, *No game data yet*) shows when Siphoned last received anything from the Data Client. Lists sit on the left and the selected item's details on the right; each item shows one main button for the next step. Lists show short numbers (18.8M); hover a number, or select the row, for the exact value. Losses are written as words ("loses 120,000", "1,200,000 over your limit"), never as negative numbers.

- **Black Market → Find items**: choose where you shop (*Shop in*) and the smallest order worth your time (*Pays at least* 100k / 1M / 5M / 10M). Narrow the list with **Min. profit**, **Tier**, **Enchantment**, **Item type** and **Quality** (saved per game server; **Reset filters** brings everything back) or type a name into *Find an item*. One list holds every item, in groups: **Buy now** (a recent price in your city passes your limits, most profit first), **To check** (no recent price yet, biggest Black Market order first), **Done in <city>** and **Too expensive** (both folded). Select a column title to sort by it instead. The detail on the right leads with **Buy at most X**. Press **Copy name** and open the item in Albion's market: with the Data Client running, Siphoned reads the listings and answers by itself ("buy it, about X profit" or "too expensive"). Without the Data Client, type the cheapest listing you see and press **Check**. If you buy, press **I bought this** (quantity and price paid); otherwise **Next item** (or **Skip**) copies the next item to check. A message with **Undo** lets you take it back. Your progress is saved per city; **Reset <city>** in the *Done* group starts that city over (select it twice).
- **Black Market upgrades**: for every .1–.3 item, Siphoned also prices buying a lower enchantment of the same item and quality in your city and upgrading it at the Artifact Foundry: Runes take it to .1, Souls to .2, Relics to .3, always of the item's own tier (.4 cannot be reached this way). When the item itself is not cheap enough, the detail says for example *No cheap 8.2? Buy an 8.1 for at most X, then upgrade it with 384 Elder's Souls (about Y in Caerleon)*, with **I bought the 8.1**. With the Data Client running, the lower-enchant listings you see in the same market search count too. If a material price is missing, the detail names the material and offers **Copy** for its name. A purchase through an upgrade records the upgraded item at its full cost, and the Run tab reminds you to upgrade it before selling. If the Artifact Foundry charges you a fee, enter it in **Settings → Black Market**.
- **Black Market: buying several at once**: when your Data Client sees a Black Market order for many items (for example 240 T5 bags), Siphoned matches the order levels (best first) against the city's sell listings (cheapest first) and buys while each item still earns something. The detail shows *Buy up to 240, at most X each*, with the total profit once the Data Client has counted the city listings, and the Black Market order book. *Pays at least* and the order of the list use the whole order's value (price × quantity), so a big order of cheap items ranks like one expensive item. *I bought this* fills in the quantity and average price. Public and typed prices have no quantity: they count as one item.
- **Black Market: just seen in game**: under the filters, a short line names what your Data Client saw at the Black Market in the last 10 minutes and whether it is in your list. If it is hidden (for example, it pays less than your *Pays at least* minimum), the line says why and offers a fix such as **Show from 100k**.
- **Black Market → Run**: everything you bought and still hold, what each item should sell to the Black Market for now (with its age), the estimated profit, and **Sold** to record the sale price and your real profit. **Remove** takes a purchase out by mistake; the message that follows offers **Undo**, which puts it back unchanged. **Finish run and rescan** (select it twice) keeps unsold items in a new run, clears your checked items, forgets Black Market orders seen before now and scans again; then open the Black Market in Caerleon so the Data Client sees today's orders. Finished runs are listed under **Records**.
- **Leather refining**: enter *Focus to spend* and *Silver to spend* at the top (they save by themselves). The list shows the best plan per leather, most silver per focus first; the detail gives the steps (buy, refine, sell), the profit, the silver needed and a full breakdown. Leathers with no plan are folded under **No plan**, with the reason. Station fees, skills, cities, the daily bonus and other limits are in **Settings → Leather refining**. **Refresh prices** downloads public prices again (at most every few minutes).
- **Records**: **Black Market runs** lists finished runs and their profit. **Sale mails** lists the sold-item mails the Data Client captured when you opened them in game; **Mark as counted** marks a new one as already accounted for. **Download** saves your sale mails, your Energy records and your leather profile as JSON.
- **Settings**: game server, theme (dark or light), the Albion Data Client, Black Market limits and cities, and the leather refining profile. Each form has its own **Save**.

The Energy screens (routes, market maker, My trading) and the separate *All saved records* page were removed from the dashboard. Your Energy records stay in the `data` folder and can still be downloaded from **Records → Download → Energy records**.

**Estimate vs confirmed.** "Confirmed" means sized from orders you scanned yourself that are still fresh. "Estimate" means public prices with no known quantity. Old prices appear only as price comparisons. Always check quantity, quality and travel risk in Albion before you buy.

**Your own prices always win:** with the Data Client running, open the market in Albion and view the item's buy orders and sell listings. Siphoned then uses your scan for that market from that moment on, even after a newer public price arrives; public prices only fill markets you have never scanned. When your scan gets old, the screen says so: look again in game.

**Headless Black Market refresh:** `py -3 tools\bm_scan.py` re-checks the items that already have a public Black Market order in your local cache, through the public AODP API, and prints the current shortlist with each item's *Max buy*. It sends only public item IDs (nothing you captured or checked yourself), waits out public-API pauses together with the running Siphoned, and does not touch the game. Add `--loop` to refresh every five minutes (at least every 45 seconds with `--interval`), or `--show-all` to include rows that fail your saved filters. Exit codes: 0 refreshed, 1 nothing refreshed, 2 no database.

## Albion Multiboxer

Double-click **`AlbionMultiboxer.exe`** in the Siphoned folder. It needs no installation; Windows 10 and 11 already include the .NET Framework 4.8 it uses. Only one copy runs at a time. The release ZIP includes the program; from a source checkout, build it first with `dotnet build multiboxer\AlbionMultiboxer.csproj -c Release` (it finds the Siphoned folder by walking up from its own location).

- **Previews:** each running Albion client appears as a live preview, numbered 1–9 in the order the clients start. Double-click a caption to give the client a name (for example "Hauler · Caerleon").
- **Play a client:** select its preview, or press **Ctrl+Alt+1** … **Ctrl+Alt+9**. **Ctrl+Alt+PageDown** / **Ctrl+Alt+PageUp** go to the next / previous client, and **Ctrl+Alt+0** brings the multiboxer to the front. Change the keys in **Settings**.
- **Layouts** (top bar):
  - **Grid** — all previews side by side; the clients stay where they are. Good with the multiboxer on a second monitor.
  - **Stage** — the client you play is moved into the large area of the multiboxer window and the others show as a strip. Set Albion's display mode to **Windowed** first; a full-screen client is left alone. **Restore windows** (and closing the multiboxer) puts every moved client back.
  - **Picture-in-picture** — small always-on-top previews of the other clients in a corner of your game screen. Select one to switch. Corner, width and opacity are in **Settings**.
- **Black Market panel:** with Siphoned running, the right side lists the Black Market trades that pass your Siphoned filters, most profit first, for the game server selected in Siphoned, each with **Buy at most X** and the city. Select a row: the item name is copied and the client in *Paste into* comes to the front, so you can press **Ctrl+V** in the market search. If Siphoned is not running, select **Start Siphoned**.
- Settings and client names are saved in `data\multiboxer.json`.

**Albion's rules.** The multiboxer only shows windows, moves them and brings one to the front. It never sends keys or clicks to Albion, never reads the game's memory and never plays for you; you control every client yourself. Albion's [Terms and Conditions](https://albiononline.com/terms_and_conditions) (§ 11.2) allow several characters at the same time only when **every character has Premium**, and they must not cooperate or interact outside a city, hideout, personal island or guild island, fight together, or scout for each other. Sandbox Interactive has not approved any third-party window manager; use it at your own risk.

## Privacy

- `Siphoned.bat` starts the Albion Data Client with `-i` and `-p` set to `http://127.0.0.1:<port>/…` only, so your scans and sale mails go to Siphoned on this PC and **nowhere else**. If a Data Client is already running with any other destination (for example the public community upload), Siphoned stops it and starts a local-only one. If it cannot stop it, the window shows a privacy warning.
- Captures are filed under the game server selected in Settings, so switching servers needs no restart.
- Siphoned itself only downloads public prices from the Albion Online Data Project. It never uploads your captures, trades or settings.
- The dashboard only accepts requests from this PC.

## Troubleshooting

| Message or problem | What to do |
|---|---|
| "Siphoned needs Python 3.10 or newer" | Install Python from python.org and double-click `Siphoned.bat` again. |
| "Albion Data Client: not found" | Install the client, or start Siphoned with `Siphoned.bat --client "D:\path\albiondata-client.exe"`. Public prices keep working without it. |
| "PRIVACY WARNING: an Albion Data Client is running…" | Close that client (tray icon or Task Manager), then start Siphoned again. |
| Data folder is inside OneDrive | Works, but sync can briefly lock the database. Move the whole folder to e.g. `C:\Siphoned`. |
| No live prices | Make sure Albion and the Data Client run, then open the market pages in game. Some accounts receive encrypted market data the client cannot read. |
| Another program uses port 8790 | Nothing to do: Siphoned picks the next free port (up to 8829) and tells the Data Client. |
| The dashboard does not open after a double-click | Read `data\siphoned.log`. To see messages live instead, run `py -3 -m siphoned` in the Siphoned folder; that window stays open and closing it stops Siphoned. |

Options: `Siphoned.bat --help` lists `--no-client` (do not start or change the Data Client), `--port`, `--data-dir`, `--client` and `--no-browser`.

**Back up** by copying the `data` folder while Siphoned is closed. **Export** readable JSON from **Records → Download**.

## For developers

```text
Siphoned.bat          one-click launcher (python -m siphoned --background)
Siphoned.pyw          windowless launcher (Windows sign-in)
siphoned/             receiver, calculators and launcher (Python standard library only)
siphoned/web/         dashboard (vanilla HTML/CSS/JS)
tests/                unit, HTTP and UI tests
tools/                build_release.py, refresh_metadata.py, bm_scan.py
multiboxer/           Albion Multiboxer (C#, .NET Framework 4.8, no packages) and its tests
data/                 your database (never shipped)
```

Run the tests from the project folder:

```powershell
py -3 -m unittest discover -s tests
node tests\test_bm_logic.cjs
dotnet run --project multiboxer\tests\Multiboxer.Tests.csproj -c Release
```

Build the release ZIP with `py -3 tools\build_release.py` (written to `dist\`). It compiles `AlbionMultiboxer.exe`, so the [.NET SDK](https://dotnet.microsoft.com/download) must be installed on the build PC. After an Albion item update, refresh item names with `py -3 tools\refresh_metadata.py`.

Siphoned is an independent tool and is not affiliated with Sandbox Interactive or the Albion Online Data Project. Item names and game data belong to their owners.

## License

MIT. See [LICENSE](LICENSE).
