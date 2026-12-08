"""Search profiles for other industries (profiles/<slug>.json).

The built-in GxP/CSV setup (config.py + scoring.py) stays the default. A profile replaces the
search terms each source sends, the scoring rules and the classification, so the same sources can
monitor e.g. steel returnable containers. Activate with `python -m monitor --profile <slug>`.

Profile JSON:
{
  "slug": "pojemniki-stalowe", "name": "...", "description": "...",
  "keywords": {"pl": [...], "en": [...], "de": [...], "fr": [...]},   # plain phrases -> terms (weight 2)
  "terms": [{"label": "...", "rx": "regex", "weight": 3}],             # optional extra/stronger terms
  "negative": [{"label": "...", "rx": "regex", "weight": 4}],
  "cpv": {"44619300": 3, "50514000": 3},                              # prefix -> bonus
  "cpv_negative": ["446138", "34928480"],                             # prefix -> -3
  "kinds": [{"name": "dostawa", "rx": "..."}, ...],                   # first match on title, then text
  "queries": {"ted": [...], "ezamowienia": [...], "bk": [...], "simap": [...], "boamp": [...]},
  "ted_cpv": ["44619300", ...],                                       # extra TED query by CPV
  "sources": ["ted", "oev", ...], "countries": [], "min_score": 3.0
}
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

ACTIVE: "Profile | None" = None
OTHER = "inne"


def _stem(w: str) -> str:
    if not w.isalpha() or len(w) < 5:
        return re.escape(w)
    return re.escape(w[:-2] if len(w) >= 6 else w[:-1]) + r"\w*"


def _phrase_rx(phrase: str) -> str:
    """Phrase -> regex tolerant to inflection (PL/DE endings) and up to 2 words in between."""
    words = phrase.strip().split()
    if not words:
        return r"(?!x)x"
    return r"\b" + r"(?:\W+\w+){0,2}?\W+".join(_stem(w) for w in words)


@dataclass
class Profile:
    slug: str
    name: str
    description: str = ""
    terms: list[tuple[float, str, re.Pattern]] = field(default_factory=list)
    negative: list[tuple[float, str, re.Pattern]] = field(default_factory=list)
    cpv: dict[str, float] = field(default_factory=dict)
    cpv_negative: list[str] = field(default_factory=list)
    kinds: list[tuple[str, re.Pattern]] = field(default_factory=list)
    queries: dict[str, list[str]] = field(default_factory=dict)
    ted_cpv: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    countries: list[str] = field(default_factory=list)
    min_score: float = 3.0
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict) -> "Profile":
        terms = []
        for lang, words in (d.get("keywords") or {}).items():
            for w in words:
                # "pojemnik stalowy" and "pojemniki stalowe" -> one term (an earlier one already matches it)
                if not any(r.search(w) for _, _, r in terms):
                    terms.append((2.0, w, re.compile(_phrase_rx(w), re.I)))
        for x in d.get("terms") or []:
            terms.append((float(x.get("weight", 3)), x["label"], re.compile(x["rx"], re.I)))
        neg = []
        for x in d.get("negative") or []:
            if isinstance(x, str):   # plain text: case-insensitive match at a word start ("kolejow" -> kolejowy)
                x = {"label": x, "rx": r"\b" + re.escape(x.strip())}
            neg.append((float(x.get("weight", 4)), x["label"], re.compile(x["rx"], re.I)))
        kinds = []
        for k in d.get("kinds") or []:
            rx = k.get("rx") or "|".join(_phrase_rx(w) for w in k.get("words") or []) or r"(?!x)x"
            kinds.append((k["name"], re.compile(rx, re.I)))
        kw = d.get("keywords") or {}
        queries = dict(d.get("queries") or {})
        auto = {"ted": [w for ws in kw.values() for w in ws], "ezamowienia": kw.get("pl", []), "bk": kw.get("pl", []),
                "simap": kw.get("de", []) + kw.get("fr", []), "boamp": [f'"{w}"' for w in kw.get("fr", [])]}
        for src, words in auto.items():
            queries.setdefault(src, words)
        return cls(slug=d["slug"], name=d.get("name", d["slug"]), description=d.get("description", ""),
                   terms=terms, negative=neg, cpv={str(k): float(v) for k, v in (d.get("cpv") or {}).items()},
                   cpv_negative=[str(x) for x in d.get("cpv_negative") or []], kinds=kinds,
                   queries=queries, ted_cpv=[str(x) for x in d.get("ted_cpv") or []],
                   sources=d.get("sources") or [], countries=[c.upper() for c in d.get("countries") or []],
                   min_score=float(d.get("min_score", 3.0)), raw=d)

    def query(self, source: str) -> list[str]:
        return list(self.queries.get(source) or [])


def load(slug: str, root: Path = Path(".")) -> Profile:
    return Profile.from_dict(json.loads((root / "profiles" / f"{slug}.json").read_text(encoding="utf-8")))


def all_slugs(root: Path = Path(".")) -> list[str]:
    return sorted(p.stem for p in (root / "profiles").glob("*.json"))


def activate(p: "Profile | None") -> None:
    global ACTIVE
    ACTIVE = p


def q(source: str, default: list[str]) -> list[str]:
    """Search terms a source should send: the active profile's, else the built-in GxP/CSV list."""
    return ACTIVE.query(source) if ACTIVE is not None else list(default)


LEGACY_TITLE = re.compile(r"^[A-Z][^:]{1,40}-[^:]{1,60}: ")
ISO3 = {"DEU": "DE", "POL": "PL", "CHE": "CH", "AUT": "AT", "FRA": "FR", "GBR": "GB", "UK": "GB", "CZE": "CZ"}


def score_generic(t, p: Profile):
    """Score a Tender against a profile (0–10) and set kind/matched. Mutates and returns t."""
    title = t.title or ""
    # Pre-2024 TED titles are just "Country-City: <CPV label>": the words come from the CPV list, not the buyer.
    legacy = bool(LEGACY_TITLE.match(title))
    if legacy:
        title = ""
    # buyer name counts as context (e.g. a military buyer), never as a title hit
    text = f"{title}\n{t.description or ''}\n{t.buyer or ''}"
    raw, matched, title_hit = 0.0, [], False
    for w, label, rx in p.terms:
        if rx.search(title):
            raw += w * 1.5
            matched.append(label)
            title_hit = True
        elif rx.search(text):
            raw += w
            matched.append(label)
    # CPV: exact 8-digit match (or shorter prefix if the profile gives one); count the best code once.
    # A CPV-only hit counts only for focused notices — building-maintenance tenders list 20+ codes.
    best, best_code = 0.0, ""
    for code in t.cpv or []:
        for prefix, bonus in p.cpv.items():
            if (code == prefix if len(prefix) >= 8 else code.startswith(prefix)) and bonus > best:
                best, best_code = bonus, prefix
    cpv_hit = bool(best) and (title_hit or len(t.cpv or []) <= 5)
    if cpv_hit:
        raw += best
        matched.append(f"CPV {best_code}")
    term_hit = any(not m.startswith("CPV") for m in matched)
    if not matched or not (title_hit or cpv_hit) or (legacy and not (cpv_hit and term_hit)):
        raw = 0.0   # keyword only deep in a long description is not enough
    # Pre-2024 TED titles are just "Country-City: <CPV label>", so judge exclusions on the description too.
    neg_text = f"{t.title}\n{(t.description or '')[:1500]}" if legacy else title
    for w, label, rx in p.negative:
        if rx.search(neg_text):
            raw -= w
            matched.append(f"-{label}")
    if any(c.startswith(tuple(p.cpv_negative)) for c in t.cpv or []) and p.cpv_negative:
        raw -= 3
        matched.append("-CPV wykluczone")
    if p.countries and ISO3.get((t.country or "").upper(), (t.country or "").upper()) not in p.countries:
        raw = 0.0
    t.kind = OTHER
    for name, rx in p.kinds:
        if rx.search(title):
            t.kind = name
            break
    else:
        for name, rx in p.kinds:
            if rx.search(text):
                t.kind = name
                break
    t.score = round(max(0.0, min(10.0, raw)), 1)
    t.matched = list(dict.fromkeys(matched))
    return t
