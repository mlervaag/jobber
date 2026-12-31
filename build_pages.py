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

from occupations import load_occupations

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
body { touch-action:manipulation; -webkit-text-size-adjust:100%; background:var(--bg); color:var(--fg); font-family:'Inter',-apple-system,BlinkMacSystemFont,'Segoe UI',system-ui,sans-serif; line-height:1.65; -webkit-font-smoothing:antialiased; }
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
#filter { width:100%; font:inherit; font-size:16px; padding:11px 14px; border-radius:10px; border:1px solid rgba(255,255,255,0.1); background:var(--bg2); color:var(--fg); margin-bottom:8px; }
.tasks { list-style:none; border-top:1px solid var(--line); }
.tasks li { display:grid; grid-template-columns:1fr auto; gap:6px 14px; padding:12px 2px; border-bottom:1px solid var(--line); }
.tasks .tn { font-size:14px; color:var(--fg); }
.tasks .tm { grid-column:1; display:flex; align-items:center; gap:10px; font-size:12px; color:var(--fg3); }
.tasks .tb { flex:0 0 90px; height:6px; border-radius:3px; background:rgba(255,255,255,0.06); overflow:hidden; }
.tasks .tb i { display:block; height:100%; background:var(--fg3); border-radius:3px; }
.tasks .s { grid-row:1 / span 2; grid-column:2; align-self:center; }
.mode { font-size:11px; font-weight:600; padding:1px 7px; border-radius:999px; border:1px solid currentColor; opacity:.9; }
.mode-forsterke { color:#a5b4fc; }
.mode-automatisere { color:#fb923c; }
.mode-lite_paavirket { color:#4ade80; }
.split { display:flex; height:10px; border-radius:5px; overflow:hidden; margin:14px 0 8px; background:rgba(255,255,255,0.06); }
.split i { display:block; height:100%; }
.legend { display:flex; flex-wrap:wrap; gap:6px 18px; font-size:12px; color:var(--fg2); }
.legend span::before { content:""; display:inline-block; width:9px; height:9px; border-radius:2px; margin-right:6px; background:var(--c); vertical-align:-1px; }
.skills { list-style:none; display:grid; gap:8px; }
.skills li { font-size:14px; color:var(--fg); padding:12px 14px 12px 40px; border:1px solid var(--line); border-radius:10px; position:relative; }
.skills li::before { content:"✓"; position:absolute; left:15px; top:11px; color:#4ade80; font-weight:700; }
.ext { display:grid; grid-template-columns:repeat(3,1fr); gap:10px; }
.ext .card { margin:0; }
.ext b { display:block; font-size:16px; font-weight:600; margin:2px 0 4px; }
.ext .src { font-size:11px; letter-spacing:.04em; text-transform:uppercase; color:var(--fg3); font-weight:600; }
.ext p { font-size:12.5px; line-height:1.5; }
.change { font-size:13px; color:var(--fg2); margin-top:10px; }
.facts { display:flex; flex-wrap:wrap; gap:8px; margin-top:14px; }
.facts span { font-size:12px; color:var(--fg2); padding:4px 10px; border-radius:999px; border:1px solid var(--line); background:var(--bg2); }
details.embed { margin-top:18px; font-size:13px; color:var(--fg2); }
details.embed summary { cursor:pointer; color:var(--fg2); }
details.embed textarea { width:100%; margin-top:10px; font:12px/1.5 ui-monospace,Menlo,monospace; padding:10px; border-radius:8px; border:1px solid rgba(255,255,255,0.1); background:var(--bg2); color:var(--fg); resize:vertical; }
.cmp { width:100%; border-collapse:collapse; font-size:14px; }
.cmp th, .cmp td { text-align:left; padding:10px 8px; border-bottom:1px solid var(--line); vertical-align:top; }
.cmp th { color:var(--fg3); font-weight:500; font-size:12px; width:28%; }
.cmp td { color:var(--fg); width:36%; }
.cmp ul { list-style:none; } .cmp li { font-size:13px; color:var(--fg2); }
.pick { display:grid; grid-template-columns:1fr 1fr; gap:10px; margin-bottom:18px; }
.pick input { width:100%; font:inherit; font-size:16px; padding:11px 14px; border-radius:10px; border:1px solid rgba(255,255,255,0.1); background:var(--bg2); color:var(--fg); }
.toplist { list-style:none; counter-reset:n; border-top:1px solid var(--line); }
.toplist li { counter-increment:n; display:grid; grid-template-columns:28px 1fr auto; gap:2px 12px; padding:9px 2px; border-bottom:1px solid var(--line); font-size:14px; }
.toplist li::before { content:counter(n); color:var(--fg3); font-size:12px; font-variant-numeric:tabular-nums; padding-top:2px; }
.toplist .m { grid-column:2; font-size:12px; color:var(--fg3); }
.toplist .s { grid-row:1 / span 2; grid-column:3; align-self:center; }
.kpis { display:grid; grid-template-columns:repeat(3,1fr); gap:1px; background:var(--line); border:1px solid var(--line); border-radius:12px; overflow:hidden; margin:18px 0; }
.kpis div { background:var(--bg); padding:16px; }
.kpis b { display:block; font-size:24px; font-weight:700; letter-spacing:-0.02em; font-variant-numeric:tabular-nums; }
.kpis span { font-size:12px; color:var(--fg3); }
@media (max-width:600px) {
  .ext, .kpis { grid-template-columns:1fr; }
  .pick { grid-template-columns:1fr; }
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
<p>Scorene er anslag laget av en KI-modell (Claude Opus) ut fra yrkesbeskrivelsen, som oftest fra utdanning.no. De sier noe om hvor mye
KI kan endre arbeidsoppgavene, ikke om jobben forsvinner. Lønn og sysselsetting er fra SSB.
<a href="/about.html">Les om metoden</a>.</p>
<p><a href="/">KI-trusselen</a> · <a href="/yrke/">Alle yrker</a> · <a href="/kommune/">Fylker og kommuner</a> ·
<a href="/sammenlign/">Sammenlign yrker</a> · <a href="/presse/">Presse og data</a> ·
<a href="https://github.com/mlervaag/jobber">Kildekode</a></p>
</footer>
<script defer src="/_vercel/insights/script.js"></script>
"""


def score_pill(score, rgb_fn=exposure_rgb, prefix="", label=None):
    rgb = rgb_fn(score)
    return (f'<span class="pill" style="color:{css_rgb(rgb)};background:rgba({rgb[0]},{rgb[1]},{rgb[2]},0.12)">'
            f"{prefix}{score if label is None else label}/10</span>")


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


def code_label(d):
    """'40 269 sysselsatte i yrkeskoden «Tømrere og snekkere»', the number SSB publishes."""
    if not d.get("code_jobs"):
        return ""
    return f"{fmt_int(d['code_jobs'])} sysselsatte i yrkeskoden «{esc(d['code_name'])}»"


def code_note(d, noun, peers):
    """Say what the employment number covers; SSB has no count per occupation."""
    if d.get("group_jobs"):
        return (f'<p class="note">SSB har ingen egen yrkeskode for {esc(noun)}. Lønn og antall gjelder hele hovedgruppen '
                f'«{esc(d["group_name"])}», på tvers av bransjer og nivåer. Lønnen varierer mye innenfor gruppen.</p>')
    if not d.get("code_jobs"):
        return ""
    text = f"SSB teller sysselsatte per yrkeskode, ikke per yrke. Tallet gjelder hele koden «{esc(d['code_name'])}»."
    if peers:
        links = [f'<a href="/yrke/{esc(o["slug"])}/">{esc(lower_first(o["title"]))}</a>' for o in peers[:8]]
        if len(peers) > 8:
            links.append(f"{len(peers) - 8} andre yrker")
        listed = links[0] if len(links) == 1 else ", ".join(links[:-1]) + " og " + links[-1]
        text += f" Den omfatter også {listed}, så vi vet ikke hvor mange som jobber som {esc(noun)}."
    return f'<p class="note">{text}</p>'


def pay_note(d):
    """Half of the employees earn between the quartiles SSB publishes for the code."""
    if not d.get("pay_p25"):
        return ""
    whole_code = " Lønnstallene gjelder hele yrkeskoden." if d.get("code_occupations", 1) > 1 else ""
    return (f'<p class="rank">Halvparten tjener mellom <strong>{fmt_int(d["pay_p25"])}</strong> og '
            f'<strong>{fmt_pay(d["pay_p75"])}</strong> i året. En firedel tjener mindre og en firedel tjener mer.{whole_code}</p>')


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


MODE_LABELS = {
    "forsterke": "KI hjelper",
    "automatisere": "KI kan overta",
    "lite_paavirket": "Lite påvirket",
}
MODE_COLORS = {"forsterke": "#818cf8", "automatisere": "#fb923c", "lite_paavirket": "#22c55e"}
HORIZON_TEXT = {
    "0-2 år": "allerede i løpet av de neste par årene",
    "2-5 år": "om to til fem år",
    "5-10 år": "om fem til ti år",
    "over 10 år": "først om mer enn ti år",
}
ILO_LABELS = ["Ikke eksponert", "Minimal", "Lav (nivå 1 av 4)", "Middels (nivå 2 av 4)",
              "Høy (nivå 3 av 4)", "Svært høy (nivå 4 av 4)"]


def robot_label(x):
    if x < 0.1:
        return "Svært lav"
    if x < 0.5:
        return "Lav"
    if x < 1.0:
        return "Middels"
    return "Høy"


def time_shares(v2):
    """Percent of working time per mode, from the model's overall estimate.

    Not the sum of task times: a task marked «KI kan overta» usually also has
    parts that stay with a person."""
    aut, aug = v2["automate_share"], v2["augment_share"]
    return {"automatisere": aut, "forsterke": aug, "lite_paavirket": max(0, 100 - aut - aug)}


def tasks_section(v2, noun):
    """What in the job is affected: tasks with time share, exposure and mode."""
    if not v2 or not v2.get("tasks"):
        return ""
    tasks = sorted(v2["tasks"], key=lambda t: -t["time_share"])
    shares = time_shares(v2)
    bar = "".join(f'<i style="width:{shares[m]}%;background:{MODE_COLORS[m]}" title="{MODE_LABELS[m]}"></i>'
                  for m in ("automatisere", "forsterke", "lite_paavirket") if shares[m])
    legend = "".join(f'<span style="--c:{MODE_COLORS[m]}">{MODE_LABELS[m]}: {shares[m]}{NBSP}% av tiden</span>'
                     for m in ("automatisere", "forsterke", "lite_paavirket") if shares[m])
    rows = "".join(
        f'<li><span class="tn">{esc(t["task"])}</span>'
        f'<span class="tm"><span class="tb"><i style="width:{min(100, t["time_share"] * 2.5):.0f}%"></i></span>'
        f'{t["time_share"]}{NBSP}% av tiden · <span class="mode mode-{t["mode"]}">{MODE_LABELS[t["mode"]]}</span></span>'
        f'<span class="s">{score_pill(t["exposure"])}</span></li>'
        for t in tasks)
    when = HORIZON_TEXT.get(v2.get("horizon"), "")
    when_html = f" Endringen blir trolig stor på norske arbeidsplasser <strong>{when}</strong>." if when else ""
    return (f'<h2>Hva i jobben blir påvirket?</h2>'
            f'<p>Slik fordeler arbeidstiden til en {esc(noun)} seg, og hva KI kan gjøre med hver del.{when_html}</p>'
            f'<div class="split" role="img" aria-label="Fordeling av arbeidstiden">{bar}</div>'
            f'<div class="legend">{legend}</div>'
            f'<ul class="tasks" style="margin-top:16px">{rows}</ul>'
            f'<p class="note">Fordelingen øverst er et samlet anslag for hele jobben. Den er ikke summen av oppgavene, fordi '
            f'deler av en oppgave kan bli påvirket på en annen måte enn resten. Merket på hver oppgave viser hva som gjelder mest.</p>'
            f'<p class="note">«KI hjelper» betyr at en person fortsatt gjør jobben, men raskere. «KI kan overta» betyr '
            f'at arbeidet kan gjøres uten et menneske. Tallet til høyre er eksponeringen for oppgaven alene.</p>')


def skills_section(v2, noun):
    skills = (v2 or {}).get("protective_skills") or []
    if not skills:
        return ""
    lis = "".join(f"<li>{esc(sk)}</li>" for sk in skills)
    return (f'<h2>Dette gjør deg vanskeligere å erstatte</h2>'
            f'<p>Ferdigheter som gir en {esc(noun)} et forsprang når KI tar over mer av rutinearbeidet.</p>'
            f'<ul class="skills">{lis}</ul>')


def external_section(ext):
    """Other public measures for the same occupation code (fetch_external.py)."""
    if not ext:
        return ""
    cards = []
    if "ilo_level" in ext:
        cards.append(("ILO", ILO_LABELS[ext["ilo_level"]],
                      "FNs arbeidsorganisasjon sin indeks for generativ KI, vurdert oppgave for oppgave for samme yrkeskode."))
    if "observed" in ext:
        cards.append(("Anthropic", f"{round(ext['observed'] * 100)}{NBSP}% i faktisk bruk",
                      "Andel av arbeidsoppgavene i tilsvarende amerikanske yrker der folk allerede bruker Claude til dem."))
    if "robot" in ext:
        cards.append(("Roboter", robot_label(ext["robot"]),
                      "Hvor mye av det fysiske arbeidet dagens roboter kan gjøre, ifølge Anthropic sin robotindeks."))
    if not cards:
        return ""
    html_cards = "".join(f'<div class="card"><span class="src">{esc(a)}</span><b>{esc(b)}</b><p>{esc(c)}</p></div>'
                         for a, b, c in cards)
    return (f'<h2>Hva sier andre målinger?</h2>'
            f'<p>Vår score er én vurdering. Her er tre offentlige målinger for samme type yrke, '
            f'laget på andre måter. Når de peker samme vei, er bildet sikrere.</p>'
            f'<div class="ext">{html_cards}</div>'
            f'<p class="note">ILO: Gmyrek mfl. (2025), ILO Working Paper 140. Anthropic Economic Index (2026). '
            f'Amerikanske yrkeskoder er oversatt til norske, så tallene er grove. <a href="/about.html#kilder">Mer om kildene</a>.</p>')


def change_note(d, prev):
    """One line on how the score moved since the previous scoring run."""
    if not prev or prev.get("exposure") is None:
        return ""
    old, new = prev["exposure"], d["exposure"]
    when = prev.get("label", "forrige vurdering")
    if old == new:
        return f'<p class="change">Samme score som i {esc(when)}.</p>'
    direction = "Opp" if new > old else "Ned"
    return (f'<p class="change">{direction} fra {old}/10 i {esc(when)}. '
            f'<a href="/about.html#endringer">Hvorfor er scorene endret?</a></p>')


def embed_snippet(slug, title):
    return (f'<iframe src="{SITE_URL}/yrke/{slug}/embed.html" title="KI-eksponering for {esc(title)}" '
            f'width="100%" height="170" style="border:0;max-width:480px" loading="lazy"></iframe>')


def embed_page(d):
    """Small card for other sites to embed with an iframe."""
    exp = d["exposure"]
    rgb = exposure_rgb(exp)
    band_name, _ = band(exp)
    noun = lower_first(d["title"])
    return f"""<!DOCTYPE html>
<html lang="no"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{esc(d["title"])} – KI-trusselen</title><meta name="robots" content="noindex">
<link rel="canonical" href="{SITE_URL}/yrke/{esc(d["slug"])}/">
<style>
body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Inter,system-ui,sans-serif; background:#0e0e16; color:#e2e4ea; }}
a.c {{ display:grid; grid-template-columns:auto 1fr; gap:16px; align-items:center; padding:18px 20px; color:inherit; text-decoration:none; border:1px solid rgba({rgb[0]},{rgb[1]},{rgb[2]},0.4); border-radius:14px; height:calc(100vh - 2px); box-sizing:border-box; }}
.n {{ font-size:48px; font-weight:700; line-height:1; color:{css_rgb(rgb)}; letter-spacing:-0.03em; }}
.n small {{ font-size:16px; color:#5a5c6a; }}
.t {{ font-size:16px; font-weight:600; margin-bottom:2px; }}
.b {{ font-size:13px; color:#8b8d9a; }}
.f {{ font-size:11px; color:#5a5c6a; margin-top:8px; }}
.f span {{ color:#818cf8; }}
</style></head>
<body><a class="c" href="{SITE_URL}/yrke/{esc(d["slug"])}/" target="_blank" rel="noopener">
<div class="n">{exp}<small>/10</small></div>
<div><div class="t">KI-eksponering for {esc(noun)}</div><div class="b">{band_name} eksponering · agentrisiko {d["agent_autonomy"]}/10</div>
<div class="f">KI-trusselen · <span>Se hva som påvirkes →</span></div></div>
</a></body></html>
"""


def occupation_page(d, info, ctx):
    slug, title = d["slug"], d["title"]
    url = f"{SITE_URL}/yrke/{slug}/"
    exp, agent = d["exposure"], d["agent_autonomy"]
    band_name, band_text = band(exp)
    rgb = exposure_rgb(exp)
    noun = lower_first(title)

    page_title = f"Hva betyr KI for jobben som {noun}? – KI-trusselen"
    description = (f"{title} har KI-eksponering {exp} av 10 ({band_name.lower()}). "
                   f"Se hvilke oppgaver som påvirkes, hva som gjør deg vanskeligere å erstatte, og hvilke nærliggende yrker som er tryggere.")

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
        source = (f'<p class="note">Fra <a href="{esc(d["url"])}">utdanning.no</a>, der du også finner utdanningsveier.</p>'
                  if d["url"] else
                  '<p class="note">Beskrivelsen er skrevet for KI-trusselen med hjelp av KI, ut fra hva SSB og ILO legger i '
                  'yrkeskoden. Utdanning.no har ingen egen side om yrket.</p>')
        about = f"""<h2>Om yrket</h2>
<p>{esc(excerpt(info["description"]))}</p>
{source}"""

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
    v2 = ctx["v2"].get(slug)
    ext = ctx["external"].get(ctx["styrk"].get(slug, ""))
    tasks = tasks_section(v2, noun)
    skills = skills_section(v2, noun)
    external = external_section(ext)
    change = change_note(d, ctx["previous"].get(slug))

    facts = []
    if v2:
        facts.append(f"Tidshorisont: {esc(v2['horizon'])}")
        facts.append(f"Sikkerhet i vurderingen: {esc(v2['confidence'])}")
    facts_html = f'<div class="facts">{"".join(f"<span>{x}</span>" for x in facts)}</div>' if facts else ""

    pay_label = fmt_pay(d["pay"]) if d["pay"] else "—"
    group = d.get("group_jobs")
    jobs_label = fmt_int(group or d["code_jobs"]) if group or d.get("code_jobs") else "—"
    jobs_unit = "Sysselsatte i hovedgruppen" if group else "Sysselsatte i yrkeskoden"
    jobs_note = code_note(d, noun, ctx["code_peers"].get(slug, []))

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
{change}

<div class="stats">
  <div class="stat"><b>{pay_label}</b><span>Median årslønn</span></div>
  <div class="stat"><b>{jobs_label}</b><span>{jobs_unit}</span></div>
  <div class="stat"><b>{esc(d["education"] or "—")}</b><span>Utdanning</span></div>
  <div class="stat"><b style="color:{css_rgb(agent_rgb(agent))}">{agent}/10</b><span>Agentrisiko</span></div>
</div>
{pay_note(d)}
{jobs_note}
{facts_html}
<p class="rank">{rank}</p>

{tasks}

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

{skills}

{external}

{people}

<h2>Tryggere yrker i nærheten</h2>
{safer_html}

<h2>Lignende yrker</h2>
{similar_html}

{about}

<div class="actions">
  <a class="btn primary" href="/?yrke={esc(slug)}">Se yrket i kartet</a>
  <a class="btn" href="/sammenlign/?a={esc(slug)}">Sammenlign med et annet yrke</a>
  <button class="btn" id="share" type="button">Del siden</button>
</div>
<details class="embed"><summary>Bygg inn på din egen side</summary>
<p class="note">Lim inn koden der du vil vise kortet. Det oppdateres når scorene oppdateres.</p>
<textarea rows="3" readonly onclick="this.select()">{esc(embed_snippet(slug, title))}</textarea>
</details>

{FOOT}
</main>
<script>{SHARE_JS}</script>
</body>
</html>
"""


def load_aliases(occupations, path="search_aliases.json"):
    """Everyday job titles for the search boxes → [[alias, slug, nearest], ...].

    "same" holds other names for an occupation, "nearest" titles that utdanning.no
    does not cover, pointed at the closest one it has. The page says which it is."""
    with open(path, encoding="utf-8") as f:
        groups = json.load(f)
    slugs = {d["slug"] for d in occupations}
    taken = {d["title"].lower() for d in occupations}
    rows = []
    for kind in ("same", "nearest"):
        for slug, names in groups[kind].items():
            if slug not in slugs:
                raise SystemExit(f"{path}: unknown slug {slug!r}")
            for name in names:
                if name.lower() in taken:
                    raise SystemExit(f"{path}: {name!r} is listed twice or is already an occupation title")
                taken.add(name.lower())
                rows.append([name, slug, int(kind == "nearest")])
    return rows


def index_page(occupations, aliases):
    url = f"{SITE_URL}/yrke/"
    names = {}
    for name, slug, _ in aliases:
        names.setdefault(slug, []).append(name.lower())
    groups = {}
    for d in sorted(occupations, key=lambda o: o["title"].lower()):
        first = d["title"][0].upper()
        groups.setdefault(first if first.isalpha() else "#", []).append(d)

    sections = []
    for letter in sorted(groups, key=lambda c: "æøå".find(c.lower()) + 100 if c.lower() in "æøå" else ord(c)):
        lis = "".join(
            f'<li data-t="{esc("|".join([d["title"].lower(), *names.get(d["slug"], [])]))}"><a href="/yrke/{esc(d["slug"])}/">{esc(d["title"])}</a>'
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
                f'{round(r["share_knowledge_groups"] * 100)}{NBSP}% i leder-, kontor- og kunnskapsyrker</span></li>')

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
<p>Leder-, kontor- og kunnskapsyrker er de fire hovedgruppene ledere, akademiske yrker, høyskoleyrker og kontoryrker.
Militære yrker er med, fordi SSB slår dem sammen med høyskoleyrkene i denne tabellen. Lærere, sykepleiere og
ingeniører regnes også med her.</p>
{FOOT}
</main>
<script>{FILTER_JS.replace(".az li", ".az-list li").replace(".az section", ".none")}</script>
</body>
</html>
"""


COMPARE_JS = """
var params = new URLSearchParams(location.search);
var data = [], details = {}, bySlug = {}, aliases = [];
var inA = document.getElementById('a'), inB = document.getElementById('b'), out = document.getElementById('out');
function norm(s) { return (s || '').toLowerCase().normalize('NFD').replace(/[\\u0300-\\u036f]/g, ''); }
function find(q) {
  q = norm(q.trim());
  if (!q) return null;
  var exact = data.find(function (d) { return norm(d.title) === q; });
  if (exact) return exact;
  var alias = aliases.find(function (a) { return norm(a[0]) === q; });
  if (alias) return bySlug[alias[1]];
  return data.find(function (d) { return norm(d.title).indexOf(q) === 0; }) ||
         data.find(function (d) { return norm(d.title).indexOf(q) !== -1; }) || null;
}
function esc(s) { var e = document.createElement('span'); e.textContent = s == null ? '' : String(s); return e.innerHTML; }
function num(n) { return n == null ? '—' : Math.round(n).toLocaleString('nb-NO'); }
function codeJobs(d) {
  if (d.group_jobs) return num(d.group_jobs) + '<br><small>hele hovedgruppen «' + esc(d.group_name) + '»</small>';
  if (!d.code_jobs) return '—';
  return num(d.code_jobs) + '<br><small>«' + esc(d.code_name) + '»' +
    (d.code_occupations > 1 ? ', felles for ' + d.code_occupations + ' yrker' : '') + '</small>';
}
function paySpread(d) { return d.pay_p25 ? num(d.pay_p25) + '–' + num(d.pay_p75) + '\\u00a0kr' : '—'; }
function pct(x) { return x == null ? '—' : Math.round(x * 100) + '\\u00a0%'; }
function color(v) {
  var t = Math.max(0, Math.min(10, v)) / 10, s;
  if (t < 0.4) { s = t / 0.4; return 'rgb(' + Math.round(34 + s * 170) + ',' + Math.round(197 - s * 40) + ',' + Math.round(94 - s * 50) + ')'; }
  if (t < 0.7) { s = (t - 0.4) / 0.3; return 'rgb(' + Math.round(204 + s * 40) + ',' + Math.round(157 - s * 80) + ',' + Math.round(44 - s * 10) + ')'; }
  s = (t - 0.7) / 0.3; return 'rgb(244,' + Math.round(77 - s * 14) + ',' + Math.round(34 + s * 60) + ')';
}
function score(v) { return v == null ? '—' : '<strong style="color:' + color(v) + '">' + v + '/10</strong>'; }
function list(items) { return items && items.length ? '<ul>' + items.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul>' : '—'; }
function tasks(x) {
  if (!x || !x.t) return '—';
  return '<ul>' + x.t.slice(0, 4).map(function (t) { return '<li>' + esc(t[0]) + ' <span style="color:' + color(t[2]) + '">' + t[2] + '</span></li>'; }).join('') + '</ul>';
}
function render() {
  var a = find(inA.value), b = find(inB.value);
  if (!a || !b) { out.innerHTML = '<p class="empty">Skriv inn to yrker for å sammenligne dem.</p>'; return; }
  var da = details[a.slug] || {}, db = details[b.slug] || {};
  var rows = [
    ['', '<a href="/yrke/' + a.slug + '/">' + esc(a.title) + '</a>', '<a href="/yrke/' + b.slug + '/">' + esc(b.title) + '</a>'],
    ['KI-eksponering', score(a.exposure), score(b.exposure)],
    ['Agentrisiko', score(a.agent_autonomy), score(b.agent_autonomy)],
    ['Tid som kan overtas av KI', da.aut != null ? da.aut + '\\u00a0%' : '—', db.aut != null ? db.aut + '\\u00a0%' : '—'],
    ['Tid der KI hjelper', da.aug != null ? da.aug + '\\u00a0%' : '—', db.aug != null ? db.aug + '\\u00a0%' : '—'],
    ['Når merkes det', esc(da.h || '—'), esc(db.h || '—')],
    ['Median årslønn', a.pay ? num(a.pay) + '\\u00a0kr' : '—', b.pay ? num(b.pay) + '\\u00a0kr' : '—'],
    ['Halvparten tjener mellom', paySpread(a), paySpread(b)],
    ['Sysselsatte i yrkeskoden', codeJobs(a), codeJobs(b)],
    ['Utdanning', esc(a.education || '—'), esc(b.education || '—')],
    ['Kvinner', pct(a.women_share), pct(b.women_share)],
    ['Vekst siste ti år', a.growth_10y == null ? '—' : (a.growth_10y > 0 ? '+' : '') + Math.round(a.growth_10y * 100) + '\\u00a0%', b.growth_10y == null ? '—' : (b.growth_10y > 0 ? '+' : '') + Math.round(b.growth_10y * 100) + '\\u00a0%'],
    ['Største oppgaver', tasks(da), tasks(db)],
    ['Gjør deg vanskeligere å erstatte', list(da.sk), list(db.sk)]
  ];
  out.innerHTML = '<table class="cmp">' + rows.map(function (r, i) {
    var cell = i === 0 ? 'th' : 'td';
    return '<tr><th>' + r[0] + '</th><' + cell + '>' + r[1] + '</' + cell + '><' + cell + '>' + r[2] + '</' + cell + '></tr>';
  }).join('') + '</table>';
  var url = '?a=' + a.slug + '&b=' + b.slug;
  if (location.search !== url) history.replaceState(null, '', url);
  document.title = a.title + ' eller ' + b.title + '? – KI-trusselen';
}
Promise.all([fetch('/data.json').then(function (r) { return r.json(); }),
             fetch('/yrke/details.json').then(function (r) { return r.json(); }),
             fetch('/aliases.json').then(function (r) { return r.ok ? r.json() : []; }).catch(function () { return []; })]).then(function (res) {
  data = res[0]; details = res[1]; aliases = res[2];
  data.forEach(function (d) { bySlug[d.slug] = d; });
  var dl = document.getElementById('titles');
  dl.innerHTML = data.slice().sort(function (x, y) { return x.title.localeCompare(y.title, 'nb'); })
    .map(function (d) { return '<option value="' + esc(d.title) + '">'; }).join('');
  if (bySlug[params.get('a')]) inA.value = bySlug[params.get('a')].title;
  if (bySlug[params.get('b')]) inB.value = bySlug[params.get('b')].title;
  render();
  (inA.value ? inB : inA).focus();
});
[inA, inB].forEach(function (el) { el.addEventListener('change', render); el.addEventListener('input', function () { if (find(el.value) && norm(find(el.value).title) === norm(el.value)) render(); }); });
"""


def compare_page():
    url = f"{SITE_URL}/sammenlign/"
    return head("Sammenlign yrker – KI-trusselen",
                "Sett to yrker side om side: KI-eksponering, hvilke oppgaver som påvirkes, lønn og hva som gjør deg vanskeligere å erstatte.",
                url, "website") + f"""<body>
<main class="page">
<nav class="crumbs"><a href="/">KI-trusselen</a> / Sammenlign yrker</nav>
<h1>Sammenlign to yrker</h1>
<p>Vurderer du å bytte jobb eller velge utdanning? Sett to yrker side om side og se hvor utsatt de er for KI, og hvorfor.</p>
<div class="pick">
  <input id="a" list="titles" placeholder="Første yrke, f.eks. regnskapsfører" aria-label="Første yrke" autocomplete="off">
  <input id="b" list="titles" placeholder="Andre yrke, f.eks. revisor" aria-label="Andre yrke" autocomplete="off">
</div>
<datalist id="titles"></datalist>
<div id="out"><p class="empty">Laster …</p></div>
{FOOT}
</main>
<script>{COMPARE_JS}</script>
</body>
</html>
"""


def details_json(occupations, v2):
    """Compact per-occupation details for the compare page."""
    out = {}
    for d in occupations:
        r = v2.get(d["slug"])
        if not r:
            continue
        out[d["slug"]] = {
            "h": r["horizon"], "aug": r["augment_share"], "aut": r["automate_share"],
            "sk": r["protective_skills"],
            "t": [[t["task"], t["time_share"], t["exposure"]] for t in sorted(r["tasks"], key=lambda t: -t["time_share"])],
        }
    return out


def high_exposure_range(scored, styrk, limit=6):
    """Lowest and highest possible number of people in occupations at or above the limit.

    SSB counts per STYRK code. Where a code holds occupations on both sides of the
    limit, nobody knows the split, so count the whole code as below or above it."""
    codes = {}
    for o in scored:
        if o["jobs"]:
            codes.setdefault(styrk.get(o["slug"]) or o["slug"], []).append(o)
    low = high = 0
    for members in codes.values():
        jobs = sum(o["jobs"] for o in members)
        above = [o["exposure"] >= limit for o in members]
        low += jobs if all(above) else 0
        high += jobs if any(above) else 0
    return low, high


def correlation(pairs):
    if len(pairs) < 10:
        return None
    xs, ys = zip(*pairs)
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxy = sum((x - mx) * (y - my) for x, y in pairs)
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    return sxy / math.sqrt(sxx * syy) if sxx and syy else None


def fmt_dec(x, n=1):
    return f"{x:.{n}f}".replace(".", ",")


def top_list(items, meta_fn, score_key="exposure"):
    return '<ol class="toplist">' + "".join(
        f'<li><a href="/yrke/{esc(o["slug"])}/">{esc(o["title"])}</a>'
        f'<span class="m">{meta_fn(o)}</span><span class="s">{score_pill(o[score_key])}</span></li>'
        for o in items) + "</ol>"


def code_list(codes):
    """The largest STYRK codes, each with its occupations and their scores."""
    rows = []
    for name, occs in codes:
        links = ", ".join(f'<a href="/yrke/{esc(o["slug"])}/">{esc(lower_first(o["title"]))}</a> {o["exposure"]}/10'
                          for o in sorted(occs, key=lambda o: -o["exposure"]))
        rows.append(f'<li><span>{esc(name)}<br><small>{links}</small></span>'
                    f'<span class="m">{fmt_int(occs[0]["code_jobs"])} sysselsatte</span></li>')
    return '<ol class="toplist">' + "".join(rows) + "</ol>"


def press_page(occupations, ctx, regions_doc, industries_doc):
    """/presse/: key numbers, top lists, how the scores compare with other
    measures, and where to get the data."""
    url = f"{SITE_URL}/presse/"
    scored = [o for o in occupations if o["exposure"] is not None]
    total = sum(o["jobs"] or 0 for o in scored) or 1
    weighted = sum(o["exposure"] * (o["jobs"] or 0) for o in scored) / total
    high_jobs = sum(o["jobs"] or 0 for o in scored if o["exposure"] >= 6)
    low_jobs, max_jobs = (fmt_int(round(n, -4)) for n in high_exposure_range(scored, ctx["styrk"]))
    big = [o for o in scored if (o["jobs"] or 0) >= 2000]
    jobs_meta = code_label

    most = sorted(big, key=lambda o: (-o["exposure"], -(o["jobs"] or 0)))[:15]
    least = sorted(big, key=lambda o: (o["exposure"], -(o["jobs"] or 0)))[:10]
    codes = {}
    for o in scored:
        if o.get("code_jobs"):
            codes.setdefault(o["code_name"], []).append(o)
    largest = sorted(codes.items(), key=lambda c: -c[1][0]["code_jobs"])[:10]
    agent = sorted(big, key=lambda o: (-(o["agent_autonomy"] or 0), -(o["jobs"] or 0)))[:10]

    changes_html = ""
    prev = ctx["previous"]
    if prev:
        label = next(iter(prev.values()))["label"]
        moved = [(o, o["exposure"] - prev[o["slug"]]["exposure"]) for o in big
                 if o["slug"] in prev and prev[o["slug"]].get("exposure") is not None]
        down = sorted((m for m in moved if m[1] < 0), key=lambda m: (m[1], -(m[0]["jobs"] or 0)))[:8]
        up = sorted((m for m in moved if m[1] > 0), key=lambda m: (-m[1], -(m[0]["jobs"] or 0)))[:8]
        # Same occupations on both sides, so that ones added later do not count as a change
        both = [o for o in scored if prev.get(o["slug"], {}).get("exposure") is not None]
        both_jobs = sum(o["jobs"] or 0 for o in both) or 1
        old_w = sum(prev[o["slug"]]["exposure"] * (o["jobs"] or 0) for o in both) / both_jobs
        new_w = sum(o["exposure"] * (o["jobs"] or 0) for o in both) / both_jobs
        changes_html = f"""<h2 id="endringer">Endringer siden {esc(label)}</h2>
<p>Yrkene ble vurdert på nytt i desember 2026 med en ny og mer grundig metode der jobben deles opp i oppgaver
først. Den nye vurderingen er mer forsiktig: snittet for yrkene som var med begge ganger, gikk fra {fmt_dec(old_w)} til
{fmt_dec(new_w)}. Det meste av endringen kommer av metoden, ikke av at KI har blitt svakere.</p>
<div class="pick"><div><h3 class="eyebrow">Mest ned</h3>{top_list([o for o, _ in down], lambda o: f"fra {prev[o['slug']]['exposure']}/10 · " + jobs_meta(o))}</div>
<div><h3 class="eyebrow">Opp</h3>{top_list([o for o, _ in up], lambda o: f"fra {prev[o['slug']]['exposure']}/10 · " + jobs_meta(o)) if up else '<p class="empty">Ingen store yrker gikk opp.</p>'}</div></div>"""

    regions_html = ""
    if regions_doc:
        counties = sorted((r for r in regions_doc["regions"] if r["level"] == "fylke"), key=lambda r: -r["exposure"])
        regions_html = ('<h2>Fylker</h2><ol class="toplist">' + "".join(
            f'<li><span>{esc(r["name"])}</span><span class="m">{fmt_int(r["employed"])} sysselsatte</span>'
            f'<span class="s">{score_pill(r["exposure"], label=fmt_dec(r["exposure"]))}</span></li>' for r in counties)
            + '</ol><p class="note">Se alle kommuner på <a href="/kommune/">fylker og kommuner</a>.</p>')

    industries_html = ""
    if industries_doc:
        inds = sorted(industries_doc["industries"], key=lambda i: -(i.get("disruption_risk") or 0))
        industries_html = ('<h2>Bransjer</h2><ol class="toplist">' + "".join(
            f'<li><span>{esc(i["name"])}</span><span class="m">{fmt_int((i.get("employed_thousands") or 0) * 1000)} sysselsatte</span>'
            f'<span class="s">{score_pill(i["disruption_risk"])}</span></li>' for i in inds) + "</ol>")

    agree = []
    for key, name in (("ilo_task_mean", "ILO sin indeks for generativ KI"), ("observed", "faktisk KI-bruk fra Anthropic")):
        pairs = [(o["exposure"], ctx["external"][c][key]) for o in scored
                 for c in [ctx["styrk"].get(o["slug"])] if c in ctx["external"] and ctx["external"][c].get(key) is not None]
        r = correlation(pairs)
        if r is not None:
            agree.append(f"<li><strong>{fmt_dec(r, 2)}</strong> med {name} ({len(pairs)} yrker)</li>")
    agree_html = ""
    if agree:
        agree_html = f"""<h2>Stemmer det med andre målinger?</h2>
<p>Scorene våre er laget uavhengig av internasjonale målinger, men følger dem tett. Korrelasjon (1 = helt lik rangering):</p>
<ul class="skills">{"".join(agree)}</ul>
<p class="note">Beregnet på yrkesnivå. Amerikanske yrkeskoder er oversatt til norske, se <a href="/about.html#kilder">kildene</a>.</p>"""

    return head("Presse og data – KI-trusselen",
                "Nøkkeltall, topplister og fri data om hvor utsatte norske yrker er for KI. Til fri bruk med kildehenvisning.",
                url, "website") + f"""<body>
<main class="page">
<nav class="crumbs"><a href="/">KI-trusselen</a> / Presse og data</nav>
<h1>Presse og data</h1>
<p>Tallene og listene her er fritt tilgjengelige. Bruk dem gjerne i saker, presentasjoner og undervisning, og oppgi
<strong>KI-trusselen (kitrusselen.vercel.app)</strong> som kilde.</p>

<div class="kpis">
  <div><b>{len(scored)}</b><span>yrker vurdert</span></div>
  <div><b>{low_jobs}–{max_jobs}</b><span>sysselsatte i yrker med høy eksponering (6+)</span></div>
  <div><b>{fmt_dec(weighted)}</b><span>snittlig eksponering, vektet etter sysselsatte</span></div>
</div>
<p class="note">Antallet med høy eksponering er et spenn fordi SSB teller sysselsatte per yrkeskode, og noen koder har yrker
både over og under 6. Deler vi likt mellom yrkene i hver kode, blir det {fmt_int(round(high_jobs, -4))}.</p>

<h2>Mest eksponerte yrker</h2>
<p>Sortert etter KI-eksponering. SSB teller sysselsatte per yrkeskode, ikke per yrke, og flere yrker kan ha samme kode.
Tallene gjelder derfor hele koden. Små yrker er utelatt: Listene tar bare med yrker der koden har minst 2 000 sysselsatte
for hvert yrke vi har i den.</p>
{top_list(most, jobs_meta)}

<h2>Minst eksponerte yrker</h2>
{top_list(least, jobs_meta)}

<h2>Høyest agentrisiko</h2>
<p>Yrker der en KI-agent i størst grad kan gjøre jobben selv, ikke bare hjelpe.</p>
{top_list(agent, jobs_meta, "agent_autonomy")}

<h2>De største yrkeskodene</h2>
<p>Sysselsatte per yrkeskode, med yrkene vi har vurdert i hver kode og KI-eksponeringen deres.</p>
{code_list(largest)}

{regions_html}
{industries_html}
{changes_html}
{agree_html}

<h2>Last ned</h2>
<ul class="skills">
  <li><a href="/data/kitrusselen-yrker.csv">Alle yrker som CSV</a> (score, begrunnelse, lønn, utdanning og sysselsatte
  i yrkeskoden). Kolonnen <code>beregningsvekt</code> er kodens sysselsatte delt likt på yrkene i den. Bruk den til summer og
  snitt, ikke som antall i yrket.</li>
  <li><a href="/data.json">Yrker som JSON</a> · <a href="/industries.json">Bransjer som JSON</a> · <a href="/regions.json">Fylker og kommuner som JSON</a></li>
  <li>Delingsbilde for hvert yrke: <code>/og/&lt;yrke&gt;.png</code>, for eksempel <a href="/og/regnskapsfoerer.png">regnskapsfører</a></li>
  <li>Hvert yrke kan bygges inn på andre nettsider. Se «Bygg inn» nederst på yrkessiden.</li>
</ul>

<h2>Metode i korte trekk</h2>
<p>Hvert yrke er vurdert ut fra beskrivelsen på utdanning.no. {sum(not o["url"] for o in scored)} store yrker som mangler der, har vi beskrevet selv. Jobben deles først opp i de viktigste oppgavene med
andel av arbeidstiden, så vurderes hver oppgave. Scoren fra 0 til 10 sier hvor mye av arbeidet KI kan gjøre eller
endre, ikke om jobben forsvinner. Lønn, sysselsetting, kjønn og alder er fra SSB. <a href="/about.html">Les hele metoden</a>.</p>
<p>Spørsmål og feil kan meldes på <a href="https://github.com/mlervaag/jobber/issues">GitHub</a>.</p>
{FOOT}
</main>
</body>
</html>
"""


def data_csv(occupations, ctx):
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["yrke", "slug", "styrk08", "kategori", "ki_eksponering", "agentrisiko", "tidshorisont",
                "andel_tid_ki_hjelper", "andel_tid_ki_overtar", "median_aarslonn", "nedre_kvartil_aarslonn", "ovre_kvartil_aarslonn", "yrkeskode_navn",
                "sysselsatte_i_yrkeskoden", "yrker_i_yrkeskoden", "beregningsvekt", "utdanning",
                "andel_kvinner", "vekst_10_aar", "begrunnelse", "url"])
    for o in sorted(occupations, key=lambda o: o["title"].lower()):
        v2 = ctx["v2"].get(o["slug"], {})
        w.writerow([o["title"], o["slug"], ctx["styrk"].get(o["slug"], ""), o["category"], o["exposure"],
                    o["agent_autonomy"], v2.get("horizon", ""), ctx["details"].get(o["slug"], {}).get("aug", ""), ctx["details"].get(o["slug"], {}).get("aut", ""),
                    o["pay"] or "", o.get("pay_p25", ""), o.get("pay_p75", ""), o.get("code_name") or (f'{o["group_name"]} (hele hovedgruppen)' if o.get("group_name") else ""),
                    o.get("code_jobs") or o.get("group_jobs", ""),
                    o.get("code_occupations", ""), o["jobs"] or "", o["education"] or "", o.get("women_share", ""),
                    o.get("growth_10y", ""), o["exposure_rationale"], f"{SITE_URL}/yrke/{o['slug']}/"])
    return buf.getvalue()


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

    by_code = {}
    for d in occupations:
        if d.get("code_jobs"):
            by_code.setdefault(d["code_name"], []).append(d)
    code_peers = {d["slug"]: [o for o in group if o is not d] for group in by_code.values() for d in group}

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

    return info, {"lower_share": lower_share, "by_category": by_category, "code_peers": code_peers,
                  "safer": safer, "similar": similar, **load_extras()}


MONTHS = ["januar", "februar", "mars", "april", "mai", "juni", "juli", "august",
          "september", "oktober", "november", "desember"]


def load_history():
    """Occupation score snapshots in scoring/history/ (<version>_<date>.json),
    oldest first: [(label, {slug: row})]."""
    folder = os.path.join("scoring", "history")
    snaps = []
    for name in os.listdir(folder) if os.path.isdir(folder) else []:
        m = re.match(r"(\d{4}-\d{2})-v\w*_(\d{4})-(\d{2})-\d{2}\.json$", name)
        if not m:
            continue
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            rows = {r["slug"]: r for r in json.load(f)}
        snaps.append((f"{m.group(2)}-{m.group(3)}", f"{MONTHS[int(m.group(3)) - 1]} {m.group(2)}", rows))
    snaps.sort()
    return [(label, rows) for _, label, rows in snaps]


def load_extras():
    """Task breakdown (scores_v2.json), outside measures (external_scores.json),
    STYRK code per occupation and the previous scoring run, where present."""
    def load(path, default):
        if not os.path.exists(path):
            return default
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    v2 = {r["slug"]: r for r in load("scores_v2.json", [])}
    external = load("external_scores.json", {}).get("occupations", {})
    styrk = {}
    if os.path.exists("yrker.csv"):
        import csv
        with open("yrker.csv", encoding="utf-8") as f:
            styrk = {r["slug"]: r["styrk_code"] for r in csv.DictReader(f)}
    history = load_history()
    previous = {}
    if len(history) >= 2:
        label, rows = history[-2]
        previous = {slug: {**r, "label": label} for slug, r in rows.items()}
    return {"v2": v2, "external": external, "styrk": styrk, "previous": previous,
            "history": history}


def main():
    with open("site/data.json", encoding="utf-8") as f:
        occupations = json.load(f)
    yrker = load_occupations()

    info, ctx = build_context(occupations, yrker)
    aliases = load_aliases(occupations)
    with open(os.path.join("site", "aliases.json"), "w", encoding="utf-8") as f:
        json.dump(aliases, f, ensure_ascii=False, separators=(",", ":"))

    if os.path.isdir(OUT_DIR):
        shutil.rmtree(OUT_DIR)
    for d in occupations:
        os.makedirs(os.path.join(OUT_DIR, d["slug"]), exist_ok=True)
        with open(os.path.join(OUT_DIR, d["slug"], "index.html"), "w", encoding="utf-8") as f:
            f.write(occupation_page(d, info.get(d["slug"]), ctx))
        with open(os.path.join(OUT_DIR, d["slug"], "embed.html"), "w", encoding="utf-8") as f:
            f.write(embed_page(d))
    with open(os.path.join(OUT_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(index_page(occupations, aliases))
    with open(os.path.join(OUT_DIR, "style.css"), "w", encoding="utf-8") as f:
        f.write(CSS.lstrip())

    ctx["details"] = details_json(occupations, ctx["v2"])
    with open(os.path.join(OUT_DIR, "details.json"), "w", encoding="utf-8") as f:
        json.dump(ctx["details"], f, ensure_ascii=False, separators=(",", ":"))
    os.makedirs(os.path.join("site", "sammenlign"), exist_ok=True)
    with open(os.path.join("site", "sammenlign", "index.html"), "w", encoding="utf-8") as f:
        f.write(compare_page())

    urls = [f"{SITE_URL}/", f"{SITE_URL}/about.html", f"{SITE_URL}/yrke/", f"{SITE_URL}/sammenlign/"]
    if os.path.exists(os.path.join("site", "regions.json")):
        with open(os.path.join("site", "regions.json"), encoding="utf-8") as f:
            regions_doc = json.load(f)
        os.makedirs(os.path.join("site", "kommune"), exist_ok=True)
        with open(os.path.join("site", "kommune", "index.html"), "w", encoding="utf-8") as f:
            f.write(region_page(regions_doc))
        urls.append(f"{SITE_URL}/kommune/")
    else:
        regions_doc = None
    industries_doc = None
    if os.path.exists(os.path.join("site", "industries.json")):
        with open(os.path.join("site", "industries.json"), encoding="utf-8") as f:
            industries_doc = json.load(f)
    os.makedirs(os.path.join("site", "presse"), exist_ok=True)
    with open(os.path.join("site", "presse", "index.html"), "w", encoding="utf-8") as f:
        f.write(press_page(occupations, ctx, regions_doc, industries_doc))
    os.makedirs(os.path.join("site", "data"), exist_ok=True)
    with open(os.path.join("site", "data", "kitrusselen-yrker.csv"), "w", encoding="utf-8", newline="") as f:
        f.write(data_csv(occupations, ctx))
    urls.append(f"{SITE_URL}/presse/")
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
