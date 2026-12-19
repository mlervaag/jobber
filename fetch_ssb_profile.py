"""
Fetch who works in each occupation and where, from SSB StatBank.

Adds three aspects the site did not have:

- Table 12542 (employed by occupation, sex, year): share of women, and the
  change in employment over the last ten years.
- Table 11658 (employees by occupation, sex and age, quarterly): share aged
  55 or older (many will retire before AI changes the job much) and share
  under 40.
- Table 11619 (employed by municipality of residence and STYRK main group):
  lets the site estimate AI exposure for each county and municipality from its
  occupational mix.

Writes ssb_profile.json:
    {"occupations": {styrk4: {...}}, "regions": {region_code: {"name", "level", "by_group": {main_group: n}}},
     "years": {...}}

Usage:
    uv run python fetch_ssb_profile.py
    uv run python fetch_ssb_profile.py --force
"""

import argparse
import json
import os

from fetch_ssb import fetch_table, parse_jsonstat2

OUTPUT_FILE = "ssb_profile.json"

def q(code, values, filt="item"):
    return {"code": code, "selection": {"filter": filt, "values": values}}


def latest_years(table_id, n):
    """The n latest values of the time dimension, oldest first."""
    import httpx
    meta = httpx.get(f"https://data.ssb.no/api/v0/no/table/{table_id}", timeout=60).json()
    tid = next(v for v in meta["variables"] if v["code"] == "Tid")
    return tid["values"][-n:]


def fetch_sex_and_growth():
    print("Fetching employment by occupation, sex and year (SSB table 12542)...")
    years = latest_years("12542", 11)
    first, last = years[0], years[-1]
    result = fetch_table("12542", {
        "query": [
            q("Yrke", ["*"], "all"),
            q("Kjonn", ["0", "2"]),
            q("ArbeidsTidRen", ["P000-100"]),  # "I alt"
            q("ContentsCode", ["Lonnstakere"]),
            q("Tid", [first, last]),
        ],
        "response": {"format": "json-stat2"},
    })
    rows = parse_jsonstat2(result)
    totals = {(r["Yrke"], r["Kjonn"], r["Tid"]): r["value"] or 0 for r in rows}

    out = {}
    codes = {r["Yrke"] for r in rows if len(r["Yrke"]) == 4 and r["Yrke"].isdigit()}
    for code in codes:
        all_last = totals.get((code, "0", last), 0)
        women_last = totals.get((code, "2", last), 0)
        all_first = totals.get((code, "0", first), 0)
        entry = {}
        if all_last >= 50:
            entry["women_share"] = round(women_last / all_last, 3)
        if all_first >= 200 and all_last >= 200:
            entry["growth_10y"] = round(all_last / all_first - 1, 3)
        if entry:
            out[code] = entry
    print(f"  {len(out)} occupation codes, {first}–{last}")
    return out, {"sex_year": last, "growth_from": first, "growth_to": last}


def fetch_age():
    print("Fetching employees by occupation and age (SSB table 11658)...")
    quarter = latest_years("11658", 1)[0]
    result = fetch_table("11658", {
        "query": [
            q("Kjonn", ["0"]),
            q("Alder", ["999D", "0-39", "55+"]),
            q("Yrke", ["*"], "all"),
            q("ContentsCode", ["Lonsstakere"]),
            q("Tid", [quarter]),
        ],
        "response": {"format": "json-stat2"},
    })
    counts = {}
    for r in parse_jsonstat2(result):
        counts[(r["Yrke"], r["Alder"])] = r["value"] or 0
    out = {}
    for (code, age), n in counts.items():
        if age != "999D" or not (len(code) == 4 and code.isdigit()) or n < 100:
            continue
        out[code] = {
            "age_55_share": round(counts.get((code, "55+"), 0) / n, 3),
            "age_under_40_share": round(counts.get((code, "0-39"), 0) / n, 3),
        }
    print(f"  {len(out)} occupation codes, {quarter}")
    return out, {"age_quarter": quarter}


def fetch_regions():
    """Employed by place of residence and STYRK main group, for counties and
    municipalities. Only main groups (1 digit) are published at this level, so
    regional exposure is an estimate from the occupational mix."""
    print("Fetching employment by municipality and main occupation group (SSB table 11619)...")
    import httpx
    meta = httpx.get("https://data.ssb.no/api/v0/no/table/11619", timeout=60).json()
    region_var = next(v for v in meta["variables"] if v["code"] == "Region")
    names = dict(zip(region_var["values"], region_var["valueTexts"]))
    year = next(v for v in meta["variables"] if v["code"] == "Tid")["values"][-1]
    result = fetch_table("11619", {
        "query": [
            q("Region", ["*"], "all"),
            q("Kjonn", ["0"]),
            q("Alder", ["15-74"]),
            q("Yrke", ["*"], "all"),
            q("ContentsCode", ["Lonnstakere"]),
            q("Tid", [year]),
        ],
        "response": {"format": "json-stat2"},
    })
    regions = {}
    for r in parse_jsonstat2(result):
        code, group, n = r["Region"], r["Yrke"], r["value"]
        if not n or group == "0-9" or code == "0":
            continue
        entry = regions.setdefault(code, {"name": names.get(code, code),
                                          "level": "fylke" if len(code) == 2 else "kommune",
                                          "by_group": {}})
        entry["by_group"][group] = n
    # Drop regions that no longer exist (no employment in the latest year)
    regions = {c: r for c, r in regions.items() if sum(r["by_group"].values()) > 0}
    n_f = sum(1 for r in regions.values() if r["level"] == "fylke")
    print(f"  {n_f} counties and {len(regions) - n_f} municipalities, {year}")
    return regions, {"region_year": year}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if os.path.exists(OUTPUT_FILE) and not args.force:
        print(f"{OUTPUT_FILE} exists — use --force to refetch.")
        return

    sex, y1 = fetch_sex_and_growth()
    age, y2 = fetch_age()
    regions, y3 = fetch_regions()
    occupations = {}
    for code in set(sex) | set(age):
        occupations[code] = {**sex.get(code, {}), **age.get(code, {})}

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump({"years": {**y1, **y2, **y3}, "occupations": dict(sorted(occupations.items())),
                   "regions": regions}, f, ensure_ascii=False, indent=1)
    print(f"Wrote {OUTPUT_FILE}: {len(occupations)} occupation codes, {len(regions)} counties")


if __name__ == "__main__":
    main()
