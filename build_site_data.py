"""
Build compact JSON files for the website.

1. site/data.json — occupations with AI exposure scores (existing)
2. site/industries.json — industry/business data with disruption risk (new)

Reads yrker.csv, scores.json, agent_scores.json, nav_data.json (optional),
ssb_business_data.json, and industry_scores.json.

Usage:
    uv run python build_site_data.py
"""

import csv
import json
import os
import re

from occupations import load_occupations

# qa_agents.py appends "[QA-justert fra N av MODEL: reason]" to rationales it corrects.
QA_NOTE = re.compile(r"\s*\[QA-justert fra (\d+) av [^:\]]+: (.*)\]\s*$", re.S)


def split_qa_note(rationale):
    """Return (rationale, previous_score) — for QA-corrected scores the QA reason
    replaces the original rationale, which argued for the old score."""
    if not rationale:
        return rationale, None
    m = QA_NOTE.search(rationale)
    if not m:
        return rationale, None
    return m.group(2).strip(), int(m.group(1))


def load_vacancy_data():
    """Load NAV vacancy data. Returns dict of STYRK code → vacancy count."""
    if not os.path.exists("nav_data.json"):
        print("  No nav_data.json found — skipping vacancy data.")
        return {}

    with open("nav_data.json", encoding="utf-8") as f:
        ndata = json.load(f)

    vacancies = {}
    for code, entry in ndata.items():
        vacancies[code] = entry.get("vacancies", 0)

    print(f"  Vacancy data for {len(vacancies)} STYRK codes")
    return vacancies


PROFILE_FIELDS = ("women_share", "growth_10y", "age_55_share", "age_under_40_share")


def load_profile():
    """SSB profile per STYRK code and per region (fetch_ssb_profile.py), or empty."""
    if not os.path.exists("ssb_profile.json"):
        print("  No ssb_profile.json found — skipping sex, age, growth and regions.")
        return {}, {}, {}
    with open("ssb_profile.json", encoding="utf-8") as f:
        profile = json.load(f)
    return profile.get("occupations", {}), profile.get("regions", {}), profile.get("years", {})


def group_exposure(data):
    """National employment-weighted exposure per STYRK main group (0 and 3 merged,
    as in SSB's regional tables)."""
    group_sum, group_jobs = {}, {}
    for d in data:
        code = d.get("_styrk") or ""
        if not code or d.get("exposure") is None or not d.get("jobs"):
            continue
        g = "3_01-03" if code[0] in "03" else code[0]
        group_sum[g] = group_sum.get(g, 0) + d["exposure"] * d["jobs"]
        group_jobs[g] = group_jobs.get(g, 0) + d["jobs"]
    return {g: group_sum[g] / group_jobs[g] for g in group_sum}


# STYRK main groups counted as office and knowledge work: managers, professionals,
# technicians (incl. armed forces, merged by SSB) and clerks. Fixed on purpose: a
# score threshold changes which groups are counted every time the scores change.
KNOWLEDGE_GROUPS = ("1", "2", "3_01-03", "4")


def build_regions_json(data, regions, years):
    """Estimate AI exposure per county and municipality from its occupational mix.

    SSB publishes employment by municipality only for STYRK main groups, so each
    region gets the national employment-weighted exposure of each main group,
    weighted by how many residents work in that group. This shows how the mix
    of jobs differs between places, not differences within an occupation.
    """
    if not regions:
        return
    group_exp = group_exposure(data)

    out = []
    for code, r in regions.items():
        known = {g: n for g, n in r["by_group"].items() if g in group_exp}
        total = sum(known.values())
        if total < 200:
            continue
        exposure = sum(group_exp[g] * n for g, n in known.items()) / total
        knowledge = sum(n for g, n in known.items() if g in KNOWLEDGE_GROUPS) / total
        out.append({"code": code, "name": r["name"].split(" - ")[0], "level": r["level"],
                    "employed": int(total), "exposure": round(exposure, 2),
                    "share_knowledge_groups": round(knowledge, 3)})
    out.sort(key=lambda x: -x["exposure"])
    with open("site/regions.json", "w", encoding="utf-8") as f:
        json.dump({"year": years.get("region_year"), "group_exposure": {g: round(v, 2) for g, v in sorted(group_exp.items())},
                   "regions": out}, f, ensure_ascii=False)
    print(f"Wrote {len(out)} regions to site/regions.json")


def industry_exposure(styrk, group_exp):
    """Bottom-up exposure for an industry: its occupational mix (SSB, main groups)
    weighted by each group's national exposure from the current occupation scores."""
    known = {g: v for g, v in styrk.items() if v > 0 and (g in group_exp or g in "03" and "3_01-03" in group_exp)}
    total = sum(known.values())
    if not total:
        return None
    return round(sum(group_exp.get(g, group_exp.get("3_01-03")) * v for g, v in known.items()) / total, 1)


def build_industries_json(group_exp):
    """Build site/industries.json from SSB business data and industry scores."""
    if not os.path.exists("ssb_business_data.json"):
        print("  No ssb_business_data.json found — skipping industries.json.")
        return

    with open("ssb_business_data.json", encoding="utf-8") as f:
        bdata = json.load(f)

    # Load LLM industry scores if available
    industry_scores = {}
    if os.path.exists("industry_scores.json"):
        with open("industry_scores.json", encoding="utf-8") as f:
            for entry in json.load(f):
                industry_scores[entry["nace"]] = entry
        print(f"  Loaded LLM scores for {len(industry_scores)} industries")
    else:
        print("  No industry_scores.json found — using bottom-up exposure only.")

    industries = []
    for ind in bdata.get("industries", []):
        nace = ind["nace"]

        entry = {
            "nace": nace,
            "name": ind["name"],
            "exposure_weighted": industry_exposure(ind.get("styrk_distribution", {}), group_exp),
            "employed_thousands": ind.get("employed_thousands"),
            "enterprises": ind.get("enterprises"),
            "revenue_mnok": ind.get("revenue_mnok"),
            "establishments": ind.get("establishments"),
            "small_pct": ind.get("small_pct"),
        }

        # Add LLM scores if available
        score = industry_scores.get(nace, {})
        if score:
            entry["disruption_risk"] = score.get("disruption_risk")
            entry["rationale"] = score.get("rationale")
            for key in ("most_exposed", "least_exposed", "horizon", "confidence", "spread"):
                if score.get(key) is not None:
                    entry[key] = score[key]
        else:
            # Fallback: use bottom-up exposure as proxy for disruption risk
            entry["disruption_risk"] = entry["exposure_weighted"]
            entry["rationale"] = None

        # Compute top occupations from STYRK distribution
        styrk = ind.get("styrk_distribution", {})
        if styrk:
            top = sorted(styrk.items(), key=lambda x: x[1], reverse=True)[:3]
            entry["top_styrk"] = [
                {"code": code, "employed_thousands": emp}
                for code, emp in top
                if emp > 0
            ]

        industries.append(entry)

    # Sort by disruption risk descending
    industries.sort(key=lambda x: x.get("disruption_risk") or 0, reverse=True)

    output = {
        "industries": industries,
        "totals": bdata.get("totals", {}),
    }

    os.makedirs("site", exist_ok=True)
    with open("site/industries.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False)

    print(f"Wrote {len(industries)} industries to site/industries.json")
    high_risk = [i for i in industries if (i.get("disruption_risk") or 0) >= 6]
    print(f"  High risk (>=6): {len(high_risk)} industries")


def main():
    # Load AI exposure scores
    with open("scores.json", encoding="utf-8") as f:
        scores_list = json.load(f)
    scores = {s["slug"]: s for s in scores_list}

    # Load CSV stats
    with open("yrker.csv", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    # Load supplementary data. (Student trends in students_data.json are only
    # available per fagfelt — too coarse per occupation — so they are not merged.)
    vacancies = load_vacancy_data()

    # Load STYRK code mapping for vacancy lookups
    styrk_lookup = {}
    for y in load_occupations():
        if y["styrk08"]:
            styrk_lookup[y["slug"]] = y["styrk08"]

    profile, regions, years = load_profile()

    # Load agent autonomy scores
    agent_scores = {}
    if os.path.exists("agent_scores.json"):
        with open("agent_scores.json", encoding="utf-8") as f:
            for entry in json.load(f):
                agent_scores[entry["slug"]] = entry
        print(f"  Agent autonomy scores for {len(agent_scores)} occupations")
    else:
        print("  No agent_scores.json found — skipping agent autonomy.")

    # Merge
    data = []
    for row in rows:
        slug = row["slug"]
        score = scores.get(slug, {})
        agent = agent_scores.get(slug, {})
        category = row["category"]
        agent_rationale, agent_qa_from = split_qa_note(agent.get("rationale"))

        entry = {
            "title": row["title"],
            "slug": slug,
            "category": category,
            "pay": int(row["median_pay_annual"]) if row["median_pay_annual"] else None,
            "jobs": int(row["num_employed"]) if row["num_employed"] else None,
            "education": row["education"],
            "exposure": score.get("exposure"),
            "exposure_rationale": score.get("rationale"),
            "agent_autonomy": agent.get("agent_autonomy"),
            "agent_rationale": agent_rationale,
            "url": row.get("url", ""),
        }

        # What SSB actually counts: everyone in the STYRK code. "jobs" above is this
        # total split evenly between our occupations, and only a weight for sums.
        if row["num_employed"]:
            entry["code_name"] = row["code_name"]
            entry["code_jobs"] = int(row["code_employed"])
            entry["code_occupations"] = int(row["code_occupations"])

        elif row["code_employed"]:
            # A whole STYRK main group (GROUP_STYRK in occupations.py), without weight
            entry["group_name"] = row["code_name"]
            entry["group_jobs"] = int(row["code_employed"])

        # Half of the employees in the code earn between these two (SSB quartiles)
        if row["p25_pay_annual"] and row["p75_pay_annual"]:
            entry["pay_p25"] = int(row["p25_pay_annual"])
            entry["pay_p75"] = int(row["p75_pay_annual"])

        if agent_qa_from is not None:
            entry["agent_qa_from"] = agent_qa_from

        # Who works in the occupation (SSB, matched on the occupation's STYRK code)
        prof = profile.get(row.get("styrk_code") or "", {})
        for key in PROFILE_FIELDS:
            if key in prof:
                entry[key] = prof[key]

        # Add vacancy count from NAV data (match via STYRK codes)
        if vacancies and slug in styrk_lookup:
            vac_count = 0
            for code in styrk_lookup[slug]:
                vac_count += vacancies.get(code, 0)
            if vac_count > 0:
                entry["vacancies"] = vac_count

        entry["_styrk"] = row.get("styrk_code") or ""
        data.append(entry)

    os.makedirs("site", exist_ok=True)
    build_regions_json(data, regions, years)
    data_with_styrk = [dict(e) for e in data]
    for entry in data:
        del entry["_styrk"]
    with open("site/data.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)

    print(f"Wrote {len(data)} occupations to site/data.json")
    total_jobs = sum(d["jobs"] for d in data if d["jobs"])
    print(f"Total jobs represented: {total_jobs:,}")
    with_agent = sum(1 for d in data if d.get("agent_autonomy") is not None)
    with_vac = sum(1 for d in data if d.get("vacancies"))
    print(f"With agent autonomy: {with_agent}")
    print(f"With vacancy data: {with_vac}")
    print(f"With SSB profile (sex/age/growth): {sum(1 for d in data if 'women_share' in d)}")

    # Build industries data
    print("\nBuilding industries data...")
    build_industries_json(group_exposure(data_with_styrk))


if __name__ == "__main__":
    main()
