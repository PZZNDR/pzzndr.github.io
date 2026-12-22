#!/usr/bin/env python3
"""
Update the publication list on publications.html.

Sources, in order of priority:
  1. publications.tex - my official publication list (LaTeX, \\item entries), read from
     scripts/publications.tex (a symlink to the CV folder) or, if missing, from
     ../cv/sections/publications.tex. It is kept private: *.tex is git-ignored.
     Every entry is shown exactly as written there (authors, title, journal).
  2. ORCID public API - adds published works that are not (yet) in the .tex file.
     Preprints, discussion papers, conference abstracts, supplements and referee
     comments are skipped (see is_excluded).
  3. Crossref - completes the ORCID-only entries (authors, volume, pages) via DOI,
     and supplies DOI links for .tex entries that have none (matched by title).

Output: the list in publications.html between <!-- PUBS:START --> and <!-- PUBS:END -->,
and assets/publications.json. Crossref answers are cached in assets/crossref_cache.json,
so later runs only look up new DOIs.

Usage (from the website folder):
    python3 scripts/update_publications.py               # normal update
    python3 scripts/update_publications.py --tex-only    # only the official .tex list
    python3 scripts/update_publications.py --refresh     # re-download all Crossref data
    python3 scripts/update_publications.py --tex PATH    # use another .tex file
    python3 scripts/update_publications.py --check-dois  # also verify every DOI at doi.org

Only the Python standard library is needed.
"""
import argparse
import difflib
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ORCID = "0000-0003-2440-6104"
MY_SURNAME = "Pozzer"          # highlighted in author lists
MAX_AUTHORS = 12               # longer Crossref author lists are shortened with "et al."

ROOT = Path(__file__).resolve().parent.parent
# The official list: scripts/publications.tex (symlink into the CV folder) first, then the CV
# folder itself. *.tex is git-ignored, so the file is never published.
TEX_CANDIDATES = [Path(__file__).resolve().parent / "publications.tex",
                  ROOT.parent / "cv" / "sections" / "publications.tex",
                  ROOT / "publications.tex"]
PAGE = ROOT / "publications.html"
DATA = ROOT / "assets" / "publications.json"
CACHE = ROOT / "assets" / "crossref_cache.json"
START, END = "<!-- PUBS:START -->", "<!-- PUBS:END -->"
UA = "personal-website-publication-updater/1.0 (python-urllib)"

# DOIs (lower case) found on ORCID that should never be shown, e.g. corrections or
# items deliberately left out of the official list.
MANUAL_EXCLUDE_DOIS = set()

# ---- what is NOT listed from ORCID: preprints and other non-final items
EXCLUDE_TYPES = {"preprint"}
EXCLUDE_DOI = re.compile(
    r"egusphere"                                   # EGU abstracts and EGUsphere preprints
    r"|10\.5194/[a-z]+-\d{4}-\d+"                  # Copernicus discussion papers (acp-2021-584, gmd-2024-166, ...)
    r"|10\.5194/(acpd|amtd|gmdd|bgd|essdd|cpd|tcd|hessd|nhessd|osd|sed|esdd|wcd|ard)-"  # old *D journals
    r"|-supplement$"                               # supplementary material
    r"|-(ac|rc|ec|cc)\d+$"                         # author/referee/editor/community comments
    r"|10\.21203/rs\.|10\.22541/|essoar|arxiv|rxiv|preprints\.org",  # preprint servers
    re.I)


def is_excluded(w):
    return (w.get("type") in EXCLUDE_TYPES
            or EXCLUDE_DOI.search(w.get("doi") or "") is not None
            or (w.get("doi") or "") in MANUAL_EXCLUDE_DOIS
            or (w.get("title") or "").lower().startswith("supplementary material"))


TYPE_LABELS = {"book-chapter": "Book chapter", "book": "Book", "conference-paper": "Conference paper",
               "data-set": "Dataset", "report": "Report", "dissertation-thesis": "Thesis", "software": "Software"}


# ---------------------------------------------------------------- helpers
def get_json(url, headers=None, tries=6):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if i == tries - 1:
                raise
            if e.code == 429:   # rate limited: wait as long as the server asks
                time.sleep(int(e.headers.get("Retry-After") or 5) + 2 * i)
                continue
        except Exception:
            if i == tries - 1:
                raise
        time.sleep(2 * (i + 1))


def norm_title(t):
    t = html.unescape(re.sub(r"<[^>]+>", "", t or "")).lower()
    t = re.sub(r"^\s*(technical note|brief communication|letter|review|commentary)\s*:\s*", "", t)
    return re.sub(r"[^a-z0-9]", "", t)


def norm_doi(d):
    if not d:
        return None
    d = d.strip().lower()
    d = re.sub(r"^(https?://)?(dx\.)?doi\.org/", "", d)
    return d.rstrip(".,;)") or None


# ---------------------------------------------------------------- LaTeX list
ACCENTS = {'"': "\u0308", "'": "\u0301", "`": "\u0300", "^": "\u0302", "~": "\u0303",
           "=": "\u0304", ".": "\u0307", "v": "\u030c", "u": "\u0306", "c": "\u0327", "H": "\u030b"}
SYMBOLS = {r"\ss": "ß", r"\ldots": "…", r"\dots": "…", r"\textemdash": "—", r"\textendash": "–",
           r"\&": "&", r"\%": "%", r"\_": "_", r"\o": "ø", r"\O": "Ø", r"\aa": "å", r"\AA": "Å",
           r"\ae": "æ", r"\l": "ł", r"\i": "ı"}
MATH = {r"\alpha": "α", r"\beta": "β", r"\gamma": "γ", r"\delta": "δ", r"\mu": "μ", r"\circ": "°",
        r"\times": "×", r"\pm": "±", r"\sim": "~", r"\cdot": "·", r"\rightarrow": "→"}


def latex_to_text(s):
    """Convert the LaTeX used in the list to plain Unicode text; {\\bf ...} becomes \\x01...\\x02."""
    import unicodedata
    s = re.sub(r"(?<!\\)%.*", "", s)                                  # comments
    s = re.sub(r"\$([^$]*)\$", lambda m: _math(m.group(1)), s)       # inline math
    s = re.sub(r"\{\\bf\s+([^{}]*)\}", "\x01\\1\x02", s)               # bold (my name)
    s = re.sub(r"\\textbf\{([^{}]*)\}", "\x01\\1\x02", s)
    s = re.sub(r"\\([\"'`^~=.]|[vucH](?=[{\s]))\s*\{?\s*\\?([A-Za-z])\}?",
               lambda m: unicodedata.normalize("NFC", m.group(2) + ACCENTS[m.group(1)]), s)
    for k in sorted(SYMBOLS, key=len, reverse=True):
        s = re.sub(re.escape(k) + r"(?![A-Za-z])\s?", SYMBOLS[k].replace("\\", r"\\"), s)
    s = s.replace("``", "").replace("''", "").replace("---", "—").replace("--", "–").replace("~", " ")
    s = re.sub(r"\\[a-zA-Z]+\*?", "", s)                              # any remaining command
    s = s.replace("{", "").replace("}", "").replace("\\", "")
    return re.sub(r"\s+", " ", s).strip()


def _math(m):
    for k, v in MATH.items():
        m = m.replace(k, v)
    m = re.sub(r"_\{?([^}]*)\}?", r"\1", m)
    m = re.sub(r"\^\{?([^}]*)\}?", r"\1", m)
    return m.replace("{", "").replace("}", "").replace("\\", "").strip()


def _braced(s, i):
    """Return (content, end_index) of the {...} group starting at s[i] == '{'."""
    depth = 0
    for j in range(i, len(s)):
        if s[j] == "{":
            depth += 1
        elif s[j] == "}":
            depth -= 1
            if depth == 0:
                return s[i + 1:j], j + 1
    return s[i + 1:], len(s)


DOI_RE = re.compile(r"(?:https?://(?:dx\.)?doi\.org/|doi(?:\.org)?\s*[:/]\s*)(10\.\d{4,9}/[^\s,;]+)", re.I)


def parse_tex(path):
    raw = path.read_text(encoding="utf-8", errors="replace")
    raw = "\n".join(l for l in raw.splitlines() if not l.lstrip().startswith("%"))
    m = re.search(r"\\begin\{etaremune\}(.*)\\end\{etaremune\}", raw, re.S)
    body = m.group(1) if m else raw
    entries, section_year = [], None
    for part in re.split(r"(\\item\b|\\ruleline\{\d{4}\})", body):
        if part.startswith("\\ruleline"):
            section_year = re.search(r"\d{4}", part).group(0)
            continue
        if part == "\\item" or not part.strip():
            continue
        if "\\emph{" not in part:
            continue
        i = part.index("\\emph{")
        authors_tex = part[:i]
        title_tex, end = _braced(part, i + len("\\emph"))
        rest_tex = part[end:]
        doi_m = DOI_RE.search(rest_tex)
        doi = norm_doi(doi_m.group(1)) if doi_m else None
        rest = DOI_RE.sub("", rest_tex)
        rest = re.sub(r"https?://\S+", "", rest)
        years = re.findall(r"\b(19[5-9]\d|20\d\d)\b", rest_tex)
        year = years[-1] if years else section_year
        authors = latex_to_text(authors_tex).rstrip(" :,").strip()
        title = latex_to_text(title_tex).strip(" ,.")
        source = latex_to_text(rest)
        source = re.sub(r",\s*(19[5-9]\d|20\d\d)\s*\.?\s*$", "", source)   # year is shown separately
        source = re.sub(r"(\s*,\s*)+", ", ", source).strip(" ,.:")
        entries.append({"origin": "tex", "authors_text": authors, "title": title, "source": source,
                        "year": year, "doi": doi})
    return entries


# ---------------------------------------------------------------- ORCID / Crossref
def orcid_works():
    d = get_json(f"https://pub.orcid.org/v3.0/{ORCID}/works", {"Accept": "application/json"})
    works = []
    for g in d.get("group", []):
        s = g["work-summary"][0]
        doi = None
        for e in (g.get("external-ids") or {}).get("external-id", []):
            if e.get("external-id-type") == "doi":
                doi = norm_doi(e["external-id-value"])
                break
        date = s.get("publication-date") or {}
        works.append({
            "origin": "orcid", "doi": doi,
            "title": ((s.get("title") or {}).get("title") or {}).get("value"),
            "journal": (s.get("journal-title") or {}).get("value"),
            "year": ((date.get("year") or {}).get("value")),
            "type": s.get("type"),
            "url": (s.get("url") or {}).get("value"),
        })
    return [w for w in works if w["title"]]


def crossref(doi):
    d = get_json("https://api.crossref.org/works/" + urllib.parse.quote(doi))
    if not d:
        return {}
    m = d["message"]
    authors = []
    for a in m.get("author", []):
        fam, giv = a.get("family"), a.get("given", "")
        if fam:
            initials = " ".join(p[0] + "." for p in re.split(r"[\s\-]+", giv) if p)
            authors.append(f"{fam}, {initials}".strip(", "))
        elif a.get("name"):
            authors.append(a["name"])
    parts = (m.get("issued") or {}).get("date-parts") or [[None]]
    return {
        "authors": authors,
        "journal": (m.get("container-title") or [None])[0],
        "volume": m.get("volume"), "issue": m.get("issue"),
        "pages": m.get("page") or m.get("article-number"),
        "year": str(parts[0][0]) if parts[0][0] else None,
    }


# ---------------------------------------------------------------- HTML
def fmt_authors_list(authors):
    shown = authors[:MAX_AUTHORS]
    out = []
    for a in shown:
        e = html.escape(a)
        out.append(f"<strong>{e}</strong>" if a.split(",")[0].strip() == MY_SURNAME else e)
    s = ", ".join(out)
    if len(authors) > MAX_AUTHORS:
        mine = any(a.split(",")[0].strip() == MY_SURNAME for a in shown)
        s += ", et al." + ("" if mine else f" (incl. <strong>{MY_SURNAME}, A.</strong>)")
    return s


def fmt_authors_text(text):
    s = html.escape(text).replace("\x01", "<strong>").replace("\x02", "</strong>")
    if "<strong>" not in s:   # name not marked bold in the .tex: highlight it anyway
        s = re.sub(rf"\b({MY_SURNAME},?\s*A\.?)", r"<strong>\1</strong>", s, count=1)
    if "<strong>" not in s:   # name hidden behind "et al."
        s = s.rstrip(" .,") + f" (incl. <strong>{MY_SURNAME}, A.</strong>)"
    return s


def entry_html(p):
    title = html.escape(html.unescape(re.sub(r"<[^>]+>", "", p["title"])))
    link = f"https://doi.org/{p['doi']}" if p.get("doi") else p.get("url")
    t = f'<a href="{html.escape(link)}">{title}</a>' if link else title
    label = TYPE_LABELS.get(p.get("type"))
    badge = f' <span class="ptype">{label}</span>' if label else ""
    if p["origin"] == "tex":
        authors = fmt_authors_text(p["authors_text"])
        src = [html.escape(p["source"])] if p.get("source") else []
    else:
        authors = fmt_authors_list(p.get("authors") or [])
        src = []
        if p.get("journal"):
            src.append(f"<em>{html.escape(html.unescape(p['journal']))}</em>")
        vol = (p.get("volume") or "") + (f"({p['issue']})" if p.get("issue") else "")
        if vol:
            src.append(html.escape(vol))
        if p.get("pages"):
            src.append(html.escape(p["pages"]))
    if p.get("doi"):
        src.append(f'doi:{html.escape(p["doi"])}')
    return ("      <li>"
            f'<div class="t">{t}{badge}</div>'
            + (f'<div class="a">{authors}</div>' if authors else "")
            + (f'<div class="j">{", ".join(src)}</div>' if src else "")
            + "</li>")


def build_html(pubs):
    by_year = {}
    for p in pubs:
        by_year.setdefault(p.get("year") or "Undated", []).append(p)
    years = sorted(by_year, key=lambda y: (y == "Undated", -int(y) if y.isdigit() else 0))
    out = [START, f'  <p class="muted" id="pubtotal">{len(pubs)} publications · '
                  f'last updated {time.strftime("%d %B %Y")}</p>']
    for y in years:
        out += [f'  <div class="pubyear" data-year="{y}">', f"    <h3>{y}</h3>", "    <ol>"]
        out += [entry_html(p) for p in by_year[y]]
        out += ["    </ol>", "  </div>"]
    out.append("  " + END)
    return "\n".join(out)


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tex", type=Path, help="path to the official LaTeX publication list")
    ap.add_argument("--tex-only", action="store_true", help="do not add works found only on ORCID")
    ap.add_argument("--refresh", action="store_true", help="ignore cache and re-download all Crossref data")
    ap.add_argument("--check-dois", action="store_true", help="verify that every DOI resolves at doi.org")
    args = ap.parse_args()

    # 1. official list
    tex_path = args.tex or next((p for p in TEX_CANDIDATES if p.exists()), None)
    if not tex_path or not tex_path.exists():
        sys.exit("publications.tex not found (looked in: " + ", ".join(str(p) for p in TEX_CANDIDATES) + ")")
    tex = parse_tex(tex_path)
    print(f"Official list {tex_path.relative_to(ROOT) if tex_path.is_relative_to(ROOT) else tex_path}: "
          f"{len(tex)} entries ({sum(1 for e in tex if e['doi'])} with DOI)")

    # 2. ORCID
    print(f"Reading ORCID {ORCID} ...")
    works = orcid_works()
    n = len(works)
    works = [w for w in works if not is_excluded(w)]
    print(f"  {n} works on ORCID, {n - len(works)} preprints/abstracts/supplements skipped")
    seen_doi, seen_title, orcid = set(), set(), []
    for w in works:                                        # de-duplicate ORCID itself
        k = norm_title(w["title"])
        if (w["doi"] and w["doi"] in seen_doi) or k in seen_title:
            continue
        if w["doi"]:
            seen_doi.add(w["doi"])
        seen_title.add(k)
        orcid.append(w)

    # 3. match ORCID works to .tex entries (by DOI, then exact or near-identical title)
    tex_by_doi = {e["doi"]: e for e in tex if e["doi"]}
    orcid_dois = {w["doi"] for w in orcid if w["doi"]}
    tex_titles = {norm_title(e["title"]): e for e in tex}
    tex_keys = list(tex_titles)
    extra = []
    for w in orcid:
        e = tex_by_doi.get(w["doi"]) if w["doi"] else None
        k = norm_title(w["title"])
        if not e:
            e = tex_titles.get(k)
        if not e and len(k) > 25:
            close = difflib.get_close_matches(k, tex_keys, n=1, cutoff=0.9)
            e = tex_titles[close[0]] if close else None
        if e:
            if not e["doi"] and w["doi"]:
                e["doi"] = w["doi"]                        # add a DOI link to the official entry
                e["doi_from"] = "orcid"
            elif e["doi"] and w["doi"] and e["doi"] != w["doi"] and e["doi"] not in orcid_dois:
                print(f"  ! DOI in .tex differs from ORCID, using ORCID's: {e['doi']} -> {w['doi']}"
                      f"  ({e['title'][:50]})")
                e["doi"] = w["doi"]
                e["doi_from"] = "orcid"
        else:
            extra.append(w)

    if args.tex_only:
        extra = []

    # 4. Crossref details for the ORCID-only works
    cache = {} if args.refresh or not CACHE.exists() else json.loads(CACHE.read_text())
    todo = [w["doi"] for w in extra if w["doi"] and w["doi"] not in cache]
    if todo:
        print(f"  looking up {len(todo)} DOIs on Crossref ...")

        def fetch(doi):
            try:
                return doi, crossref(doi)
            except Exception as ex:
                print(f"  ! Crossref failed for {doi}: {ex}", file=sys.stderr)
                return doi, None
        with ThreadPoolExecutor(max_workers=4) as ex:
            for doi, meta in ex.map(fetch, todo):
                if meta is not None:
                    cache[doi] = meta
        CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=1))
    for w in extra:
        meta = cache.get(w["doi"]) or {}
        w["authors"] = meta.get("authors") or []
        for k in ("volume", "issue", "pages"):
            w[k] = meta.get(k)
        w["journal"] = meta.get("journal") or w["journal"]
        w["year"] = w["year"] or meta.get("year")

    # 5. combine: official order within each year, ORCID-only works after them
    pubs = tex + sorted(extra, key=lambda p: p["title"].lower())
    order = {id(p): i for i, p in enumerate(pubs)}
    pubs.sort(key=lambda p: (-(int(p["year"]) if (p.get("year") or "").isdigit() else 0), order[id(p)]))

    print(f"  {len(tex)} from the official list, {len(extra)} added from ORCID"
          + ("" if args.tex_only else " (not in publications.tex):"))
    for w in extra:
        print(f"    + {w.get('year')}  {w.get('doi') or '-'}  {w['title'][:80]}")

    if args.check_dois:
        print("Checking DOIs at doi.org ...")

        def resolves(doi):
            try:
                d = get_json("https://doi.org/api/handles/" + urllib.parse.quote(doi), tries=3)
                return doi, bool(d and d.get("responseCode") == 1)
            except Exception:
                return doi, False
        with ThreadPoolExecutor(max_workers=4) as ex:
            bad = [doi for doi, ok in ex.map(resolves, [p["doi"] for p in pubs if p.get("doi")]) if not ok]
        for doi in bad:
            p = next(p for p in pubs if p.get("doi") == doi)
            print(f"  ! DOI does not resolve: {doi}  ({p['year']}, {p['title'][:60]})")
        print(f"  {len(bad)} broken DOI(s)")

    DATA.write_text(json.dumps(pubs, ensure_ascii=False, indent=1))
    page = PAGE.read_text()
    if START not in page or END not in page:
        sys.exit(f"Markers {START} / {END} not found in {PAGE}")
    pre, rest = page.split(START, 1)
    _, post = rest.split(END, 1)
    PAGE.write_text(pre + build_html(pubs) + post)
    print(f"Wrote {len(pubs)} publications to {PAGE.name} and {DATA.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
