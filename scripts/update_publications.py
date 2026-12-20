#!/usr/bin/env python3
"""
Update the publication list on publications.html from public web data.

  1. Reads the list of works from the ORCID public API.
     Preprints, discussion papers, conference abstracts, supplements and
     referee comments are skipped (see is_excluded); only published works remain.
  2. Completes each entry (authors, volume, pages, ...) from Crossref using its DOI.
  3. Writes assets/publications.json (also used as a cache, so only new DOIs are
     looked up on later runs) and rewrites the list in publications.html between
     the markers <!-- PUBS:START --> and <!-- PUBS:END -->.

Usage (from the website folder):
    python3 scripts/update_publications.py            # normal update
    python3 scripts/update_publications.py --refresh  # re-download all Crossref data

Only the Python standard library is needed.
"""
import argparse
import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ORCID = "0000-0003-2440-6104"
MY_SURNAME = "Pozzer"          # highlighted in author lists
MAX_AUTHORS = 12               # longer author lists are shortened with "et al."

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "publications.html"
DATA = ROOT / "assets" / "publications.json"
START, END = "<!-- PUBS:START -->", "<!-- PUBS:END -->"
UA = "personal-website-publication-updater/1.0 (python-urllib)"

# ---- what is NOT listed: preprints and other non-final items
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
            or (w.get("title") or "").lower().startswith("supplementary material"))


TYPE_LABELS = {
    "journal-article": None, "book-chapter": "Book chapter", "book": "Book",
    "conference-paper": "Conference paper",
    "data-set": "Dataset", "report": "Report", "dissertation-thesis": "Thesis",
    "software": "Software", "other": None,
}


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
    return re.sub(r"[^a-z0-9]", "", (t or "").lower())


# ---------------------------------------------------------------- ORCID
def orcid_works():
    d = get_json(f"https://pub.orcid.org/v3.0/{ORCID}/works", {"Accept": "application/json"})
    works = []
    for g in d.get("group", []):
        s = g["work-summary"][0]
        doi = None
        for e in (g.get("external-ids") or {}).get("external-id", []):
            if e.get("external-id-type") == "doi":
                doi = e["external-id-value"].strip().lower()
                doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi)
                break
        date = s.get("publication-date") or {}
        works.append({
            "doi": doi,
            "title": ((s.get("title") or {}).get("title") or {}).get("value"),
            "journal": (s.get("journal-title") or {}).get("value"),
            "year": ((date.get("year") or {}).get("value")),
            "type": s.get("type"),
            "url": (s.get("url") or {}).get("value"),
        })
    return [w for w in works if w["title"]]


# ---------------------------------------------------------------- Crossref
def crossref(doi):
    d = get_json("https://api.crossref.org/works/" + urllib.parse.quote(doi))
    if not d:
        return None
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
        "title": (m.get("title") or [None])[0],
        "journal": (m.get("container-title") or [None])[0],
        "volume": m.get("volume"),
        "issue": m.get("issue"),
        "pages": m.get("page") or m.get("article-number"),
        "year": str(parts[0][0]) if parts[0][0] else None,
    }


# ---------------------------------------------------------------- HTML
def fmt_authors(authors):
    if not authors:
        return ""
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


def entry_html(p):
    title = html.escape(html.unescape(re.sub(r"<[^>]+>", "", p["title"])))   # strip MathML/HTML from titles
    link = f"https://doi.org/{p['doi']}" if p.get("doi") else p.get("url")
    t = f'<a href="{html.escape(link)}">{title}</a>' if link else title
    src = []
    if p.get("journal"):
        src.append(f"<em>{html.escape(html.unescape(p['journal']))}</em>")
    vol = p.get("volume") or ""
    if p.get("issue"):
        vol += f"({p['issue']})"
    if vol:
        src.append(html.escape(vol))
    if p.get("pages"):
        src.append(html.escape(p["pages"]))
    label = TYPE_LABELS.get(p.get("type"), None)
    badge = f' <span class="ptype">{label}</span>' if label else ""
    if p.get("doi"):
        src.append(f'doi:{html.escape(p["doi"])}')
    return ("      <li>"
            f'<div class="t">{t}{badge}</div>'
            + (f'<div class="a">{fmt_authors(p.get("authors"))}</div>' if p.get("authors") else "")
            + f'<div class="j">{", ".join(src)}</div>'
            "</li>")


def build_html(pubs):
    by_year = {}
    for p in pubs:
        by_year.setdefault(p.get("year") or "Undated", []).append(p)
    years = sorted(by_year, key=lambda y: (y == "Undated", -int(y) if y.isdigit() else 0))
    out = [START, f'  <p class="muted" id="pubtotal">{len(pubs)} publications · '
                  f'last updated {time.strftime("%d %B %Y")}</p>']
    for y in years:
        out.append(f'  <div class="pubyear" data-year="{y}">')
        out.append(f"    <h3>{y}</h3>")
        out.append("    <ol>")
        out += [entry_html(p) for p in by_year[y]]
        out.append("    </ol>")
        out.append("  </div>")
    out.append("  " + END)
    return "\n".join(out)


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--refresh", action="store_true", help="ignore cache and re-download all Crossref data")
    args = ap.parse_args()

    cache = {}
    if DATA.exists() and not args.refresh:
        cache = {p["doi"]: p for p in json.loads(DATA.read_text()) if p.get("doi")}

    print(f"Reading ORCID {ORCID} ...")
    works = orcid_works()
    n = len(works)
    works = [w for w in works if not is_excluded(w)]
    print(f"  {n} works on ORCID, {n - len(works)} preprints/abstracts/supplements skipped")

    # de-duplicate by DOI, then by normalised title
    seen_doi, seen_title, uniq = set(), set(), []
    for w in works:
        k = norm_title(w["title"])
        if (w["doi"] and w["doi"] in seen_doi) or k in seen_title:
            continue
        if w["doi"]:
            seen_doi.add(w["doi"])
        seen_title.add(k)
        uniq.append(w)

    todo = [w["doi"] for w in uniq if w["doi"] and not (cache.get(w["doi"]) or {}).get("authors")]
    print(f"  {len(uniq)} unique, {len(todo)} DOIs to look up on Crossref")

    def fetch(doi):
        try:
            return doi, crossref(doi)
        except Exception as e:
            print(f"  ! Crossref failed for {doi}: {e}", file=sys.stderr)
            return doi, None

    fetched = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        for i, (doi, meta) in enumerate(ex.map(fetch, todo), 1):
            fetched[doi] = meta
            if i % 25 == 0 or i == len(todo):
                print(f"  {i}/{len(todo)}")

    pubs = []
    for w in uniq:
        p = dict(w)
        old = cache.get(w["doi"]) if w["doi"] else None
        meta = fetched.get(w["doi"]) if w["doi"] in fetched else None
        if old:
            p.update({k: old.get(k) for k in ("authors", "volume", "issue", "pages") if old.get(k)})
            p["journal"] = old.get("journal") or p["journal"]
            p["year"] = old.get("year") or p["year"]
        if meta:
            p["authors"] = meta["authors"]
            for k in ("volume", "issue", "pages"):
                p[k] = meta[k]
            p["journal"] = meta["journal"] or p["journal"]
            p["year"] = p["year"] or meta["year"]
        pubs.append(p)

    pubs.sort(key=lambda p: (-(int(p["year"]) if (p.get("year") or "").isdigit() else 0), p["title"].lower()))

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
