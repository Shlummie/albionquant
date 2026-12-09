"""Refresh public item names, numeric history IDs and Artifact Foundry upgrade costs after an
Albion update."""
import json
import os
import re
from pathlib import Path
from urllib.request import Request, urlopen


URL = "https://raw.githubusercontent.com/ao-data/ao-bin-dumps/master/formatted/items.json"
RAW_URL = "https://raw.githubusercontent.com/ao-data/ao-bin-dumps/master/items.json"
# Gear that can be upgraded; materials per level: .0→.1 runes, .1→.2 souls, .2→.3 relics.
UPGRADE_KINDS = ("weapon", "equipmentitem", "transformationweapon")
MATERIALS = {1: "RUNE", 2: "SOUL", 3: "RELIC"}


def download(url):
    with urlopen(Request(url, headers={"User-Agent": "Siphoned"}), timeout=120) as response:
        return json.load(response)


def as_list(value):
    return value if isinstance(value, list) else [] if value is None else [value]


def upgrade_counts(raw):
    """{base item id: materials per upgrade step} from the raw ao-bin-dumps items.json.

    Kept only when levels 1–3 each need exactly one material, T{tier}_RUNE/SOUL/RELIC of the
    item's own tier, all in the same count; anything else is skipped."""
    out = {}
    items = raw.get("items", {}) if isinstance(raw, dict) else {}
    for kind in UPGRADE_KINDS:
        for item in as_list(items.get(kind)):
            if not isinstance(item, dict):
                continue
            base = item.get("@uniquename")
            tier = re.match(r"^T([4-8])_", base or "")
            if not tier:
                continue
            levels = {}
            for enchantment in as_list((item.get("enchantments") or {}).get("enchantment")):
                if not isinstance(enchantment, dict):
                    continue
                resources = as_list((enchantment.get("upgraderequirements") or {}).get("upgraderesource"))
                levels[str(enchantment.get("@enchantmentlevel"))] = resources
            counts = set()
            for level, material in MATERIALS.items():
                resources = levels.get(str(level), [])
                expected = f"T{tier.group(1)}_{material}"
                if (len(resources) != 1 or not isinstance(resources[0], dict)
                        or resources[0].get("@uniquename") != expected):
                    break
                try:
                    counts.add(int(resources[0].get("@count")))
                except (TypeError, ValueError):
                    break
            else:
                if len(counts) == 1 and next(iter(counts)) > 0:
                    out[base] = counts.pop()
    return out


def main():
    rows = download(URL)
    if not isinstance(rows, list):
        raise ValueError("Unexpected metadata format; existing metadata was preserved.")
    items, by_index = {}, {}
    for row in rows:
        item_id = row.get("UniqueName")
        index = str(row.get("Index", ""))
        if not item_id:
            continue
        names = row.get("LocalizedNames") or {}
        items[item_id] = {"name": names.get("EN-US", item_id), "index": index}
        if index:
            by_index[index] = item_id
    if len(items) < 1000:
        raise ValueError("Metadata was unexpectedly small; existing file was preserved.")
    upgrades = upgrade_counts(download(RAW_URL))
    if len(upgrades) < 500:
        raise ValueError("Upgrade costs were unexpectedly few; existing file was preserved.")
    path = Path(__file__).resolve().parents[1] / "siphoned" / "metadata.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"source": URL, "items": items, "by_index": by_index,
                                     "upgrades_source": RAW_URL, "upgrades": upgrades},
                                    ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(temporary, path)
    print(f"Updated {len(items):,} items and {len(upgrades):,} upgrade costs. "
          "Restart Siphoned to use the new mapping.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(f"Metadata update failed: {exc}")
