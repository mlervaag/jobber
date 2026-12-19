"""
Fetch outside measures of AI and robot exposure and map them to STYRK-08.

Our own scores are one model's reading of the job description. These three
public measures look at the same question from other angles, so the occupation
pages can show where they agree and where they don't:

- ILO (Gmyrek et al. 2025, "Generative AI and Jobs: A refined global index of
  occupational exposure", ILO Working Paper 140). Task-level GenAI exposure for
  every ISCO-08 4-digit occupation, rated by a model and checked against a
  worker survey and expert panels. STYRK-08 is the Norwegian version of
  ISCO-08, so the 4-digit codes match directly.
- Anthropic Economic Index, "observed exposure" (labor market impacts, 2026-12
  update): the share of an occupation's work where Claude is actually used,
  from real usage. US occupations (SOC 2018).
- Anthropic Economic Index, "What work can robots do?" (2026): robot exposure
  index 0–3 for the physical tasks of each US occupation (O*NET-SOC 2019).

US codes are mapped to ISCO-08 with the BLS ISCO-08 ↔ SOC 2010 crosswalk (as
prepared by the Institute for Structural Research, IBS, in the iscoCrosswalks
package) and the O*NET-SOC 2010 → 2019 crosswalk. One ISCO code often maps to
several SOC codes; we take the plain mean. That is coarse, so the pages show
these values as context, not as a second score.

Writes external_scores.json keyed by STYRK-08 code. Raw downloads are cached in
external/ (not committed); use --force to download again.

Usage:
    uv run python fetch_external.py
"""

import argparse
import csv
import io
import json
import os
import re
import statistics

import httpx

CACHE = "external"
OUT = "external_scores.json"

SOURCES = {
    "ilo.json": "https://pgmyrek.github.io/2025_GenAI_scores_ISCO08/output_data.json",
    "aei_observed.csv": "https://huggingface.co/datasets/Anthropic/EconomicIndex/resolve/main/labor_market_impacts/2026_12/job_exposure.csv",
    "aei_robot.csv": "https://huggingface.co/datasets/Anthropic/EconomicIndex/resolve/main/robot_exposure/robot_exposure_occupations.csv",
    "soc10_isco08.dta": "https://raw.githubusercontent.com/eworx-org/iscoCrosswalks/master/data-raw/stata_dset/onetsoc_to_isco_cws_ibs/soc10_isco08.dta",
    "onet_2010_2019.xlsx": "https://raw.githubusercontent.com/eworx-org/iscoCrosswalks/master/data-raw/onet_classification/OccupationalListings/Crosswalks/2010_to_2019_Crosswalk.xlsx",
}

# Norwegian STYRK-08 codes that ISCO-08 does not have, mapped to the closest
# ISCO code: nurses (2223 → nursing professionals) and vernepleiere
# (2224 → social work and counselling professionals).
STYRK_TO_ISCO = {"2223": "2221", "2224": "2635"}

# ILO exposure gradients, lowest to highest (WP140, section 3).
ILO_LEVELS = ["Not Exposed", "Minimal Exposure", "Exposed: Gradient 1",
              "Exposed: Gradient 2", "Exposed: Gradient 3", "Exposed: Gradient 4"]


def download(force):
    os.makedirs(CACHE, exist_ok=True)
    with httpx.Client(follow_redirects=True, timeout=120) as client:
        for name, url in SOURCES.items():
            path = os.path.join(CACHE, name)
            if os.path.exists(path) and not force:
                continue
            print(f"  {name} ← {url}")
            r = client.get(url)
            r.raise_for_status()
            with open(path, "wb") as f:
                f.write(r.content)


def parse_ilo():
    """ISCO-08 4-digit → (gradient, mean task score 0–1)."""
    with open(os.path.join(CACHE, "ilo.json"), encoding="utf-8") as f:
        root = json.load(f)
    out = {}

    def walk(node):
        m = re.match(r"(\d{4}) - ", node.get("name", ""))
        if m and node.get("risk") in ILO_LEVELS:
            tasks = [float(t) for c in node.get("children", [])
                     for t in re.findall(r"^\(\s*([\d.]+)\s*\)", c.get("name", ""))]
            out[m.group(1)] = {"level": ILO_LEVELS.index(node["risk"]),
                               "task_mean": round(statistics.mean(tasks), 3) if tasks else None}
            return
        for c in node.get("children", []):
            walk(c)

    walk(root)
    return out


def soc_to_isco():
    """SOC 2018 6-digit code (as 'XX-XXXX') → set of ISCO-08 4-digit codes."""
    import pandas as pd  # only needed here; pandas reads .dta and .xlsx

    cw = pd.read_stata(os.path.join(CACHE, "soc10_isco08.dta"))
    soc10_isco = {}
    for soc10, isco in zip(cw["soc10"].astype(str), cw["isco08"].astype(str)):
        soc10_isco.setdefault(soc10.zfill(6), set()).add(isco.zfill(4))
    onet = pd.read_excel(os.path.join(CACHE, "onet_2010_2019.xlsx"), skiprows=3)
    out = {}
    for c10, c19 in zip(onet.iloc[:, 0].astype(str), onet.iloc[:, 2].astype(str)):
        s10 = c10.split(".")[0].replace("-", "")
        s19 = c19.split(".")[0]
        for isco in soc10_isco.get(s10, ()):
            out.setdefault(s19, set()).add(isco)
    return out


def read_csv(name):
    with open(os.path.join(CACHE, name), encoding="utf-8") as f:
        return list(csv.DictReader(io.StringIO(f.read())))


def by_isco(values, soc_isco):
    """Average a {soc: value} dict onto ISCO codes."""
    acc = {}
    for soc, v in values.items():
        for isco in soc_isco.get(soc, ()):
            acc.setdefault(isco, []).append(v)
    return {isco: (round(statistics.mean(vs), 3), len(vs)) for isco, vs in acc.items()}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--force", action="store_true")
    args = p.parse_args()
    download(args.force)

    ilo = parse_ilo()
    soc_isco = soc_to_isco()
    observed = by_isco({r["occ_code"]: float(r["observed_exposure"]) for r in read_csv("aei_observed.csv")}, soc_isco)
    robot = {}
    for r in read_csv("aei_robot.csv"):
        robot.setdefault(r["onetsoc_code"].split(".")[0], []).append(float(r["robot_exposure_index"]))
    robot = by_isco({soc: statistics.mean(v) for soc, v in robot.items()}, soc_isco)

    with open("yrker.json", encoding="utf-8") as f:
        codes = sorted({c for o in json.load(f) for c in o.get("styrk08", [])})
    out = {}
    for code in codes:
        isco = STYRK_TO_ISCO.get(code, code)
        e = {}
        if isco in ilo:
            e["ilo_level"] = ilo[isco]["level"]
            e["ilo_task_mean"] = ilo[isco]["task_mean"]
        if isco in observed:
            e["observed"], e["observed_n"] = observed[isco]
        if isco in robot:
            e["robot"], e["robot_n"] = robot[isco]
        if e:
            out[code] = e
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"sources": {k: v for k, v in SOURCES.items()}, "occupations": out},
                  f, ensure_ascii=False, indent=1, sort_keys=True)
    print(f"Wrote {len(out)} of {len(codes)} STYRK codes to {OUT}: "
          f"ILO {sum('ilo_level' in e for e in out.values())}, "
          f"observed {sum('observed' in e for e in out.values())}, "
          f"robot {sum('robot' in e for e in out.values())}")


if __name__ == "__main__":
    main()
