# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

KItrusselen — data pipeline that fetches Norwegian occupation data from utdanning.no and SSB, scores each occupation's AI exposure and AI-agent autonomy using an LLM, scores industries' disruption risk, and renders an interactive treemap visualization. ~2,900 lines of Python across 15 scripts plus a single-file frontend. All UI and LLM rationales are in Norwegian. Deployed on Vercel from `site/` (kitrusselen.vercel.app).

## Setup & Commands

```bash
uv sync                                # Install dependencies
```

### Data Pipeline (run in order)

```bash
uv run python fetch_occupations.py      # utdanning.no → yrker.json
uv run python fetch_styrk.py            # SSB Klass → styrk_categories.json
uv run python fetch_ssb.py              # SSB wages & employment → ssb_data.json
uv run python fetch_ssb_profile.py      # SSB gender/age/10-year growth + county/municipality mix → ssb_profile.json
uv run python fetch_students.py         # SSB student enrollment → students_data.json (not used by the site)
uv run python fetch_nav.py              # NAV job vacancies → nav_data.json (optional)
uv run python fetch_external.py         # ILO + Anthropic Economic Index → external_scores.json (needs --group external)
uv run python build_data.py             # Combine sources → yrker.csv
uv run python score.py                  # LLM: AI exposure → scores.json
uv run python score_agents.py           # LLM: agent autonomy → agent_scores.json
uv run python qa_agents.py              # LLM: QA pass over agent scores (optional)
uv run python fetch_ssb_business.py     # SSB industry data → ssb_business_data.json (needs scores.json)
uv run python score_industries.py score # LLM: industry disruption (v2, 3 runs, median) → industry_scores.json
uv run python build_site_data.py        # Merge → site/data.json + site/industries.json
uv run python make_prompt.py            # prompt.md for LLM analysis
uv run python build_pages.py            # site/yrke/<slug>/ pages, A–Z index, /kommune/, sitemap.xml, robots.txt
uv run python validate_data.py          # Sanity-check site data
```

Fetch/score scripts cache results; use `--force` to redo. Score scripts accept `--start N --end M`, `--model` and `--delay`.

### Local Dev Server

```bash
cd site && python -m http.server 8000
```

### Checks / CI

`.github/workflows/ci.yml` runs on PRs: compiles all scripts, `node --check` on inline JS in `site/*.html`, reruns `build_data.py`, `build_site_data.py` and `make_prompt.py` and fails if committed outputs differ (commit regenerated data together with code changes), then runs `validate_data.py`. There is no unit test suite.

## Architecture

### Pipeline Flow

```
utdanning.no API → fetch_occupations.py → yrker.json (~600 occupations)
SSB Klass API    → fetch_styrk.py       → styrk_categories.json
SSB StatBank     → fetch_ssb.py         → ssb_data.json (wages + employment)
SSB StatBank     → fetch_ssb_profile.py → ssb_profile.json (gender, age, growth, regions)
NAV Feed API     → fetch_nav.py         → nav_data.json (optional)
                                          ↓
                   build_data.py        → yrker.csv (joined via STYRK-08 codes)
                                          ↓
                   score.py             → scores.json (AI exposure 0-10)
                   score_agents.py      → agent_scores.json (agent autonomy 0-10)
                   qa_agents.py         → corrections appended to agent_scores.json
SSB StatBank     → fetch_ssb_business.py → ssb_business_data.json (NACE × STYRK)
                   score_industries.py  → industry_scores.json (disruption 0-10)
                                          ↓
                   build_site_data.py   → site/data.json, site/industries.json
                                          ↓
                   site/index.html        (treemap), site/about.html (analysis)
```

### Key Design Patterns

- **All data via APIs**: utdanning.no, SSB and NAV have public JSON APIs. `fetch_ssb.py` holds the shared `fetch_table`/`parse_jsonstat2` helpers.
- **STYRK-08 as join key**: the 4-digit code links utdanning.no to SSB. When several occupations share a code, `build_data.py` splits employment evenly between them. That split (`num_employed`, `jobs`) is only a weight for sums, averages and tile sizes. Never show it as the number of people in an occupation: show `code_jobs` with `code_name` (SSB's total for the code) instead.
- **Shared LLM client** (`llm.py`): models starting with `claude-` use Anthropic, others OpenAI. Retries on 429/5xx, and `validate_score` rejects replies outside 0-10 or without rationale. Default model `gpt-4o`. Keys in `.env`/`.env.local`.
- **Incremental processing**: score scripts save after each entry (resume-safe).
- **Search aliases** (`search_aliases.json`): everyday titles that utdanning.no lacks ("renholder", "HR"). `same` = other names, `nearest` = closest occupation we have, labelled as such in the UI. `build_pages.py` validates them and writes `site/aliases.json`, used by the start card, map search, `/yrke/` and `/sammenlign/`.
- **QA notes**: `qa_agents.py` appends `[QA-justert fra N av MODEL: reason]` to rationales; `build_site_data.py` splits that into `agent_rationale` (the QA reason) and `agent_qa_from`.
- **Education levels**: keyword matching in `build_data.py` (`EDUCATION_LEVELS`, first match wins, so order matters). "Bachelor" gives way to a lower level when the text also describes a vocational route (`VOCATIONAL_ROUTE`); the field means the lowest route that is enough, not the highest one named. Exceptions go in `EDUCATION_OVERRIDES`. ~30 % of occupations stay unclassified.

### Scoring v2 (`score_v2.py`)

Replaces score.py + score_agents.py + qa_agents.py for new runs (those stay for reference; note that `llm.py` sends `temperature`, which Claude Opus 5.5 rejects). One structured call per occupation (JSON schema via `output_config.format`, Opus 5.5, adaptive thinking, `effort` flag, cached system prompt) returns tasks with time shares, exposure, agent autonomy, augment/automate shares, horizon, protective skills and confidence. Flow: `pilot` (calibration set, repeated runs, spread and anchor check) → `submit`/`collect` (Message Batches) → `qa` (review per main group, rescore flagged) → `export` (writes scores.json/agent_scores.json and a snapshot in `scoring/history/`). Needs `uv sync --group scoring` and ANTHROPIC_API_KEY. The 2026-12-v2 results (`scores_v2.json`, `method: blind-session`) were produced without the API: Claude sessions that saw only the system prompt, schema and occupation text (not `PILOT_SET`), validated against the same rules as `validate()`; the blind pilot is in `scoring/pilot_report.json` and the QA rescoring in `scoring/qa_v2.json`.

### Own occupations and code choice (`occupations.py`)

Every script loads occupations through `load_occupations()`, never `yrker.json` directly. It adds `yrker_ekstra.json` and applies `PRIMARY_STYRK`, which picks a better STYRK code than the first one utdanning.no lists. `GROUP_STYRK` marks occupations that are a whole main group («Leder»): they show SSB's totals for the group (`group_jobs`, `group_name`) and have no weight (`jobs` is null). An occupation gets wages and employment from one code only, so codes that are nobody's primary code drop out of the totals. New own occupations need a text, a blind v2 score (`scores_v2.json`, `scores.json`, `agent_scores.json`, the newest snapshot in `scoring/history/`) and a share image. `scoring/extra_v2.json` logs the 2026-12-31 round and its control occupations.

### Industry scoring v2 (`score_industries.py`)

Scores 16 NACE industries on disruption risk with a rubric whose anchors are narrow sub-industries (not the industries being scored), structured output (most/least exposed parts of the value chain, horizon, confidence) and three independent runs per industry (median kept, `runs`/`spread` stored). Inputs come from `site/industries.json`, whose `exposure_weighted` `build_site_data.py` now recomputes from the current occupation scores (SSB occupational mix × national exposure per STYRK main group). `prompts` writes the rubric and inputs to `scoring/industries/` for blind session scoring; `merge` combines run files. The 2026-12 results were made that way (`scoring/industries/runs/`); v1 is kept in `scoring/history/industries_2025-v1.json`.

### Occupation pages (`build_pages.py`)

Static page per occupation at `/yrke/<slug>/` (generated, never edit by hand), plus `/yrke/` (A–Z) and a shared `site/yrke/style.css`. "Tryggere yrker i nærheten" = exposure at least `SAFER_MARGIN` lower and similar enough: TF-IDF over the utdanning.no texts (words cut to 7 letters) plus small bonuses for shared STYRK group, category and education. Below `SAFER_MIN_SCORE`/`SAFER_MIN_TEXT` the page says it found none rather than showing noise. Regenerated in CI like the other outputs. Each page also shows the v2 task breakdown and protective skills from `scores_v2.json`, the outside measures from `external_scores.json` (ILO GenAI index, Anthropic observed usage and robot index, mapped from US SOC codes to ISCO-08 via the BLS/IBS and O*NET crosswalks) and the change since the previous snapshot in `scoring/history/` (`<version>_<date>.json`; the newest two are compared, so a new run only needs to export a snapshot). The script also writes `/yrke/<slug>/embed.html` (iframe card), `/yrke/details.json` and `/sammenlign/` (compare two occupations), `/presse/` (key numbers, top lists, changes, agreement with ILO/Anthropic) and `/data/kitrusselen-yrker.csv`. Share images (`site/og/<slug>.png`, 1200×630) come from `build_og.py` (Pillow, `--group og`, fonts in `assets/fonts/`); they are not checked in CI, so rerun it when scores or titles change.

### SSB profile and regions

`fetch_ssb_profile.py` reads table 12542 (women share, 10-year growth, 2015→2025), 11658 (share aged 55+ / under 40, latest quarter) and 11619 (employed by residence × 1-digit STYRK group, counties and municipalities). `build_site_data.py` adds those fields to `site/data.json` per STYRK code and writes `site/regions.json`: a region's exposure is the national employment-weighted exposure of each 1-digit group, weighted by the region's group mix (so it reflects occupational mix only, not local scores). `share_knowledge_groups` uses the fixed `KNOWLEDGE_GROUPS` (main groups 1–4 plus armed forces), not a score threshold. `build_pages.py` shows the profile as "Hvem jobber som …" and renders `/kommune/`. Small cells are suppressed (thresholds in the script).

### Frontend (`site/index.html`)

Single file, inline JS/CSS, canvas treemap (tile size = employment, color = score). Two views (Yrker/Bransjer) and two color modes (KI-eksponering/Agentrisiko). Thresholds used in the UI: "høyt eksponert" = exposure ≥ 6, "kan overta" = agent ≥ 7, "Sårbare yrker" = exposure ≥ 6 and no higher education required. `?yrke=<slug>` opens an occupation directly. Norwegian number formatting (decimal comma, NBSP thousands). Vercel Analytics scripts load from `/_vercel/*` (404 locally, expected).

### Key Data Files

- `yrker.json` — occupations from utdanning.no (descriptions, education, STYRK codes)
- `yrker_ekstra.json` — our own occupations for large STYRK codes utdanning.no does not cover (written by us, no url)
- `styrk_categories.json` — STYRK-08 hierarchy
- `ssb_data.json` — SSB wages (median, lower and upper quartile) and employment keyed by STYRK code
- `ssb_business_data.json` — SSB industry × occupation, enterprises, revenue
- `yrker.csv` — combined dataset
- `scores.json`, `agent_scores.json`, `industry_scores.json` — LLM scores with Norwegian rationales
- `site/data.json`, `site/industries.json` — compact data for the frontend
- `site/og.png` — social preview image (1200×630 screenshot of the site)
