"""Run one or all industry profiles (profiles/*.json) and write data/profiles/<slug>/ + the bundle page."""
from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from pathlib import Path

from . import profile as prof
from .http import session
from .sources import DEFAULT_SOURCES, MAX_DAYS_BACK, SOURCES
from .store import Store

log = logging.getLogger("monitor.profile")
NOT_FOR_PROFILES = {"freelancermap", "fts"}   # freelancermap search is GxP keyword pages only


def run_one(slug: str, a, today: date, s) -> dict:
    p = prof.load(slug, a.root)
    prof.activate(p)
    out_dir = a.root / "data" / "profiles" / slug
    out_dir.mkdir(parents=True, exist_ok=True)
    store = Store(out_dir / "tenders.json")
    score_fn = lambda t: prof.score_generic(t, p)  # noqa: E731
    names = p.sources or [x for x in DEFAULT_SOURCES if x not in NOT_FOR_PROFILES]
    if a.sources and a.sources != ",".join(DEFAULT_SOURCES):
        names = [x for x in a.sources.split(",") if x.strip()]
    stats, new = {}, 0
    for name in names:
        fetch = SOURCES.get(name)
        if not fetch or name in NOT_FOR_PROFILES:
            continue
        days = min(a.days_back, MAX_DAYS_BACK.get(name, a.days_back))
        since = today - timedelta(days=days)
        try:
            tenders = fetch(s, since)
        except Exception as e:  # noqa: BLE001
            log.exception("[%s] source %s failed", slug, name)
            stats[name] = f"BŁĄD: {type(e).__name__}: {str(e)[:200]}"
            continue
        relevant = [t for t in map(score_fn, tenders) if t.score >= p.min_score]
        n_new = sum(1 for t in relevant if store.upsert(t, today))
        new += n_new
        stats[name] = f"ok — przeskanowano {len(tenders)}, istotnych {len(relevant)}, nowych {n_new} (okno {days} dni)"
        log.info("[%s] %s: %s", slug, name, stats[name])
    store.rescore(score_fn, p.min_score)
    store.save()
    meta = {"slug": slug, "name": p.name, "description": p.description, "run": today.isoformat(),
            "stats": stats, "new": new, "count": len(store.items)}
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    prof.activate(None)
    return meta


def run_profiles(a) -> int:
    today = date.today()
    s = session()
    slugs = prof.all_slugs(a.root) if a.profile == "all" else [x.strip() for x in a.profile.split(",") if x.strip()]
    for slug in slugs:
        run_one(slug, a, today, s)
    from .profile_report import write_bundle
    write_bundle(a.root, today)
    return 0
