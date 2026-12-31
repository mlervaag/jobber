"""
The occupations the pipeline works with: utdanning.no (yrker.json) plus our own.

yrker_ekstra.json holds occupations that utdanning.no does not describe, but that
have a large STYRK-08 code nobody else covers (warehouse workers, accounting clerks,
chief executives). The texts are ours, based on SSB's and ILO's definitions of the
code. They have no id or url, and fetch_occupations.py never overwrites them.
"""

import json

# utdanning.no links many occupations to several STYRK codes, and the pipeline uses
# the first. Here another code fits the occupation clearly better than the first one.
PRIMARY_STYRK = {
    "skoleassistent": "5312",  # was 5311, kindergarten and after-school assistants
    "fagoperatoer-i-kjemisk-prosessindustri-prosesstekniker": "8131",  # was 9329, other industrial helpers
    "forsikringsraadgiver": "3321",  # was 4312, insurance and finance clerks (341 people)
    "finansanalytiker": "2413",  # was 2412, financial advisers; 2413 is SSB's «Finansanalytikere»
    "it-konsulent": "2519",  # was 3512, user support
    "sivilingenioer": "2149",  # was 2146, geology and petroleum; 2149 is «Andre sivilingeniører»
}

# Occupations that are a whole STYRK main group rather than one code. They show SSB's
# wage and employment for the group, but carry no weight in sums, since the codes in
# the group are already counted through other occupations.
GROUP_STYRK = {
    "leder": "1",  # 26 codes, from chief executives to shop managers; the first was shop managers
}


def load_occupations():
    occupations = []
    for path in ("yrker.json", "yrker_ekstra.json"):
        with open(path, encoding="utf-8") as f:
            occupations += json.load(f)
    by_slug = {o["slug"]: o for o in occupations}
    if len(by_slug) != len(occupations):
        raise SystemExit("yrker_ekstra.json repeats a slug from yrker.json (now at utdanning.no?). Remove ours.")
    for slug, code in PRIMARY_STYRK.items():
        occ = by_slug[slug]
        occ["styrk08"] = [code] + [c for c in occ["styrk08"] if c != code]
    for slug, group in GROUP_STYRK.items():
        by_slug[slug]["styrk_group"] = group
    return sorted(occupations, key=lambda o: o["title"])
