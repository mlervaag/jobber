"""
Build one static page per occupation, an A–Z index and a sitemap.

Each page answers "Hva betyr KI for jobben som …?" for a single occupation:
the exposure and agent scores with their rationales, wages and employment,
where the occupation sits among all Norwegian jobs, and nearby occupations
that are less exposed. The pages are plain HTML, so they can be found by
search engines and shared as links, unlike the canvas treemap.

Reads site/data.json and yrker.json. Writes:
    site/yrke/<slug>/index.html   one page per occupation
    site/yrke/index.html          A–Z list of all occupations
    site/yrke/style.css           shared stylesheet
    site/sitemap.xml, site/robots.txt

Usage:
    uv run python build_pages.py
"""

import html
import json
import math
import os
import re
import shutil
from collections import Counter

SITE_URL = "https://kitrusselen.vercel.app"
OUT_DIR = os.path.join("site", "yrke")

# A safer neighbour must score at least this much lower on exposure, and be
# similar enough that the move is plausible. Below these thresholds the matches
# are mostly noise (a journalist "near" a dancer), so the page says it found none.
SAFER_MARGIN = 2
SAFER_MIN_SCORE = 0.17
SAFER_MIN_TEXT = 0.09
MAX_SAFER = 5
MAX_SIMILAR = 6

SCORE_BANDS = [
    (1, "Minimal", "KI endrer lite i det daglige arbeidet."),
    (3, "Lav", "KI kan hjelpe med enkelte oppgaver, men kjernen i jobben er fysisk eller mellommenneskelig."),
    (5, "Moderat", "En merkbar del av oppgavene kan støttes av KI, men mye krever fortsatt menneskelig tilstedeværelse."),
    (7, "Høy", "Store deler av arbeidet kan endres av KI, og jobben vil trolig se annerledes ut om noen år."),
    (9, "Svært høy", "De fleste kjerneoppgavene kan gjøres eller forsterkes kraftig av KI."),
    (10, "Maksimal", "Nesten alt arbeidet kan i prinsippet automatiseres."),
]

STOPWORDS = set("""
alle andre annen at av bare blant blir bli bruke bruker både da de dem den denne der deres det dette
disse du eller en ene enn er et ett etter for fra før god gode godt ha har hele helt her hos hun hva
hvem hver hvis hvor hvordan i ikke inn innen jobb jobben jobber kan kunne man mange med mellom men
mer mest mot må ofte og også om opp over på samme seg selv sin sine sitt skal slik som store stor
svært til ulike under ut uten vanlig vanlige ved vil være vært yrke yrket arbeid arbeidet arbeider
arbeidsoppgaver oppgaver oppgavene innebære innebærer blant annet kunder kunden ofte gjerne
""".split())


# ── Formatting ─────────────────────────────────────────────────────────

NBSP = "\u00a0"


def fmt_int(n):
    return f"{round(n):,}".replace(",", NBSP)


def fmt_pay(n):
    return f"{fmt_int(n)}{NBSP}kr" if n else "—"


def esc(s):
    return html.escape(s or "", quote=True)


def exposure_rgb(score):
    """Same teal → amber → rose scale as exposureColor() in site/index.html."""
    if score is None:
        return (70, 70, 85)
    t = max(0, min(10, score)) / 10
    if t < 0.4:
        s = t / 0.4
        return (round(34 + s * 170), round(197 - s * 40), round(94 - s * 50))
    if t < 0.7:
        s = (t - 0.4) / 0.3
        return (round(204 + s * 40), round(157 - s * 80), round(44 - s * 10))
    s = (t - 0.7) / 0.3
    return (244, round(77 - s * 14), round(34 + s * 60))


def agent_rgb(score):
    """Same scale as agentColor() in site/index.html."""
    if score is None:
        return (70, 70, 85)
    t = max(0, min(10, score)) / 10
    if t < 0.4:
        s = t / 0.4
        return (round(34 + s * 211), round(197 - s * 39), round(94 - s * 83))
    if t < 0.7:
        s = (t - 0.4) / 0.3
        return (245, round(158 - s * 95), round(11 + s * 12))
    s = (t - 0.7) / 0.3
    return (244, round(63 - s * 10), round(23 + s * 71))


def css_rgb(rgb):
    return "rgb({},{},{})".format(*rgb)


def band(score):
    for upper, name, text in SCORE_BANDS:
        if score <= upper:
            return name, text
    return SCORE_BANDS[-1][1:]


def lower_first(s):
    """'Regnskapsfører' → 'regnskapsfører', but keep acronyms like 'AFIS-fullmektig'."""
    if len(s) > 1 and s[1].isupper():
        return s
    return s[:1].lower() + s[1:]


def excerpt(text, max_chars=420):
    """First sentences of a description, cut at a sentence boundary."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if end > 120:
        return cut[: end + 1]
    return cut.rsplit(" ", 1)[0] + " …"


# ── Similarity ─────────────────────────────────────────────────────────

def tokens(text):
    """Words of four letters or more, cut to seven letters so that inflected
    forms ('regnskapet', 'regnskapsfører') count as the same term."""
    words = re.findall(r"[a-zæøå]{4,}", (text or "").lower())
    return [w[:7] for w in words if w not in STOPWORDS]


def tfidf_vectors(docs):
    """docs: {slug: [tokens]} → {slug: {term: weight}} with unit length."""
    df = Counter()
    for toks in docs.values():
        df.update(set(toks))
    n = len(docs)
    vectors = {}
    for slug, toks in docs.items():
        tf = Counter(toks)
        vec = {t: (1 + math.log(c)) * math.log(n / df[t]) for t, c in tf.items() if df[t] > 1}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        vectors[slug] = {t: v / norm for t, v in vec.items()}
    return vectors


def cosine(a, b):
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b.get(t, 0.0) for t, v in a.items())


def similarity(a, b, vectors, codes):
    """Return (score, text_similarity). The text similarity compares the
    utdanning.no texts (tasks, workplaces, education, traits); the score adds a
    small bonus for a shared STYRK group, main category and education level."""
    text = cosine(vectors[a["slug"]], vectors[b["slug"]])
    score = text
    ca, cb = codes.get(a["slug"], []), codes.get(b["slug"], [])
    if any(x[:3] == y[:3] for x in ca for y in cb):
        score += 0.10
    elif any(x[:2] == y[:2] for x in ca for y in cb):
        score += 0.04
    if a["category"] == b["category"]:
        score += 0.03
    if a["education"] and a["education"] == b["education"]:
        score += 0.03
    return score, text


# ── Page parts ─────────────────────────────────────────────────────────

CSS = """
*, *::before, *::after { margin: 0; padding: 0; box-sizing: border-box; }
:root { --bg:#08080d; --bg2:#0e0e16; --fg:#e2e4ea; --fg2:#8b8d9a; --fg3:#5a5c6a; --accent2:#818cf8; --line:rgba(255,255,255,0.06); }
@font-face { font-family:'Inter'; src:url('https://fonts.gstatic.com/s/inter/v18/UcCo3FwrK3iLTcviYwY.woff2') format('woff2'); font-weight:400 700; font-display:swap; }
body { background:var(--bg); color:var(--fg); font-family:'Inter',-apple-system,BlinkMacSystemFont,'Segoe UI',system-ui,sans-serif; line-height:1.65; -webkit-font-smoothing:antialiased; }
.page { max-width:680px; margin:0 auto; padding:48px 24px 80px; }
a { color:var(--accent2); text-decoration:none; }
a:hover { text-decoration:underline; }
.crumbs { font-size:13px; color:var(--fg3); margin-bottom:36px; }
.crumbs a { color:var(--fg3); }
.crumbs a:hover { color:var(--fg2); }
.eyebrow { font-size:12px; font-weight:600; letter-spacing:0.06em; text-transform:uppercase; color:var(--fg3); margin-bottom:10px; }
h1 { font-size:30px; font-weight:700; letter-spacing:-0.03em; line-height:1.2; margin-bottom:28px; }
h2 { font-size:17px; font-weight:600; letter-spacing:-0.01em; margin:44px 0 14px; }
p { font-size:15px; color:var(--fg2); margin-bottom:14px; }
strong { color:var(--fg); font-weight:600; }
.hero { display:grid; grid-template-columns:auto 1fr; gap:24px; align-items:center; padding:24px; background:var(--bg2); border:1px solid var(--line); border-radius:16px; }
.big { font-size:64px; font-weight:700; letter-spacing:-0.04em; line-height:1; font-variant-numeric:tabular-nums; }
.big small { font-size:22px; color:var(--fg3); font-weight:600; letter-spacing:0; }
.hero-band { font-size:18px; font-weight:600; margin-bottom:4px; }
.hero p { margin:0; font-size:14px; }
.scale { position:relative; height:8px; border-radius:4px; margin:22px 0 6px; background:linear-gradient(90deg, rgb(34,197,94), rgb(204,157,44) 40%, rgb(244,77,34) 70%, rgb(244,63,94)); }
.scale i { position:absolute; top:-5px; width:4px; height:18px; margin-left:-2px; border-radius:2px; background:#fff; box-shadow:0 0 0 2px var(--bg); }
.scale-labels { display:flex; justify-content:space-between; font-size:11px; color:var(--fg3); }
.stats { display:grid; grid-template-columns:repeat(4,1fr); gap:1px; margin-top:16px; background:var(--line); border:1px solid var(--line); border-radius:12px; overflow:hidden; }
.stat { background:var(--bg); padding:14px 16px; }
.stats-3 { grid-template-columns:repeat(3,1fr); }
.stats-2 { grid-template-columns:repeat(2,1fr); }
.stats-1 { grid-template-columns:1fr; }
.stat b { display:block; font-size:17px; font-weight:600; font-variant-numeric:tabular-nums; }
.stat span { font-size:12px; color:var(--fg3); }
.rank { margin-top:18px; font-size:15px; color:var(--fg2); }
.card { padding:18px 20px; border:1px solid var(--line); border-radius:12px; margin-bottom:12px; }
.card-head { display:flex; justify-content:space-between; align-items:baseline; gap:12px; margin-bottom:8px; }
.card-head h3 { font-size:14px; font-weight:600; }
.pill { font-size:12px; font-weight:600; padding:2px 9px; border-radius:999px; font-variant-numeric:tabular-nums; white-space:nowrap; }
.card p { font-size:14px; margin:0; }
.note { font-size:12px; color:var(--fg3); margin-top:8px; }
.list { list-style:none; border-top:1px solid var(--line); }
.list li { border-bottom:1px solid var(--line); }
.list a { display:grid; grid-template-columns:1fr auto; gap:4px 16px; padding:12px 2px; color:var(--fg); }
.list a:hover { text-decoration:none; background:rgba(255,255,255,0.02); }
.list .t { font-size:14px; font-weight:500; }
.list .m { font-size:12px; color:var(--fg3); grid-column:1; }
.list .s { grid-row:1 / span 2; grid-column:2; align-self:center; }
.empty { font-size:14px; color:var(--fg3); }
.actions { display:flex; flex-wrap:wrap; gap:10px; margin-top:28px; }
.btn { display:inline-flex; align-items:center; gap:6px; font:inherit; font-size:13px; font-weight:500; padding:9px 14px; border-radius:9px; border:1px solid rgba(255,255,255,0.12); background:transparent; color:var(--fg); cursor:pointer; }
.btn:hover { background:rgba(255,255,255,0.05); text-decoration:none; }
.btn.primary { background:#6366f1; border-color:#6366f1; }
.btn.primary:hover { background:#5558e6; }
.foot { margin-top:56px; padding-top:20px; border-top:1px solid var(--line); font-size:12px; color:var(--fg3); }
.foot p { font-size:12px; color:var(--fg3); }
.foot a { color:var(--fg2); }
.az { columns:2; column-gap:32px; }
.az h2 { break-after:avoid; margin:28px 0 8px; font-size:15px; }
.az ul { list-style:none; break-inside:avoid-column; }
.az li { font-size:14px; padding:3px 0; display:flex; justify-content:space-between; gap:8px; }
.az li a { color:var(--fg); }
.az li span { color:var(--fg3); font-variant-numeric:tabular-nums; font-size:12px; }
.rlist { list-style:none; border-top:1px solid var(--line); }
.rlist li { display:grid; grid-template-columns:32px minmax(110px,1fr) 2fr 44px; gap:2px 12px; align-items:center; padding:10px 2px; border-bottom:1px solid var(--line); font-size:14px; }
.rlist .rk { color:var(--fg3); font-size:12px; font-variant-numeric:tabular-nums; }
.rlist .nm { font-weight:500; }
.rlist .bar { height:8px; background:rgba(255,255,255,0.04); border-radius:4px; overflow:hidden; }
.rlist .bar i { display:block; height:100%; border-radius:4px; }
.rlist .v { text-align:right; font-variant-numeric:tabular-nums; font-weight:600; }
.rlist .sub { grid-column:2 / -1; font-size:12px; color:var(--fg3); }
#filter { width:100%; font:inherit; font-size:15px; padding:11px 14px; border-radius:10px; border:1px solid rgba(255,255,255,0.1); background:var(--bg2); color:var(--fg); margin-bottom:8px; }
@media (max-width:600px) {
  h1 { font-size:25px; }
  .hero { grid-template-columns:1fr; gap:14px; }
  .big { font-size:52px; }
  .stats, .stats-3 { grid-template-columns:repeat(2,1fr); }
  .stats-3 > :last-child:nth-child(odd) { grid-column:1 / -1; }
  .az { columns:1; }
}
"""

FAVICON = ("data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'>"
           "<text y='.9em' font-size='90'>🤖</text></svg>")

SHARE_JS = """
document.getElementById('share').addEventListener('click', async function () {
  var data = { title: document.title, url: location.href };
  if (navigator.share) {
    try { await navigator.share(data); } catch (e) {}
    return;
  }
  try {
    await navigator.clipboard.writeText(location.href);
    this.textContent = 'Lenke kopiert';
  } catch (e) {
    prompt('Kopier lenken', location.href);
  }
});
"""

FILTER_JS = """
var input = document.getElementById('filter');
var items = Array.prototype.slice.call(document.querySelectorAll('.az li'));
var groups = Array.prototype.slice.call(document.querySelectorAll('.az section'));
input.addEventListener('input', function () {
  var q = input.value.trim().toLowerCase();
  items.forEach(function (li) {
    li.hidden = q && li.getAttribute('data-t').indexOf(q) === -1;
  });
  groups.forEach(function (g) {
    g.hidden = !g.querySelector('li:not([hidden])');
  });
});
"""


def head(title, description, url, og_type="article", image="/og.png"):
    return f"""<!DOCTYPE html>
<html lang="no">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{esc(title)}</title>
<meta name="description" content="{esc(description)}">
<link rel="canonical" href="{esc(url)}">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(description)}">
<meta property="og:type" content="{og_type}">
<meta property="og:url" content="{esc(url)}">
<meta property="og:image" content="{SITE_URL}{image}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:locale" content="nb_NO">
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" href="{FAVICON}">
<link rel="stylesheet" href="/yrke/style.css">
</head>
"""


FOOT = f"""<footer class="foot">
<p>Scorene er anslag laget av en KI-modell ut fra yrkesbeskrivelsen på utdanning.no. De sier noe om hvor mye
KI kan endre arbeidsoppgavene, ikke om jobben forsvinner. Lønn og sysselsetting er fra SSB.
<a href="/about.html">Les om metoden</a>.</p>
<p><a href="/">KI-trusselen</a> · <a href="/yrke/">Alle yrker</a> · <a href="/kommune/">Fylker og kommuner</a> ·
<a href="https://github.com/mlervaag/jobber">Kildekode</a></p>
</footer>
<script defer src="/_vercel/insights/script.js"></script>
"""


def score_pill(score, rgb_fn=exposure_rgb, prefix=""):
    rgb = rgb_fn(score)
    return (f'<span class="pill" style="color:{css_rgb(rgb)};background:rgba({rgb[0]},{rgb[1]},{rgb[2]},0.12)">'
            f"{prefix}{score}/10</span>")


def neighbour_list(items, me):
    rows = []
    for o in items:
        meta = [esc(o["education"] or "Utdanning ikke oppgitt")]
        if o["pay"] and me["pay"]:
            diff = o["pay"] - me["pay"]
            if abs(diff) >= 10000:
                sign = "+" if diff > 0 else "−"
                meta.append(f"{sign}{fmt_int(abs(diff))}{NBSP}kr i året")
            else:
                meta.append("omtrent samme lønn")
        rows.append(
            f'<li><a href="/yrke/{esc(o["slug"])}/"><span class="t">{esc(o["title"])}</span>'
            f'<span class="m">{" · ".join(meta)}</span>'
            f'<span class="s">{score_pill(o["exposure"])}</span></a></li>'
        )
    return '<ul class="list">' + "".join(rows) + "</ul>"


def pct(x):
    return f"{round(x * 100)}{NBSP}%"


def people_section(d, noun):
    """Who works in the occupation, from SSB (fetch_ssb_profile.py)."""
    cells, notes = [], []
    if "women_share" in d:
        cells.append((pct(d["women_share"]), "kvinner"))
    if "age_55_share" in d:
        cells.append((pct(d["age_55_share"]), "er 55 år eller eldre"))
        if d["age_55_share"] >= 0.3:
            notes.append("Mange nærmer seg pensjonsalder, så en del av omstillingen kan skje ved at færre "
                         "nye ansettes, heller enn at folk mister jobben.")
    if "growth_10y" in d:
        g = d["growth_10y"]
        sign = "+" if g > 0 else "−" if g < 0 else ""
        cells.append((f"{sign}{round(abs(g) * 100)}{NBSP}%", "endring i antall sysselsatte siste ti år"))
    if not cells:
        return ""
    stats = "".join(f'<div class="stat"><b>{v}</b><span>{esc(label)}</span></div>' for v, label in cells)
    note = f'<p class="note">{" ".join(notes)}</p>' if notes else ""
    return (f'<h2>Hvem jobber som {esc(noun)}?</h2>'
            f'<div class="stats stats-{len(cells)}">{stats}</div>{note}'
            f'<p class="note">Kilde: SSB, registerbasert sysselsetting. Gjelder yrkeskoden yrket er koblet til.</p>')


def occupation_page(d, info, ctx):
    slug, title = d["slug"], d["title"]
    url = f"{SITE_URL}/yrke/{slug}/"
    exp, agent = d["exposure"], d["agent_autonomy"]
    band_name, band_text = band(exp)
    rgb = exposure_rgb(exp)
    noun = lower_first(title)

    page_title = f"Hva betyr KI for jobben som {noun}? – KI-trusselen"
    description = (f"{title} har KI-eksponering {exp} av 10 ({band_name.lower()}). "
                   f"Se hvorfor, hvor yrket står blant alle norske jobber, og hvilke nærliggende yrker som er tryggere.")

    lower_share = ctx["lower_share"][slug]
    rank = (f"<strong>{round(lower_share * 100)}{NBSP}%</strong> av de sysselsatte i Norge jobber i yrker "
            f"med lavere KI-eksponering enn {esc(noun)}.")

    cat_peers = ctx["by_category"][d["category"]]
    if len(cat_peers) > 1:
        cat_avg = sum(o["exposure"] * (o["jobs"] or 0) for o in cat_peers) / max(1, sum(o["jobs"] or 0 for o in cat_peers))
        cmp = "over" if exp > cat_avg + 0.5 else "under" if exp < cat_avg - 0.5 else "på linje med"
        rank += (f" Innen {esc(d['category'].lower())} er yrket {cmp} snittet "
                 f"({str(round(cat_avg, 1)).replace('.', ',')}).")

    qa = ""
    if d.get("agent_qa_from") is not None:
        qa = f'<p class="note">Justert fra {d["agent_qa_from"]}/10 etter kvalitetskontroll.</p>'

    about = ""
    if info and info.get("description"):
        about = f"""<h2>Om yrket</h2>
<p>{esc(excerpt(info["description"]))}</p>
<p class="note">Fra <a href="{esc(d["url"])}">utdanning.no</a>, der du også finner utdanningsveier.</p>"""

    safer = ctx["safer"][slug]
    if safer:
        safer_html = (f"<p>Yrker som ligner på {esc(noun)} i oppgaver, yrkesgruppe eller utdanning, "
                      f"men som er minst {SAFER_MARGIN} poeng mindre eksponert for KI.</p>"
                      + neighbour_list(safer, d))
    elif exp <= SAFER_MARGIN:
        safer_html = '<p class="empty">Yrket er allerede blant de minst eksponerte, så her er ingen tryggere naboer å vise.</p>'
    else:
        safer_html = '<p class="empty">Fant ingen tydelig beslektede yrker som er klart mindre eksponert.</p>'

    similar_html = neighbour_list(ctx["similar"][slug], d)

    people = people_section(d, noun)

    pay_label = fmt_pay(d["pay"]) if d["pay"] else "—"
    jobs_label = fmt_int(d["jobs"]) if d["jobs"] else "—"

    return head(page_title, description, url, image=f"/og/{slug}.png") + f"""<body>
<main class="page">
<nav class="crumbs"><a href="/">KI-trusselen</a> / <a href="/yrke/">Alle yrker</a> / {esc(title)}</nav>
<div class="eyebrow">{esc(d["category"])}</div>
<h1>Hva betyr KI for jobben som {esc(noun)}?</h1>

<section class="hero" style="border-color:rgba({rgb[0]},{rgb[1]},{rgb[2]},0.35)">
  <div class="big" style="color:{css_rgb(rgb)}">{exp}<small>/10</small></div>
  <div>
    <div class="hero-band">{band_name} KI-eksponering</div>
    <p>{band_text}</p>
  </div>
</section>
<div class="scale" role="img" aria-label="KI-eksponering {exp} av 10"><i style="left:{exp * 10}%"></i></div>
<div class="scale-labels"><span>0 Trygg</span><span>10 Svært eksponert</span></div>

<div class="stats">
  <div class="stat"><b>{pay_label}</b><span>Median årslønn</span></div>
  <div class="stat"><b>{jobs_label}</b><span>Sysselsatte</span></div>
  <div class="stat"><b>{esc(d["education"] or "—")}</b><span>Utdanning</span></div>
  <div class="stat"><b style="color:{css_rgb(agent_rgb(agent))}">{agent}/10</b><span>Agentrisiko</span></div>
</div>
<p class="rank">{rank}</p>

{people}

<h2>Hvorfor {exp} av 10?</h2>
<div class="card">
  <div class="card-head"><h3>KI-eksponering</h3>{score_pill(exp)}</div>
  <p>{esc(d["exposure_rationale"])}</p>
</div>
<div class="card">
  <div class="card-head"><h3>Agentrisiko: kan en KI-agent gjøre jobben selv?</h3>{score_pill(agent, agent_rgb)}</div>
  <p>{esc(d["agent_rationale"])}</p>
  {qa}
</div>

<h2>Tryggere yrker i nærheten</h2>
{safer_html}

<h2>Lignende yrker</h2>
{similar_html}

{about}

<div class="actions">
  <a class="btn primary" href="/?yrke={esc(slug)}">Se yrket i kartet</a>
  <button class="btn" id="share" type="button">Del siden</button>
</div>

{FOOT}
</main>
<script>{SHARE_JS}</script>
</body>
</html>
"""


def index_page(occupations):
    url = f"{SITE_URL}/yrke/"
    groups = {}
    for d in sorted(occupations, key=lambda o: o["title"].lower()):
        first = d["title"][0].upper()
        groups.setdefault(first if first.isalpha() else "#", []).append(d)

    sections = []
    for letter in sorted(groups, key=lambda c: "æøå".find(c.lower()) + 100 if c.lower() in "æøå" else ord(c)):
        lis = "".join(
            f'<li data-t="{esc(d["title"].lower())}"><a href="/yrke/{esc(d["slug"])}/">{esc(d["title"])}</a>'
            f'<span style="color:{css_rgb(exposure_rgb(d["exposure"]))}">{d["exposure"]}</span></li>'
            for d in groups[letter]
        )
        sections.append(f"<section><h2>{esc(letter)}</h2><ul>{lis}</ul></section>")

    return head("Alle yrker A–Å – KI-trusselen",
                f"KI-eksponering for {len(occupations)} norske yrker, fra A til Å. Finn ditt yrke og se hva KI betyr for jobben.",
                url, "website") + f"""<body>
<main class="page">
<nav class="crumbs"><a href="/">KI-trusselen</a> / Alle yrker</nav>
<h1>Alle yrker A–Å</h1>
<p>{len(occupations)} norske yrker med KI-eksponering fra 0 (trygg) til 10 (svært eksponert). Velg et yrke for å se begrunnelsen og tryggere yrker i nærheten.</p>
<input id="filter" type="search" placeholder="Søk etter yrke" autocomplete="off" aria-label="Søk etter yrke">
<div class="az">{"".join(sections)}</div>
{FOOT}
</main>
<script>{FILTER_JS}</script>
</body>
</html>
"""


def region_page(regions_doc):
    """/kommune/: estimated AI exposure for each county and municipality."""
    url = f"{SITE_URL}/kommune/"
    regions = regions_doc["regions"]
    year = regions_doc.get("year") or ""
    counties = sorted((r for r in regions if r["level"] == "fylke"), key=lambda r: -r["exposure"])
    munis = sorted((r for r in regions if r["level"] == "kommune"), key=lambda r: -r["exposure"])
    lo = min(r["exposure"] for r in regions)
    hi = max(r["exposure"] for r in regions)

    def row(r, rank=None):
        width = 8 + 92 * (r["exposure"] - lo) / ((hi - lo) or 1)
        rgb = exposure_rgb(r["exposure"])
        num = f"{r['exposure']:.1f}".replace(".", ",")
        rk = f'<span class="rk">{rank}</span>' if rank else ""
        return (f'<li data-t="{esc(r["name"].lower())}">{rk}<span class="nm">{esc(r["name"])}</span>'
                f'<span class="bar"><i style="width:{width:.0f}%;background:{css_rgb(rgb)}"></i></span>'
                f'<span class="v">{num}</span>'
                f'<span class="sub">{fmt_int(r["employed"])} sysselsatte · '
                f'{round(r["share_knowledge_groups"] * 100)}{NBSP}% i kontor- og kunnskapsyrker</span></li>')

    top, bottom = munis[0], munis[-1]
    return head("Hvor utsatt er jobbene der du bor? – KI-trusselen",
                "Anslått KI-eksponering for jobbene i alle norske fylker og kommuner, ut fra hvilke yrker innbyggerne har.",
                url, "website") + f"""<body>
<main class="page">
<nav class="crumbs"><a href="/">KI-trusselen</a> / Fylker og kommuner</nav>
<h1>Hvor utsatt er jobbene der du bor?</h1>
<p>Jobbene i {esc(top["name"])} er mest utsatt for KI ({f"{top['exposure']:.1f}".replace(".", ",")} av 10), jobbene i
{esc(bottom["name"])} minst ({f"{bottom['exposure']:.1f}".replace(".", ",")}). Forskjellen kommer av hvilke yrker folk har:
der mange jobber med kontor-, fag- og kunnskapsarbeid, er eksponeringen høyere enn der mange jobber med
hendene, i omsorg eller i primærnæringene.</p>

<h2>Fylker</h2>
<ul class="rlist">{"".join(row(r, i + 1) for i, r in enumerate(counties))}</ul>

<h2>Kommuner</h2>
<input id="filter" type="search" placeholder="Finn din kommune" autocomplete="off" aria-label="Finn kommune">
<ul class="rlist az-list">{"".join(row(r, i + 1) for i, r in enumerate(munis))}</ul>

<h2>Slik er tallene laget</h2>
<p>SSB publiserer hvor mange som jobber i hver av de ti hovedgruppene av yrker for hver kommune (tabell 11619,
etter bosted, {esc(str(year))}). Hver hovedgruppe får den gjennomsnittlige KI-eksponeringen for yrkene i gruppen
på landsbasis, vektet etter antall sysselsatte. Kommunens tall er snittet av gruppene, vektet etter hvor mange
innbyggere som jobber i hver av dem. Tallene viser altså forskjeller i yrkessammensetning, ikke forskjeller
innad i et yrke, og små kommuner kan svinge mer fra år til år.</p>
{FOOT}
</main>
<script>{FILTER_JS.replace(".az li", ".az-list li").replace(".az section", ".none")}</script>
</body>
</html>
"""


# ── Build ──────────────────────────────────────────────────────────────

def build_context(occupations, yrker):
    info = {y["slug"]: y for y in yrker}
    codes = {y["slug"]: y.get("styrk08") or [] for y in yrker}

    docs = {}
    for d in occupations:
        y = info.get(d["slug"], {})
        # The title is repeated so that it weighs about as much as a paragraph.
        parts = [d["title"]] * 3 + [y.get(k, "") for k in ("description", "where_work", "education", "traits")]
        docs[d["slug"]] = tokens(" ".join(parts))
    vectors = tfidf_vectors(docs)

    total_jobs = sum(d["jobs"] or 0 for d in occupations) or 1
    lower_share = {
        d["slug"]: sum(o["jobs"] or 0 for o in occupations if o["exposure"] < d["exposure"]) / total_jobs
        for d in occupations
    }

    by_category = {}
    for d in occupations:
        by_category.setdefault(d["category"], []).append(d)

    safer, similar = {}, {}
    for d in occupations:
        ranked = sorted(
            ((*similarity(d, o, vectors, codes), o) for o in occupations if o["slug"] != d["slug"]),
            key=lambda x: (-x[0], x[2]["slug"]),
        )
        similar[d["slug"]] = [o for _, _, o in ranked[:MAX_SIMILAR]]
        safer[d["slug"]] = [
            o for score, text, o in ranked
            if o["exposure"] <= d["exposure"] - SAFER_MARGIN
            and score >= SAFER_MIN_SCORE and text >= SAFER_MIN_TEXT
        ][:MAX_SAFER]

    return info, {"lower_share": lower_share, "by_category": by_category,
                  "safer": safer, "similar": similar}


def main():
    with open("site/data.json", encoding="utf-8") as f:
        occupations = json.load(f)
    with open("yrker.json", encoding="utf-8") as f:
        yrker = json.load(f)

    info, ctx = build_context(occupations, yrker)

    if os.path.isdir(OUT_DIR):
        shutil.rmtree(OUT_DIR)
    for d in occupations:
        os.makedirs(os.path.join(OUT_DIR, d["slug"]), exist_ok=True)
        with open(os.path.join(OUT_DIR, d["slug"], "index.html"), "w", encoding="utf-8") as f:
            f.write(occupation_page(d, info.get(d["slug"]), ctx))
    with open(os.path.join(OUT_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(index_page(occupations))
    with open(os.path.join(OUT_DIR, "style.css"), "w", encoding="utf-8") as f:
        f.write(CSS.lstrip())

    urls = [f"{SITE_URL}/", f"{SITE_URL}/about.html", f"{SITE_URL}/yrke/"]
    if os.path.exists(os.path.join("site", "regions.json")):
        with open(os.path.join("site", "regions.json"), encoding="utf-8") as f:
            regions_doc = json.load(f)
        os.makedirs(os.path.join("site", "kommune"), exist_ok=True)
        with open(os.path.join("site", "kommune", "index.html"), "w", encoding="utf-8") as f:
            f.write(region_page(regions_doc))
        urls.append(f"{SITE_URL}/kommune/")
    urls += [f"{SITE_URL}/yrke/{d['slug']}/" for d in sorted(occupations, key=lambda o: o["slug"])]
    with open(os.path.join("site", "sitemap.xml"), "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n')
        f.writelines(f"  <url><loc>{esc(u)}</loc></url>\n" for u in urls)
        f.write("</urlset>\n")
    with open(os.path.join("site", "robots.txt"), "w", encoding="utf-8") as f:
        f.write(f"User-agent: *\nAllow: /\n\nSitemap: {SITE_URL}/sitemap.xml\n")

    with_safer = sum(1 for d in occupations if ctx["safer"][d["slug"]])
    print(f"Wrote {len(occupations)} occupation pages to {OUT_DIR}/ "
          f"({with_safer} with safer neighbours), the A–Z index, sitemap.xml and robots.txt")


if __name__ == "__main__":
    main()
