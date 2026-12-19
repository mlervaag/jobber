"""
Score each industry's AI disruption risk (v2).

An industry score answers a different question from the occupation scores: not
"how much of the work can AI do?" but "how much can AI change how this industry
makes money, how many people it needs and who it competes with?". The model
gets SSB key figures for the industry, its occupational mix and the bottom-up
exposure computed from the occupation scores, and returns a structured answer.

What changed from v1 (gpt-4o, free-text JSON):

- The rubric no longer names the industries being scored as anchor examples
  (v1 told the model that finance is 6-7, which fixed the answer in advance).
  Anchors use narrower sub-industries instead.
- The "many small firms → very high risk" rule is gone; firm size is context.
- The bottom-up exposure comes from the current occupation scores
  (build_site_data.py recomputes it), not from a stale copy.
- Structured output with the most and least exposed parts of the value chain,
  time horizon and confidence, so the site can explain the score.
- Every industry is scored several times independently and the median is
  kept; the spread is stored so unstable scores are visible.

Needs ANTHROPIC_API_KEY and `uv sync --group scoring`.

Usage:
    uv run python score_industries.py score              # 3 runs per industry, median
    uv run python score_industries.py score --repeats 5 --effort high
    uv run python score_industries.py prompts            # write rubric + inputs to scoring/industries/
    uv run python score_industries.py merge FILE...      # combine run files (from `prompts`) into industry_scores.json
"""

import argparse
import datetime as dt
import json
import os
import statistics
import sys

from dotenv import load_dotenv

load_dotenv(".env")
load_dotenv(".env.local", override=True)

MODEL = "claude-opus-5-5"
PROMPT_VERSION = "2026-12-industry-v2"
OUTPUT_FILE = "industry_scores.json"
PROMPT_DIR = os.path.join("scoring", "industries")

SYSTEM_PROMPT = """\
Du vurderer hvordan kunstig intelligens (språkmodeller, KI-agenter og \
automatisering som bygger på dem) kan endre norske næringer de neste 2–5 årene. \
Du får én næring om gangen med nøkkeltall fra SSB, hvilke yrkesgrupper som \
jobber der, og en gjennomsnittlig KI-eksponering beregnet fra yrkene.

Gi næringen en **disrupsjonsrisiko** fra 0 til 10. Den måler hvor mye KI kan \
endre selve næringen: hvordan den tjener penger, hvor mange som trengs for å \
levere det samme, og om nye KI-baserte aktører kan ta kunder. Det er ikke det \
samme som yrkeseksponeringen. En næring med eksponerte yrker kan likevel være \
stabil hvis etterspørselen øker når prisen faller, eller hvis regulering, \
fysisk leveranse eller tillit beskytter den. En næring med lite eksponerte \
yrker kan få høyere risiko hvis kundekontakt, salg eller planlegging står for \
mye av verdien.

Tenk gjennom verdikjeden fra kunde til leveranse:
1. Hvor stor del av verdien skapes digitalt eller som kunnskapsarbeid?
2. Hvilke ledd kan KI gjøre billigere eller helt overta?
3. Hva beskytter næringen: fysisk arbeid, lokale leveranser, regulering, \
offentlig finansiering, tillit og ansvar, behov for å være til stede?
4. Blir etterspørselen større når prisen faller, eller er den fast?
5. Kan en ny aktør med KI levere det samme mye billigere?

Ankerpunkter (eksemplene er smale bransjer, ikke de store næringene du får):
- 0–1: Kjernen er fysisk og stedbunden, KI endrer bare administrasjon. \
Eksempel: skogsdrift, sagbruk.
- 2–3: Mest fysisk arbeid, KI effektiviserer planlegging, innkjøp og papirarbeid. \
Eksempel: anleggsgartnere, rørleggerbedrifter.
- 4–5: Blandet. KI endrer tydelig deler av verdikjeden, men den fysiske eller \
mellommenneskelige leveransen står igjen. Eksempel: tannklinikker, bilverksteder.
- 6–7: Mest kunnskapsarbeid. Hver ansatt kan levere mye mer, så det blir \
prispress og behov for færre for samme leveranse, men tillit, ansvar eller \
regulering holder igjen. Eksempel: forsikringsmeglere, arkitektkontorer.
- 8–9: Verdien er i hovedsak bearbeiding av informasjon, og KI kan gjøre store \
deler av leveransen fra bestilling til resultat. Eksempel: regnskapsbyråer, \
kundesentre.
- 10: Leveransen er ren informasjonsbehandling som KI allerede gjør godt. \
Eksempel: oversettelsesbyråer, dataregistrering.

Regler:
- Bruk hele skalaen og vurder næringen som helhet. Store næringer er blandinger, \
så de havner sjelden helt ytterst.
- Den beregnede yrkeseksponeringen er et utgangspunkt, ikke svaret. Avvik når \
næringens økonomi tilsier det, og si hvorfor i begrunnelsen.
- Andelen småbedrifter er bakgrunn, ikke en regel i seg selv.
- Skriv på norsk bokmål, konkret og uten overdrivelser. Ikke gjenta tallene \
du har fått, forklar hva de betyr.

Svar som JSON etter skjemaet: disruption_risk (heltall 0–10), rationale \
(2–3 setninger), most_exposed (2–3 korte stikkord: ledd i verdikjeden som KI \
endrer mest), least_exposed (2–3 korte stikkord: det som står seg), \
horizon («under 2 år», «2-5 år» eller «over 5 år»: når endringen merkes for \
fullt) og confidence («lav», «middels» eller «høy»).\
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "disruption_risk": {"type": "integer"},
        "rationale": {"type": "string"},
        "most_exposed": {"type": "array", "items": {"type": "string"}},
        "least_exposed": {"type": "array", "items": {"type": "string"}},
        "horizon": {"type": "string", "enum": ["under 2 år", "2-5 år", "over 5 år"]},
        "confidence": {"type": "string", "enum": ["lav", "middels", "høy"]},
    },
    "required": ["disruption_risk", "rationale", "most_exposed", "least_exposed", "horizon", "confidence"],
    "additionalProperties": False,
}

STYRK_NAMES = {
    "1": "Ledere",
    "2": "Akademiske yrker",
    "3": "Høyskoleyrker",
    "4": "Kontoryrker",
    "5": "Salgs- og serviceyrker",
    "6": "Bønder, fiskere mv.",
    "7": "Håndverkere",
    "8": "Prosess- og maskinoperatører",
    "9": "Renholdere, hjelpearbeidere mv.",
}


def fmt(n):
    return f"{round(n):,}".replace(",", " ")


def load_industries():
    """Industries from site/industries.json (bottom-up exposure from current scores)
    joined with the occupational mix from ssb_business_data.json."""
    with open("ssb_business_data.json", encoding="utf-8") as f:
        mix = {i["nace"]: i.get("styrk_distribution", {}) for i in json.load(f)["industries"]}
    with open(os.path.join("site", "regions.json"), encoding="utf-8") as f:
        group_exposure = json.load(f)["group_exposure"]
    with open(os.path.join("site", "industries.json"), encoding="utf-8") as f:
        industries = json.load(f)["industries"]
    for ind in industries:
        ind["styrk_distribution"] = mix.get(ind["nace"], {})
        ind["group_exposure"] = group_exposure
    return sorted(industries, key=lambda i: i["nace"])


def build_prompt(ind):
    parts = [f"# {ind['name']}", f"NACE: {ind['nace']}", "", "## Nøkkeltall (SSB)"]
    if ind.get("employed_thousands"):
        parts.append(f"- Sysselsatte: om lag {fmt(ind['employed_thousands'] * 1000)}")
    if ind.get("enterprises"):
        parts.append(f"- Foretak: {fmt(ind['enterprises'])}")
    if ind.get("revenue_mnok"):
        parts.append(f"- Omsetning: {fmt(ind['revenue_mnok'])} mill. kr")
    if ind.get("small_pct") is not None:
        parts.append(f"- Andel virksomheter med 0–4 ansatte: {ind['small_pct']} %")
    styrk = {g: v for g, v in ind.get("styrk_distribution", {}).items() if g in STYRK_NAMES and v > 0}
    total = sum(styrk.values()) or 1
    gexp = ind.get("group_exposure", {})
    parts += ["", "## Hvem jobber i næringen (andel av sysselsatte, og yrkesgruppens snittlige KI-eksponering i Norge)"]
    for g, v in sorted(styrk.items(), key=lambda x: -x[1]):
        e = gexp.get(g) or gexp.get("3_01-03" if g in "03" else g)
        parts.append(f"- {STYRK_NAMES[g]}: {round(100 * v / total)} %" + (f" (eksponering {e:.1f}/10)" if e else ""))
    if ind.get("exposure_weighted") is not None:
        parts += ["", f"Beregnet yrkeseksponering for næringen: {ind['exposure_weighted']:.1f}/10"]
    return "\n".join(parts)


def validate(r):
    if not isinstance(r.get("disruption_risk"), int) or not 0 <= r["disruption_risk"] <= 10:
        raise ValueError(f"disruption_risk out of range: {r.get('disruption_risk')!r}")
    if not str(r.get("rationale", "")).strip():
        raise ValueError("missing rationale")
    for key in ("most_exposed", "least_exposed"):
        if not r.get(key) or not all(isinstance(x, str) and x.strip() for x in r[key]):
            raise ValueError(f"missing {key}")
    return r


def combine(runs_by_nace, names, method, effort):
    """Median over independent runs; keep the run closest to the median for text."""
    out = []
    for nace, runs in sorted(runs_by_nace.items()):
        vals = [r["disruption_risk"] for r in runs]
        med = statistics.median(vals)
        best = min(runs, key=lambda r: (abs(r["disruption_risk"] - med), runs.index(r)))
        out.append({
            "nace": nace, "name": names[nace],
            "disruption_risk": int(round(med)),
            "rationale": best["rationale"].strip(),
            "most_exposed": best["most_exposed"], "least_exposed": best["least_exposed"],
            "horizon": best["horizon"], "confidence": best["confidence"],
            "runs": vals, "spread": max(vals) - min(vals),
            "model": MODEL, "prompt_version": PROMPT_VERSION, "method": method, "effort": effort,
            "scored_at": dt.date.today().isoformat(),
        })
    return out


def save(rows):
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)
    print(f"Wrote {len(rows)} industries to {OUTPUT_FILE}")
    for r in sorted(rows, key=lambda x: -x["disruption_risk"]):
        flag = "  ← sprik" if r["spread"] >= 2 else ""
        print(f"  {r['disruption_risk']:>2}/10  runs={r['runs']}  {r['name']}{flag}")


def cmd_score(args):
    try:
        import anthropic
    except ImportError:
        sys.exit("Install the scoring dependencies first: uv sync --group scoring")
    c = anthropic.Anthropic()
    industries = load_industries()
    runs = {}
    for ind in industries:
        for i in range(args.repeats):
            msg = c.messages.create(
                model=MODEL, max_tokens=8000,
                output_config={"effort": args.effort, "format": {"type": "json_schema", "schema": SCHEMA}},
                system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": build_prompt(ind)}],
            )
            text = next(b.text for b in msg.content if b.type == "text")
            runs.setdefault(ind["nace"], []).append(validate(json.loads(text)))
            print(f"  {ind['name']} run {i + 1}: {runs[ind['nace']][-1]['disruption_risk']}")
    save(combine(runs, {i["nace"]: i["name"] for i in industries}, "api", args.effort))


def cmd_prompts(args):
    """Write the rubric and all inputs as plain files, for scoring in a session
    without API access (each run by a fresh instance that sees only these files)."""
    os.makedirs(PROMPT_DIR, exist_ok=True)
    with open(os.path.join(PROMPT_DIR, "system_prompt.md"), "w", encoding="utf-8") as f:
        f.write(SYSTEM_PROMPT + "\n\nJSON-skjema:\n" + json.dumps(SCHEMA, ensure_ascii=False, indent=2) + "\n")
    inputs = [{"nace": i["nace"], "prompt": build_prompt(i)} for i in load_industries()]
    with open(os.path.join(PROMPT_DIR, "inputs.json"), "w", encoding="utf-8") as f:
        json.dump(inputs, f, ensure_ascii=False, indent=2)
    print(f"Wrote {len(inputs)} inputs to {PROMPT_DIR}/")


def cmd_merge(args):
    runs = {}
    for path in args.files:
        with open(path, encoding="utf-8") as f:
            for r in json.load(f):
                runs.setdefault(r["nace"], []).append(validate(r))
    names = {i["nace"]: i["name"] for i in load_industries()}
    missing = set(names) - set(runs)
    if missing:
        sys.exit(f"No runs for: {sorted(missing)}")
    save(combine(runs, names, args.method, args.effort))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("score")
    s.add_argument("--repeats", type=int, default=3)
    s.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    s.set_defaults(func=cmd_score)
    s = sub.add_parser("prompts")
    s.set_defaults(func=cmd_prompts)
    s = sub.add_parser("merge")
    s.add_argument("files", nargs="+")
    s.add_argument("--method", default="blind-session")
    s.add_argument("--effort", default="session")
    s.set_defaults(func=cmd_merge)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
