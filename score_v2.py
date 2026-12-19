"""
Scoring v2: task-based AI exposure and agent autonomy in one structured call.

What changed from score.py / score_agents.py / qa_agents.py:

- One call per occupation scores both axes, so exposure and agent autonomy are
  judged from the same reading of the job instead of two unrelated prompts.
- The model first breaks the job into its core tasks with a share of working
  time, then rates each task (automate / augment / little effect). The
  occupation score is anchored to the time-weighted task ratings, which makes
  it easier to check and explains *what* in the job is exposed.
- New fields per occupation: tasks, share of time that is augmented vs
  automated, time horizon, skills that protect the role, and confidence.
- Structured outputs (JSON schema) instead of parsing free text, prompt
  caching of the long rubric, adaptive thinking at a chosen effort, and the
  Message Batches API (half price) for the full run.
- A pilot mode runs a fixed calibration set several times and reports how much
  the scores move between runs and how far they land from the anchors, so the
  prompt can be tuned before the full run is paid for.
- A QA pass reviews each STYRK main group as a whole and flags scores that are
  out of line with their neighbours; flagged occupations are rescored with the
  reviewer's note as extra context.
- Every result records model, prompt version and date, so later runs can be
  compared (the basis for a quarterly index).

Needs ANTHROPIC_API_KEY (environment, .env or .env.local).

Usage:
    uv run python score_v2.py pilot                  # calibration set, 3 runs each
    uv run python score_v2.py pilot --repeats 5 --effort high
    uv run python score_v2.py submit                 # all occupations as one batch
    uv run python score_v2.py collect                # wait for the batch, write results
    uv run python score_v2.py qa                     # review per main group, rescore flagged
    uv run python score_v2.py export                 # write scores.json + agent_scores.json
"""

import argparse
import datetime as dt
import json
import os
import statistics
import sys
import time

from dotenv import load_dotenv

load_dotenv(".env")
load_dotenv(".env.local", override=True)

MODEL = "claude-opus-5-5"
PROMPT_VERSION = "2026-12-v2"
OUT_FILE = "scores_v2.json"
STATE_DIR = "scoring"
BATCH_FILE = os.path.join(STATE_DIR, "batch.json")
PILOT_FILE = os.path.join(STATE_DIR, "pilot_report.json")
QA_FILE = os.path.join(STATE_DIR, "qa_v2.json")

# Calibration set: the rubric anchors plus occupations that are easy to get
# wrong (physical but paperwork-heavy, digital but relationship-heavy, etc.).
# expected = (low, high) exposure range a reasonable reviewer would accept.
PILOT_SET = {
    "tak-og-membrantekker": (0, 2), "gartner": (0, 2), "elektriker": (1, 3), "roerlegger": (1, 3),
    "tannpleier": (2, 4), "sykepleier": (3, 5), "politibetjent": (3, 5), "veterinaer": (3, 5),
    "laerer": (5, 7), "regnskapsfoerer": (7, 9), "journalist": (6, 8), "oversetter": (8, 10),
    "grafisk-designer": (7, 9), "telefonselger": (8, 10),
    "advokat": (6, 8), "lege": (4, 6), "frisoer": (0, 2), "kokk": (1, 3), "barnehagelaerer": (2, 4),
    "revisor": (7, 9), "sekretaer": (7, 9), "lastebilsjaafoer": (2, 5), "psykolog": (3, 6),
    "arkitekt": (6, 8), "service-og-administrasjonsmedarbeider": (7, 9), "kunderaadgiver-i-bank": (6, 8), "prest": (2, 4), "bibliotekar": (5, 7),
}

TASK_MODES = ["automatisere", "forsterke", "lite_paavirket"]
HORIZONS = ["0-2 år", "2-5 år", "5-10 år", "over 10 år"]

SCHEMA = {
    "type": "object",
    "properties": {
        "tasks": {
            "type": "array",
            "description": "4-8 core tasks that together cover most of the working time.",
            "items": {
                "type": "object",
                "properties": {
                    "task": {"type": "string", "description": "Short task name in Norwegian."},
                    "time_share": {"type": "integer", "description": "Percent of working time, all tasks sum to about 100."},
                    "exposure": {"type": "integer", "description": "0-10 for this task alone."},
                    "mode": {"type": "string", "enum": TASK_MODES},
                },
                "required": ["task", "time_share", "exposure", "mode"],
                "additionalProperties": False,
            },
        },
        "exposure": {"type": "integer", "description": "0-10 for the whole occupation."},
        "exposure_rationale": {"type": "string", "description": "2-3 sentences in Norwegian."},
        "agent_autonomy": {"type": "integer", "description": "0-10."},
        "agent_rationale": {"type": "string", "description": "2-3 sentences in Norwegian."},
        "augment_share": {"type": "integer", "description": "Percent of working time AI is expected to speed up while a person stays in charge."},
        "automate_share": {"type": "integer", "description": "Percent of working time AI is expected to take over."},
        "horizon": {"type": "string", "enum": HORIZONS, "description": "When the change becomes large in Norwegian workplaces."},
        "protective_skills": {
            "type": "array", "items": {"type": "string"},
            "description": "2-4 concrete skills in Norwegian that make a worker in this job harder to replace.",
        },
        "confidence": {"type": "string", "enum": ["lav", "middels", "høy"]},
    },
    "required": ["tasks", "exposure", "exposure_rationale", "agent_autonomy", "agent_rationale",
                 "augment_share", "automate_share", "horizon", "protective_skills", "confidence"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """\
You assess how artificial intelligence will change Norwegian occupations. You \
are given the description of one occupation from utdanning.no. Work from the \
description and your general knowledge of how the job is done in Norway today.

Capability baseline: assume the AI systems available to Norwegian employers \
in 2026 — strong language and reasoning models, multimodal input, and agents \
that can use software tools, browse, write and run code and operate business \
systems — plus their normal rate of improvement over the next few years. Do \
not assume general-purpose humanoid robots. Physical robotics counts only \
where it is already in commercial use for the task.

Step 1 — Tasks. List 4–8 core tasks that together cover most of the working \
time, with their share of time (integers that sum to about 100). Rate each \
task 0–10 for how much AI changes it, and label it:
- automatisere: AI can do the task to an acceptable standard with at most a \
quick human check.
- forsterke: a person still does and owns the task, but AI makes it clearly \
faster or better (for example halves the time).
- lite_paavirket: AI changes little (physical work, presence, touch, \
real-time human contact).

Step 2 — AI exposure (0–10) for the whole occupation: how much AI will \
reshape the work, through automation and through productivity gains that mean \
fewer people are needed for the same output. Start from the time-weighted \
average of the task ratings and adjust by at most one point for factors the \
average misses (regulation that requires a human, liability, how much of the \
work product is digital, how fast the sector adopts technology). Anchors:
0–1 minimal: almost entirely physical or hands-on in unpredictable settings \
(taktekker, dykker).
2–3 low: mostly physical or interpersonal, AI touches peripheral paperwork \
(elektriker, rørlegger, frisør).
4–5 moderate: a real mix of presence and information work (sykepleier, \
politibetjent, lege).
6–7 high: mainly knowledge work with judgement, relationships or some \
presence (lærer, advokat, journalist).
8–9 very high: nearly all work is digital and in domains where AI is strong \
(regnskapsfører, oversetter, grafisk designer).
10 maximal: routine digital information processing that AI already does \
(dataregistrerer).

Step 3 — Agent autonomy (0–10): how much of the role an AI agent could carry \
out on its own, end to end, with a human only supervising. This is not the \
same as exposure. Trust relationships, care for vulnerable people, physical \
presence, leading people and legal accountability keep autonomy low even when \
exposure is high (an advokat can be 8 on exposure and 4 on autonomy). Routine, \
verifiable digital output raises it. 0–1 nothing for an agent to do; 2–3 admin \
only; 4–5 a large share, but a human leads; 6–7 most tasks, a human reviews \
and handles exceptions; 8–9 near-full replacement with light oversight; 10 no \
human needed.

Step 4 — The rest: the share of working time AI speeds up while a person stays \
in charge (augment_share) and the share it takes over (automate_share); when \
the change becomes large in Norwegian workplaces (horizon); 2–4 concrete \
skills that make a worker in this job harder to replace (protective_skills); \
and your confidence, which is low when the description is thin or the \
occupation covers very different jobs.

Be calibrated rather than dramatic: use the whole scale, and do not let the \
rationale argue for a different number than the one you give. Write every \
text field in plain Norwegian bokmål that a worker in the occupation would \
understand, without English terms where a Norwegian word exists. Rationales \
are 2–3 sentences and name the concrete tasks that drive the score.\
"""

QA_PROMPT = """\
You are reviewing AI-exposure and agent-autonomy scores for Norwegian \
occupations in one STYRK main group. The scores came from separate calls, one \
per occupation, so they can drift relative to each other. Look at the group as \
a whole and flag scores that are clearly out of line: similar jobs with \
different scores, rationales that argue for another number than the score, or \
an agent autonomy above exposure without a good reason. Leave scores you would \
only nudge by a point alone. Return an empty list if nothing stands out.\
"""

QA_SCHEMA = {
    "type": "object",
    "properties": {
        "flags": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string"},
                    "axis": {"type": "string", "enum": ["exposure", "agent_autonomy", "begge"]},
                    "note": {"type": "string", "description": "What looks wrong, in Norwegian, 1-2 sentences."},
                },
                "required": ["slug", "axis", "note"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["flags"],
    "additionalProperties": False,
}


# ── Helpers ────────────────────────────────────────────────────────────

def client():
    try:
        import anthropic
    except ImportError:
        sys.exit("Install the scoring dependencies first: uv sync --group scoring")
    return anthropic.Anthropic()


def load_occupations():
    with open("yrker.json", encoding="utf-8") as f:
        return json.load(f)


def build_prompt(occ, note=None):
    parts = [f"# {occ['title']}"]
    for key, heading in (("description", "Beskrivelse"), ("education", "Utdanning"),
                         ("traits", "Personlige egenskaper"), ("where_work", "Hvor jobber de")):
        if occ.get(key):
            parts.append(f"\n## {heading}\n{occ[key]}")
    if note:
        parts.append(f"\n## Merknad fra kvalitetskontroll\n{note}\n"
                     "Vurder yrket på nytt med dette i tankene. Endre bare scoren hvis du er enig.")
    return "\n".join(parts)


def request_params(occ, effort, note=None):
    return {
        "model": MODEL,
        "max_tokens": 16000,
        # Thinking is always on for Opus 5.5; effort sets how much it thinks.
        "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": SCHEMA}},
        "system": [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": build_prompt(occ, note)}],
    }


def parse_result(message):
    if message.stop_reason == "refusal":
        raise ValueError("refusal")
    if message.stop_reason == "max_tokens":
        raise ValueError("hit max_tokens")
    text = next(b.text for b in message.content if b.type == "text")
    return validate(json.loads(text))


def validate(r):
    for key in ("exposure", "agent_autonomy"):
        if not 0 <= r[key] <= 10:
            raise ValueError(f"{key} out of range: {r[key]}")
    for t in r["tasks"]:
        if not 0 <= t["exposure"] <= 10:
            raise ValueError(f"task exposure out of range: {t}")
    total = sum(t["time_share"] for t in r["tasks"]) or 1
    weighted = sum(t["exposure"] * t["time_share"] for t in r["tasks"]) / total
    r["task_weighted_exposure"] = round(weighted, 1)
    # The prompt allows at most one point of adjustment from the task average.
    r["needs_review"] = abs(r["exposure"] - weighted) > 1.5 or not 80 <= total <= 120
    return r


def stamp(r, occ, effort):
    return {"slug": occ["slug"], "title": occ["title"], **r, "model": MODEL,
            "prompt_version": PROMPT_VERSION, "effort": effort,
            "scored_at": dt.date.today().isoformat()}


def load_results():
    if not os.path.exists(OUT_FILE):
        return {}
    with open(OUT_FILE, encoding="utf-8") as f:
        return {r["slug"]: r for r in json.load(f)}


def save_results(results):
    rows = sorted(results.values(), key=lambda r: r["slug"])
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)


# ── Commands ───────────────────────────────────────────────────────────

def cmd_pilot(args):
    c = client()
    by_slug = {o["slug"]: o for o in load_occupations()}
    missing = [s for s in PILOT_SET if s not in by_slug]
    if missing:
        print(f"Not in yrker.json, skipped: {missing}")
    report, usage = [], {"input": 0, "cache_read": 0, "output": 0}
    for slug, (lo, hi) in PILOT_SET.items():
        occ = by_slug.get(slug)
        if not occ:
            continue
        runs = []
        for _ in range(args.repeats):
            msg = c.messages.create(**request_params(occ, args.effort))
            usage["input"] += msg.usage.input_tokens
            usage["cache_read"] += msg.usage.cache_read_input_tokens or 0
            usage["output"] += msg.usage.output_tokens
            runs.append(parse_result(msg))
        exp = [r["exposure"] for r in runs]
        agent = [r["agent_autonomy"] for r in runs]
        row = {
            "slug": slug, "expected": [lo, hi], "exposure": exp, "agent_autonomy": agent,
            "exposure_spread": max(exp) - min(exp), "agent_spread": max(agent) - min(agent),
            "outside_anchor": not lo <= statistics.median(exp) <= hi,
            "needs_review": sum(r["needs_review"] for r in runs),
            "example": runs[0],
        }
        report.append(row)
        flag = " OUTSIDE ANCHOR" if row["outside_anchor"] else ""
        print(f"  {slug:28} exposure {exp} agent {agent}{flag}")

    os.makedirs(STATE_DIR, exist_ok=True)
    summary = {
        "model": MODEL, "effort": args.effort, "prompt_version": PROMPT_VERSION, "repeats": args.repeats,
        "mean_exposure_spread": round(statistics.mean(r["exposure_spread"] for r in report), 2),
        "mean_agent_spread": round(statistics.mean(r["agent_spread"] for r in report), 2),
        "outside_anchor": [r["slug"] for r in report if r["outside_anchor"]],
        "usage_tokens": usage,
    }
    with open(PILOT_FILE, "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "rows": report}, f, ensure_ascii=False, indent=2)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"Full report in {PILOT_FILE}. Aim for a mean spread under 0.5 and no anchors missed "
          "before running the full batch.")


def cmd_submit(args):
    from anthropic.types.messages.batch_create_params import Request
    c = client()
    occupations = load_occupations()[args.start:args.end]
    done = load_results() if not args.force else {}
    todo = [o for o in occupations if o["slug"] not in done and len(build_prompt(o)) >= 80]
    if not todo:
        print("Nothing to score.")
        return
    batch = c.messages.batches.create(requests=[
        Request(custom_id=o["slug"], params=request_params(o, args.effort)) for o in todo
    ])
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(BATCH_FILE, "w", encoding="utf-8") as f:
        json.dump({"id": batch.id, "effort": args.effort, "count": len(todo),
                   "submitted_at": dt.datetime.now().isoformat(timespec="seconds")}, f, indent=2)
    print(f"Submitted batch {batch.id} with {len(todo)} occupations. Run `collect` to fetch the results.")


def cmd_collect(args):
    c = client()
    with open(BATCH_FILE, encoding="utf-8") as f:
        info = json.load(f)
    while True:
        batch = c.messages.batches.retrieve(info["id"])
        if batch.processing_status == "ended":
            break
        n = batch.request_counts
        print(f"  {batch.processing_status}: {n.succeeded} done, {n.processing} processing, {n.errored} errored")
        time.sleep(args.poll)

    by_slug = {o["slug"]: o for o in load_occupations()}
    results = load_results()
    failed = []
    for res in c.messages.batches.results(info["id"]):
        slug = res.custom_id
        if res.result.type != "succeeded":
            failed.append((slug, res.result.type))
            continue
        try:
            results[slug] = stamp(parse_result(res.result.message), by_slug[slug], info["effort"])
        except (ValueError, json.JSONDecodeError, StopIteration) as e:
            failed.append((slug, str(e)))
    save_results(results)
    review = [s for s, r in results.items() if r.get("needs_review")]
    print(f"Wrote {len(results)} results to {OUT_FILE}. Failed: {len(failed)}. "
          f"Score far from its own task average: {len(review)}.")
    if failed:
        print("Failed (rerun `submit` to retry them):", failed)


def cmd_qa(args):
    c = client()
    results = load_results()
    occupations = {o["slug"]: o for o in load_occupations()}
    with open("site/data.json", encoding="utf-8") as f:
        category = {d["slug"]: d["category"] for d in json.load(f)}

    groups = {}
    for slug, r in results.items():
        groups.setdefault(category.get(slug, "Annet"), []).append(r)

    flags = []
    for name, rows in sorted(groups.items()):
        listing = "\n".join(
            f"- {r['slug']} | {r['title']} | eksponering {r['exposure']} | agent {r['agent_autonomy']} | "
            f"{r['exposure_rationale']}" for r in sorted(rows, key=lambda r: r["exposure"])
        )
        msg = c.messages.create(
            model=MODEL, max_tokens=16000,
            output_config={"effort": args.effort, "format": {"type": "json_schema", "schema": QA_SCHEMA}},
            system=QA_PROMPT,
            messages=[{"role": "user", "content": f"Hovedgruppe: {name}\n\n{listing}"}],
        )
        text = next(b.text for b in msg.content if b.type == "text")
        group_flags = [f for f in json.loads(text)["flags"] if f["slug"] in results]
        print(f"  {name}: {len(group_flags)} flagged of {len(rows)}")
        flags += group_flags

    # Occupations whose score is far from their own task average get a second look too.
    flagged = {f["slug"] for f in flags}
    for slug, r in results.items():
        if r.get("needs_review") and slug not in flagged:
            flags.append({"slug": slug, "axis": "exposure",
                          "note": f"Scoren {r['exposure']} avviker fra det tidsvektede snittet av oppgavene "
                                  f"({r['task_weighted_exposure']})."})

    os.makedirs(STATE_DIR, exist_ok=True)
    rescored = []
    for f in flags:
        occ = occupations[f["slug"]]
        before = results[f["slug"]]
        msg = c.messages.create(**request_params(occ, args.effort, note=f["note"]))
        after = stamp(parse_result(msg), occ, args.effort)
        after["qa"] = {"note": f["note"], "before": {"exposure": before["exposure"],
                                                     "agent_autonomy": before["agent_autonomy"]}}
        results[f["slug"]] = after
        rescored.append({"slug": f["slug"], **after["qa"],
                         "after": {"exposure": after["exposure"], "agent_autonomy": after["agent_autonomy"]}})
        print(f"  {f['slug']}: {before['exposure']}/{before['agent_autonomy']} -> "
              f"{after['exposure']}/{after['agent_autonomy']}")
    save_results(results)
    with open(QA_FILE, "w", encoding="utf-8") as fh:
        json.dump(rescored, fh, ensure_ascii=False, indent=2)
    print(f"Rescored {len(rescored)} occupations. Log in {QA_FILE}.")


def cmd_export(args):
    """Write the v2 results in the shape the existing pipeline reads."""
    results = load_results()
    if not results:
        sys.exit(f"No results in {OUT_FILE}.")
    rows = sorted(results.values(), key=lambda r: r["slug"])
    with open("scores.json", "w", encoding="utf-8") as f:
        json.dump([{"slug": r["slug"], "title": r["title"], "exposure": r["exposure"],
                    "rationale": r["exposure_rationale"]} for r in rows], f, ensure_ascii=False, indent=2)
    with open("agent_scores.json", "w", encoding="utf-8") as f:
        json.dump([{"slug": r["slug"], "title": r["title"], "agent_autonomy": r["agent_autonomy"],
                    "rationale": r["agent_rationale"]} for r in rows], f, ensure_ascii=False, indent=2)
    # Keep the previous run for comparison over time.
    os.makedirs(os.path.join(STATE_DIR, "history"), exist_ok=True)
    snap = os.path.join(STATE_DIR, "history", f"{PROMPT_VERSION}_{dt.date.today().isoformat()}.json")
    with open(snap, "w", encoding="utf-8") as f:
        json.dump([{k: r[k] for k in ("slug", "exposure", "agent_autonomy", "model", "scored_at")} for r in rows],
                  f, ensure_ascii=False)
    print(f"Exported {len(rows)} occupations to scores.json and agent_scores.json, snapshot in {snap}. "
          "Now run build_data.py, build_site_data.py, build_pages.py and build_og.py.")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("pilot", "submit", "qa"):
        s = sub.add_parser(name)
        s.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    sub.choices["pilot"].add_argument("--repeats", type=int, default=3)
    sub.choices["submit"].add_argument("--start", type=int, default=0)
    sub.choices["submit"].add_argument("--end", type=int, default=None)
    sub.choices["submit"].add_argument("--force", action="store_true", help="rescore occupations already done")
    sub.add_parser("collect").add_argument("--poll", type=int, default=60)
    sub.add_parser("export")
    args = p.parse_args()
    {"pilot": cmd_pilot, "submit": cmd_submit, "collect": cmd_collect, "qa": cmd_qa, "export": cmd_export}[args.cmd](args)


if __name__ == "__main__":
    main()
