"""
Combine data from utdanning.no, SSB wages, SSB employment, and STYRK categories
into a unified yrker.csv file.

For each occupation from utdanning.no, finds matching SSB data via STYRK-08 codes
and assigns a category from the STYRK hierarchy.

Usage:
    uv run python build_data.py
"""

import csv
import json
import re

from occupations import load_occupations


# Map common education keywords from utdanning.no to standardized levels.
# Order matters: the first keyword found wins, so higher levels come first.
EDUCATION_LEVELS = [
    ("doktorgrad", "Doktorgrad"),
    ("ph.d", "Doktorgrad"),
    ("master", "Master"),
    ("sivilingeniør", "Master"),
    ("siviløkonom", "Master"),
    ("cand.", "Master"),
    ("profesjonsstudi", "Master"),
    ("medisinstudi", "Master"),
    ("legespesialisering", "Master"),
    ("tannlegeutdanning", "Master"),
    ("femårig", "Master"),
    ("seksårig", "Master"),
    ("bachelor", "Bachelor"),
    ("høgskole", "Bachelor"),
    ("høyskole", "Bachelor"),
    ("universitet", "Bachelor"),
    ("fagbrev", "Fagbrev/fagskole"),
    ("fagskole", "Fagbrev/fagskole"),
    ("svennebrev", "Fagbrev/fagskole"),
    ("mesterbrev", "Fagbrev/fagskole"),
    ("lærling", "Fagbrev/fagskole"),
    ("yrkesfaglig", "Fagbrev/fagskole"),
    ("videregående", "Videregående"),
    ("vgs", "Videregående"),
    ("ingen formelle krav", "Ingen formelle krav"),
    ("ingen formell utdanning", "Ingen formelle krav"),
    ("ingen krav til formell utdanning", "Ingen formelle krav"),
    ("ingen utdanningskrav", "Ingen formelle krav"),
    ("ingen spesielle krav til utdanning", "Ingen formelle krav"),
    ("ingen offentlige krav", "Ingen formelle krav"),
    ("grunnskole", "Grunnskole"),
    # Weak signal ("kan ha høyere utdanning") — only used when nothing else matched
    ("høyere utdanning", "Bachelor"),
]

# Words that show a route through upper secondary, trade certificate or vocational
# college. When a text names such a route next to "høgskole" or "bachelor", higher
# education is one option and not a requirement, so the lower level applies.
VOCATIONAL_ROUTE = (
    "fagbrev",
    "svennebrev",
    "mesterbrev",
    "yrkesfaglig",
    "lærling",
    "fagskole",
    "opplæring i bedrift",
    "videregående nivå",
    "gjennom videregående opplæring",
)
HIGHER_LEVELS = {"Doktorgrad", "Master", "Bachelor"}

# Occupations where the keywords give the wrong level: they come from the text about
# further education or admission, not from the requirement for the occupation itself.
EDUCATION_OVERRIDES = {
    "adjunkt": "Bachelor",  # trade certificate only counts together with teacher training
    "yrkesfaglaerer": "Bachelor",  # same: teacher training on top of a trade certificate
    "grafisk-designer": "Fagbrev/fagskole",  # upper secondary, vocational college or degree
    "kunsthaandverker": "Fagbrev/fagskole",  # art college or four-year trade training
    "avloeser": "Ingen formelle krav",
    "e-sportsutoever": "Ingen formelle krav",
    "idrettsutoever": "Ingen formelle krav",
    "helsesekretaer": "Videregående",  # 3-year upper secondary + authorisation
}


# Manual category overrides for occupations without STYRK-08 codes.
# These 46 occupations from utdanning.no lack STYRK codes entirely,
# so we assign categories based on the nature of the work.
CATEGORY_OVERRIDES = {
    "animatoer": "Akademiske yrker",
    "apotektekniker": "Høyskoleyrker",
    "astronaut": "Akademiske yrker",
    "au-pair": "Salgs- og serviceyrker",
    "bistandsarbeider": "Akademiske yrker",
    "byggmontoer": "Håndverkere",
    "baatbygger": "Håndverkere",
    "droneoperatoer": "Høyskoleyrker",
    "e-sportsutoever": "Akademiske yrker",
    "eurytmist": "Akademiske yrker",
    "forretningsutvikler": "Ledere",
    "gestaltterapeut": "Høyskoleyrker",
    "gruender": "Ledere",
    "gr-nder": "Ledere",
    "husoekonom": "Salgs- og serviceyrker",
    "illustratoer": "Akademiske yrker",
    "industrioppmaaler": "Høyskoleyrker",
    "influenser": "Akademiske yrker",
    "kirkeverge": "Ledere",
    "kostoekonom": "Høyskoleyrker",
    "kulturskokelaerer": "Akademiske yrker",
    "kulturskolelaerer": "Akademiske yrker",
    "kurvmaker": "Håndverkere",
    "landbruksraadgiver": "Akademiske yrker",
    "lydkunstner": "Akademiske yrker",
    "lystekniker": "Høyskoleyrker",
    "massasjeterapeut": "Salgs- og serviceyrker",
    "modellbygger": "Håndverkere",
    "naprapat": "Høyskoleyrker",
    "obduksjonstekniker": "Høyskoleyrker",
    "orgelbygger": "Håndverkere",
    "osteopat": "Høyskoleyrker",
    "paleontolog": "Akademiske yrker",
    "planteviter": "Akademiske yrker",
    "profileringsdesigner": "Akademiske yrker",
    "prosjektleder": "Ledere",
    "redningsmann": "Salgs- og serviceyrker",
    "repslager": "Håndverkere",
    "sexolog": "Akademiske yrker",
    "skofagoperatoer": "Håndverkere",
    "skriftgransker": "Akademiske yrker",
    "studiekonsulent": "Kontoryrker",
    "stoettekontakt": "Salgs- og serviceyrker",
    "taksidermist": "Håndverkere",
    "terapeut": "Høyskoleyrker",
    "togleder": "Kontoryrker",
    "trebaatbygger": "Håndverkere",
    "videokunstner": "Akademiske yrker",
}


def classify_education(edu_text):
    """Map free-text education description to the level needed for the occupation.

    The highest level named wins, except that "Bachelor" gives way to a lower level
    when the text also describes a vocational route (see VOCATIONAL_ROUTE).
    """
    if not edu_text:
        return ""
    # A folk high school is not higher education, but the word contains "høgskole"
    lower = re.sub(r"folkeh[øo][gy]e?skole", "", edu_text.lower())
    level = next((lvl for kw, lvl in EDUCATION_LEVELS if kw in lower), "")
    if level == "Bachelor" and any(word in lower for word in VOCATIONAL_ROUTE):
        return next(
            (lvl for kw, lvl in EDUCATION_LEVELS if kw in lower and lvl not in HIGHER_LEVELS),
            level,
        )
    return level


def main():
    # Load all data sources
    occupations = load_occupations()

    with open("ssb_data.json", encoding="utf-8") as f:
        ssb_data = json.load(f)

    with open("styrk_categories.json", encoding="utf-8") as f:
        styrk_cats = json.load(f)

    print(f"Occupations: {len(occupations)}")
    print(f"SSB data entries: {len(ssb_data)}")
    print(f"STYRK categories: {len(styrk_cats)}")

    # First pass: find best STYRK code for each occupation
    occ_matches = []
    for occ in occupations:
        group = occ.get("styrk_group")
        styrk_codes = [group] if group else occ.get("styrk08", [])

        best_wage = None
        best_employed = None
        best_code = ""
        category = ""

        for code in sorted(styrk_codes, key=len, reverse=True):
            if code in ssb_data:
                entry = ssb_data[code]
                if best_wage is None and "median_annual" in entry:
                    best_wage = entry["median_annual"]
                    best_code = code
                if best_employed is None and "employed" in entry:
                    best_employed = entry["employed"]
                    if not best_code:
                        best_code = code

            if not category and code in styrk_cats:
                cat_entry = styrk_cats[code]
                category = cat_entry.get("major_group", cat_entry.get("name", ""))

            for length in [4, 3, 2]:
                parent = code[:length]
                if parent in ssb_data:
                    entry = ssb_data[parent]
                    if best_wage is None and "median_annual" in entry:
                        best_wage = entry["median_annual"]
                        if not best_code:
                            best_code = parent
                    if best_employed is None and "employed" in entry:
                        best_employed = entry["employed"]
                if not category and parent in styrk_cats:
                    cat_entry = styrk_cats[parent]
                    category = cat_entry.get("major_group", cat_entry.get("name", ""))

        # Fall back to manual category overrides for occupations without STYRK codes
        if not category:
            category = CATEGORY_OVERRIDES.get(occ.get("slug", ""), "")

        education = occ.get("education_level") or EDUCATION_OVERRIDES.get(occ["slug"]) or classify_education(occ.get("education", ""))

        occ_matches.append({
            "occ": occ,
            "best_code": best_code,
            "best_wage": best_wage,
            "best_employed": best_employed,
            "category": category,
            "education": education,
        })

    # Count how many occupations share each STYRK code (for splitting employment)
    from collections import Counter
    styrk_usage = Counter(m["best_code"] for m in occ_matches if m["best_code"])

    # Second pass: build rows, splitting employment evenly among shared codes
    rows = []
    matched_wages = 0
    matched_employment = 0

    for m in occ_matches:
        best_employed = m["best_employed"]
        best_code = m["best_code"]

        # Split employment evenly among occupations sharing the same STYRK code.
        # num_employed is a weight for sums and averages, not a count of people in
        # the occupation; code_employed is the number SSB publishes, for display.
        # A whole main group gets no weight: its codes are counted through the others.
        if m["occ"].get("styrk_group"):
            best_employed = None
        elif best_employed is not None and best_code:
            share_count = styrk_usage[best_code]
            best_employed = round(best_employed / share_count)

        if m["best_wage"] is not None:
            matched_wages += 1
        if best_employed is not None:
            matched_employment += 1

        occ = m["occ"]
        # Quartiles only from the same code as the median
        spread = ssb_data.get(best_code, {}) if m["best_wage"] else {}
        rows.append({
            "title": occ["title"],
            "slug": occ["slug"],
            "category": m["category"],
            "styrk_code": best_code,
            "median_pay_annual": m["best_wage"] if m["best_wage"] else "",
            "p25_pay_annual": spread.get("p25_annual", ""),
            "p75_pay_annual": spread.get("p75_annual", ""),
            "num_employed": best_employed if best_employed else "",
            "code_name": styrk_cats.get(best_code, {}).get("name", ""),
            "code_employed": m["best_employed"] if best_code and m["best_employed"] else "",
            "code_occupations": styrk_usage[best_code] if best_code else "",
            "education": m["education"],
            "url": occ.get("url", ""),
        })

    # Write CSV
    fieldnames = [
        "title", "slug", "category", "styrk_code",
        "median_pay_annual", "p25_pay_annual", "p75_pay_annual", "num_employed", "code_name", "code_employed",
        "code_occupations", "education", "url",
    ]

    with open("yrker.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"\nWrote {len(rows)} rows to yrker.csv")
    print(f"  Matched wages: {matched_wages}/{len(rows)}")
    print(f"  Matched employment: {matched_employment}/{len(rows)}")
    print(f"  With category: {sum(1 for r in rows if r['category'])}/{len(rows)}")
    print(f"  With education: {sum(1 for r in rows if r['education'])}/{len(rows)}")

    # Show examples
    print("\nExamples:")
    for r in rows[:5]:
        pay = f"{r['median_pay_annual']:,} kr" if r['median_pay_annual'] else "?"
        emp = f"{r['num_employed']:,}" if r['num_employed'] else "?"
        print(f"  {r['title']}: {pay}/år, {emp} sysselsatte, {r['education'] or '?'}")


if __name__ == "__main__":
    main()
