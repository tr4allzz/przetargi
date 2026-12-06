"""One self-contained page for all industry profiles: results per profile + a profile editor.

The editor runs in the published artifact: it saves drafts to the artifact's db (`profiles/<slug>`) and can
ask Claude (`sample`) to propose keywords/CPV from a plain description. Claude then commits the draft to
profiles/<slug>.json in the repo; the daily GitHub Actions run scans it.
"""
from __future__ import annotations

import html
import json
import re
from datetime import date
from pathlib import Path

from . import bidguide, report
from . import profile as prof
from .html_report import _row
from .models import Tender

SOURCES_ALL = ["ted", "oev", "simap", "boamp", "contracts_finder", "ezamowienia", "bk"]


def _profile_data(root: Path, slug: str, today: date) -> dict | None:
    pfile = root / "profiles" / f"{slug}.json"
    raw = json.loads(pfile.read_text(encoding="utf-8"))
    p = prof.Profile.from_dict(raw)
    d_dir = root / "data" / "profiles" / slug
    items = list(json.loads((d_dir / "tenders.json").read_text(encoding="utf-8")).values()) \
        if (d_dir / "tenders.json").exists() else []
    meta = json.loads((d_dir / "meta.json").read_text(encoding="utf-8")) if (d_dir / "meta.json").exists() else {}
    first_seen = {d.get("key") or f"{d['source']}:{d['source_id']}": d.get("first_seen", "") for d in items}
    cases = report.merge_cases([Tender.from_dict(d) for d in items])
    t_iso = today.isoformat()
    open_ = sorted([c for c in cases if report._is_open(c, t_iso)], key=lambda c: (c["deadline"], -c["score"]))
    closed = [c for c in cases if c not in open_]
    results = sorted([c for c in closed if c["winners"] or c["award_value"]], key=report._date_of, reverse=True)
    rest = sorted([c for c in closed if c not in results], key=lambda c: (-c["score"], report._date_of(c)))
    kinds = [k for k, _ in p.kinds] + [prof.OTHER]
    g = bidguide.guide(cases, groups=[(k, {k}) for k in kinds])
    return {
        "slug": slug, "name": p.name, "description": p.description, "raw": raw, "meta": meta,
        "kinds": kinds,
        "tabs": {"open": [_row(c, first_seen) for c in open_], "results": [_row(c, first_seen) for c in results],
                 "rest": [_row(c, first_seen) for c in rest]},
        "guideHtml": bidguide.to_html(g, generic=True),
    }


def build_bundle(root: Path, today: date) -> str:
    profiles = [x for s in prof.all_slugs(root) if (x := _profile_data(root, s, today))]
    data = {"today": today.isoformat(),
            "recent": date.fromordinal(today.toordinal() - 2).isoformat(),
            "profiles": profiles, "sourcesAll": SOURCES_ALL}
    blob = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    css = re.search(r"<style>(.*?)</style>", __import__("monitor.html_report", fromlist=["TEMPLATE"]).TEMPLATE,
                    re.S).group(1)
    return TEMPLATE.replace("/*CSS*/", css).replace("__DATA__", blob)


def write_bundle(root: Path, today: date) -> Path:
    out = root / "data" / "profiles" / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build_bundle(root, today), encoding="utf-8")
    return out


TEMPLATE = r"""<!DOCTYPE html>
<html lang="pl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Monitor przetargów — profile branżowe</title>
<style>/*CSS*/
.top{display:flex;gap:12px;align-items:center;flex-wrap:wrap}
.top select{font-weight:600}
.pdesc{color:var(--muted);font-size:13px;margin:6px 0 0;max-width:900px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:12px}
@media (max-width:800px){.grid2{grid-template-columns:1fr}}
.field{display:flex;flex-direction:column;gap:4px;margin-bottom:10px}
.field label{font-size:12.5px;color:var(--muted);font-weight:600}
.field textarea{font:inherit;color:var(--fg);background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px 10px;min-height:70px;resize:vertical}
.btn{font:inherit;border:1px solid var(--accent);background:var(--accent);color:#fff;border-radius:8px;padding:8px 14px;cursor:pointer}
.btn.sec{background:transparent;color:var(--accent)}
.btn:disabled{opacity:.5;cursor:default}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chips label{display:flex;gap:5px;align-items:center;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:4px 9px;font-size:13px}
.msg{font-size:13px;margin-top:8px}
.kw{display:flex;flex-wrap:wrap;gap:4px;margin:4px 0 10px}
.kw span{background:var(--line);border-radius:9px;padding:1px 8px;font-size:12px}
.kw span.neg{background:var(--red-bg);color:var(--red)}
</style>
</head>
<body>
<div class="wrap">
<div class="top"><h1 style="margin:0">Monitor przetargów</h1><select id="prof"></select></div>
<p class="pdesc" id="pdesc"></p>
<div class="kpis" id="kpis"></div>
<div class="tabs" id="tabs"></div>
<div class="bar" id="bar">
  <input type="search" id="q" placeholder="Szukaj: tytuł, zamawiający, zwycięzca…">
  <select id="country"><option value="">Wszystkie kraje</option></select>
  <select id="kind"><option value="">Każdy typ</option></select>
  <select id="minscore"><option value="0">Każdy score</option><option value="5">score ≥ 5</option><option value="7">score ≥ 7</option></select>
  <label class="ck"><input type="checkbox" id="onlynew"> tylko nowe (2 dni)</label>
</div>
<div id="view"></div>
</div>
<script id="data" type="application/json">__DATA__</script>
<script>
const D = JSON.parse(document.getElementById('data').textContent);
const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const safeUrl = u => /^https:\/\//.test(u || '') ? u : '#';
const fmt = iso => { const m = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}:\d{2}))?/.exec(iso || ''); if (!m) return iso || '';
  return `${m[3]}.${m[2]}.${m[1]}` + (m[4] && m[4] !== '00:00' ? ' ' + m[4] : ''); };
const daysLeft = iso => Math.round((new Date(iso.slice(0,10)) - new Date(D.today)) / 864e5);
const isNew = r => r.first_seen && r.first_seen >= D.recent;
const store = { get(k){ try { return localStorage.getItem('pp.' + k); } catch(e) { return null; } },
  set(k, v){ try { localStorage.setItem('pp.' + k, v); } catch(e) {} } };
const TABS = [['otwarte','Otwarte','open'],['wyniki','Wyniki (do wyceny)','results'],['pozostale','Pozostałe','rest'],
  ['jak-startowac','Jak startować',null],['profil','Parametry profilu',null],['edytor','Nowy / edytuj profil',null]];
let P = null, cur = 'otwarte', sort = null, openRow = null;

function filtered(rows) {
  const q = $('#q').value.trim().toLowerCase(), cc = $('#country').value, k = $('#kind').value,
    ms = +$('#minscore').value, nw = $('#onlynew').checked;
  let out = rows.filter(r => (!cc || r.country === cc) && (!k || r.kind === k) && r.score >= ms && (!nw || isNew(r)) &&
    (!q || [r.title, r.buyer, (r.winners||[]).join(' '), r.kind].join(' ').toLowerCase().includes(q)));
  if (sort) { const [key, dir] = sort; out = [...out].sort((a, b) => { const x = a[key] ?? '', y = b[key] ?? '';
    return (typeof x === 'number' ? x - y : String(x).localeCompare(String(y), 'pl', {numeric:true})) * dir; }); }
  return out;
}
function details(r) {
  const f = [['Typ', r.kind], ['Źródło', r.source], ['Publikacja', fmt(r.published)], ['Termin', fmt(r.deadline)],
    ['Wartość szacunkowa', r.estimated_value], ['Kwota umowy', r.award_value], ['Liczba ofert', r.offers],
    ['Najniższa – najwyższa', r.lowest_offer || r.highest_offer ? `${r.lowest_offer || '?'} – ${r.highest_offer || '?'}` : ''],
    ['Zwycięzca', (r.winners || []).join(', ')], ['Kryteria', (r.criteria || []).join(', ')], ['Tryb', r.procedure],
    ['Umowa ramowa', r.framework], ['Realizacja', r.duration], ['Wadium', r.deposit], ['Warunki udziału', r.conditions],
    ['Dopasowania', (r.matched || []).join(', ')], ['Score', r.score.toFixed(1)]];
  const links = (r.links || []).map(([n, u]) => `<a href="${esc(safeUrl(u))}" target="_blank" rel="noopener">${esc(n)}</a>`).join(' · ');
  return `<dl>${f.filter(x => x[1]).map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join('')}` +
    (links ? `<dt>Ogłoszenia</dt><dd>${links}</dd>` : '') + '</dl>';
}
const COLS = {
  otwarte: [['deadline','Termin'],['title','Przedmiot'],['buyer','Zamawiający'],['kind','Typ','hide-m'],['estimated_value','Szacunek','num hide-m'],['score','Score','num']],
  wyniki: [['date','Data'],['title','Przedmiot'],['buyer','Zamawiający'],['offers','Ofert','num'],['award_value','Umowa','num'],['winners','Zwycięzca']],
  pozostale: [['date','Data'],['title','Przedmiot'],['buyer','Zamawiający'],['kind','Typ','hide-m'],['score','Score','num']],
};
function cell(r, k) {
  if (k === 'title') return `<div class="clamp" title="${esc(r.title)}"><a href="${esc(safeUrl(r.url))}" target="_blank" rel="noopener">${esc(r.title)}</a>${isNew(r) ? ' <span class="pill new">nowe</span>' : ''}</div>`;
  if (k === 'score') return `<span class="sc">${r.score.toFixed(1)}</span>`;
  if (k === 'date' || k === 'published') return esc(fmt(r[k]));
  if (k === 'deadline') { const n = daysLeft(r.deadline); const cls = n <= 7 ? 'dl-red' : n <= 21 ? 'dl-amber' : '';
    return `<span class="pill ${cls}">${esc(fmt(r.deadline))}</span><div class="muted" style="font-size:12px">za ${n} dni</div>`; }
  if (k === 'buyer') return `<div class="clamp">${esc(r.buyer)} <span class="muted">· ${esc(r.country)}</span></div>`;
  if (k === 'winners') return `<div class="clamp">${esc((r.winners || []).join(', ')) || '<span class="muted">—</span>'}</div>`;
  return esc(r[k]) || '<span class="muted">—</span>';
}
function table(id, rows) {
  if (!rows.length) return '<div class="empty">Brak pozycji dla tych filtrów.</div>';
  const cols = COLS[id];
  const head = cols.map(([k, l, c]) => `<th class="${c || ''}" data-k="${k}">${l}${sort && sort[0] === k ? (sort[1] > 0 ? ' ▲' : ' ▼') : ''}</th>`).join('');
  return `<table><thead><tr>${head}</tr></thead><tbody>` + rows.map((r, i) => { const key = id + i + r.url;
    return `<tr class="r" data-key="${esc(key)}">` + cols.map(([k, , c]) => `<td class="${(c || '') + (k === 'title' ? ' t' : '')}">${cell(r, k)}</td>`).join('') + '</tr>' +
      (openRow === key ? `<tr class="det"><td colspan="${cols.length}">${details(r)}</td></tr>` : ''); }).join('') + '</tbody></table>';
}
function chips(list, cls) { return '<div class="kw">' + (list || []).map(x => `<span class="${cls || ''}">${esc(typeof x === 'string' ? x : x.label)}</span>`).join('') + '</div>'; }
function renderProfileInfo() {
  const r = P.raw, m = P.meta || {}, kw = r.keywords || {};
  let h = `<p class="note">Tak wyszukuje ten profil. Zmiany wprowadzisz w zakładce „Nowy / edytuj profil”.</p>`;
  for (const [lang, ws] of Object.entries(kw)) h += `<b>Słowa kluczowe (${esc(lang.toUpperCase())})</b>` + chips(ws);
  if ((r.negative || []).length) h += '<b>Odrzucane, gdy w tytule</b>' + chips(r.negative, 'neg');
  h += '<b>CPV (premia)</b>' + chips(Object.entries(r.cpv || {}).map(([k, v]) => `${k} (+${v})`));
  if ((r.cpv_negative || []).length) h += '<b>CPV wykluczone</b>' + chips(r.cpv_negative, 'neg');
  h += '<b>Typy</b>' + chips((r.kinds || []).map(k => k.name).concat(['inne']));
  h += `<b>Źródła</b>` + chips(r.sources || D.sourcesAll) + `<b>Kraje</b>` + chips((r.countries || []).length ? r.countries : ['wszystkie']);
  h += `<p class="muted">Próg score: ${esc(r.min_score ?? 3)} · ostatni skan: ${esc(fmt(m.run || '')) || 'jeszcze nie było'}</p>`;
  const st = Object.entries(m.stats || {});
  if (st.length) h += '<b>Status źródeł (ostatni skan)</b><ul>' + st.map(([k, v]) => `<li><b>${esc(k)}</b>: ${esc(v)}</li>`).join('') + '</ul>';
  return h;
}

/* ---------- editor ---------- */
const useCap = async name => { try { return window.claude && window.claude.use ? await window.claude.use(name) : null; } catch (e) { return null; } };
const LANGS = ['pl', 'en', 'de', 'fr'];
const lines = s => s.split(/[\n,;]+/).map(x => x.trim()).filter(Boolean);
const slugify = s => s.toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '').replace(/ł/g, 'l').replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 40);
function editorHtml() {
  const f = (id, label, ph, ta) => `<div class="field"><label for="${id}">${label}</label>${ta ? `<textarea id="${id}" placeholder="${esc(ph)}"></textarea>` : `<input id="${id}" placeholder="${esc(ph)}">`}</div>`;
  return `<p class="note">Opisz ofertę i kliknij „Zaproponuj parametry”: Claude zaproponuje słowa kluczowe, wykluczenia i kody CPV. Popraw je, zapisz, a potem napisz w czacie <b>„dodaj profil &lt;nazwa&gt;”</b>. Profil trafi do codziennego skanu, a pierwsze wyniki zobaczysz po najbliższym przebiegu.</p>
  <div class="grid2"><div>
   ${f('e_name', 'Nazwa profilu', 'np. Stalowe pojemniki transportowe')}
   ${f('e_desc', 'Opis oferty (produkty, usługi, klienci)', 'Co sprzedajesz, komu, czego NIE robisz…', true)}
   <div style="display:flex;gap:8px;flex-wrap:wrap"><button class="btn" id="e_ai">Zaproponuj parametry</button>
   <button class="btn sec" id="e_load">Wczytaj bieżący profil</button></div><div class="msg" id="e_aimsg"></div>
   ${f('e_kinds', 'Typy zamówień (jeden w linii: nazwa: słowo, słowo)', 'naprawa: naprawa, regeneracja, repair', true)}
   <div class="field"><label>Źródła</label><div class="chips" id="e_src">${D.sourcesAll.map(s => `<label><input type="checkbox" value="${s}" checked> ${s}</label>`).join('')}</div></div>
   ${f('e_countries', 'Kraje (kody ISO2, puste = wszystkie)', 'np. PL, DE, AT')}
   ${f('e_min', 'Próg score (0–10)', '3')}
  </div><div>
   ${LANGS.map(l => f('e_kw_' + l, `Słowa kluczowe ${l.toUpperCase()} (po przecinku lub w liniach)`, '', true)).join('')}
   ${f('e_neg', 'Odrzucaj, gdy w tytule', 'np. odpady, plastik, kontener morski', true)}
   ${f('e_cpv', 'Kody CPV (premia), np. 44619500', '', false)}
   ${f('e_cpvneg', 'Kody CPV wykluczone', '', false)}
  </div></div>
  <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px"><button class="btn" id="e_save">Zapisz profil</button><button class="btn sec" id="e_copy">Kopiuj JSON</button></div>
  <div class="msg" id="e_msg"></div>
  <h3>Zapisane szkice</h3><div id="e_list" class="muted">—</div>`;
}
function readForm() {
  const name = $('#e_name').value.trim();
  const kinds = lines($('#e_kinds').value.replace(/,/g, '\u0001')).map(l => { const [n, ...rest] = l.split(':');
    return { name: n.trim(), words: rest.join(':').split('\u0001').map(x => x.trim()).filter(Boolean) }; }).filter(k => k.name && k.words.length);
  const kw = {}; LANGS.forEach(l => { const v = lines($('#e_kw_' + l).value); if (v.length) kw[l] = v; });
  const cpv = {}; lines($('#e_cpv').value).forEach(c => { const m = c.match(/\d{8}/); if (m) cpv[m[0]] = 3; });
  return { slug: slugify(name), name, description: $('#e_desc').value.trim(), keywords: kw, negative: lines($('#e_neg').value),
    cpv, cpv_negative: lines($('#e_cpvneg').value).map(x => (x.match(/\d{4,8}/) || [''])[0]).filter(Boolean), kinds,
    sources: [...document.querySelectorAll('#e_src input:checked')].map(x => x.value),
    countries: lines($('#e_countries').value).map(x => x.toUpperCase().slice(0, 2)), min_score: +($('#e_min').value || 3) };
}
function fillForm(p) {
  $('#e_name').value = p.name || ''; $('#e_desc').value = p.description || '';
  LANGS.forEach(l => $('#e_kw_' + l).value = ((p.keywords || {})[l] || []).join(', '));
  $('#e_neg').value = (p.negative || []).map(x => typeof x === 'string' ? x : x.label).join(', ');
  $('#e_cpv').value = Object.keys(p.cpv || {}).join(', '); $('#e_cpvneg').value = (p.cpv_negative || []).join(', ');
  $('#e_kinds').value = (p.kinds || []).map(k => `${k.name}: ${(k.words || []).join(', ')}`).join('\n');
  $('#e_countries').value = (p.countries || []).join(', '); $('#e_min').value = p.min_score ?? 3;
  const src = p.sources && p.sources.length ? p.sources : D.sourcesAll;
  document.querySelectorAll('#e_src input').forEach(x => x.checked = src.includes(x.value));
}
async function suggest() {
  const msg = $('#e_aimsg'), desc = $('#e_desc').value.trim();
  if (!desc) { msg.textContent = 'Najpierw opisz ofertę.'; return; }
  const sample = await useCap('sample');
  if (!sample) { msg.textContent = 'Podpowiedzi Claude nie są dostępne w tym widoku.'; return; }
  $('#e_ai').disabled = true; msg.textContent = 'Claude układa parametry…';
  const prompt = `Jesteś ekspertem od zamówień publicznych w UE. Na podstawie opisu oferty firmy przygotuj parametry wyszukiwania przetargów.
Opis oferty:\n${desc}\n
Zwróć WYŁĄCZNIE JSON: {"name": krótka nazwa PL, "keywords": {"pl": [...], "en": [...], "de": [...], "fr": [...]}, "negative": [...], "cpv": ["8-cyfrowe kody CPV 2008 pasujące do oferty"], "cpv_negative": ["kody CPV podobne, ale niepasujące"], "kinds": [{"name": "...", "words": [...]}]}.
Zasady: frazy kluczowe 1–3 słowa, tak jak piszą zamawiający w tytułach ogłoszeń (8–20 na język, warianty liczby pojedynczej/mnogiej, nazwy branżowe i potoczne, np. Gitterbox); "negative" to słowa w tytule oznaczające rzeczy, których firma NIE oferuje (mylone z jej ofertą); "kinds" 2–4 typy zamówień (np. dostawa, naprawa, usługa) ze słowami-kluczami w PL/EN/DE/FR; podawaj tylko kody CPV, których jesteś pewien.`;
  try {
    const out = await sample.json(prompt, { modelTier: 'complex' });
    const cur = readForm();
    fillForm({ ...cur, name: cur.name || out.name, keywords: out.keywords || {}, negative: out.negative || [],
      cpv: Object.fromEntries((out.cpv || []).map(c => [String(c).slice(0, 8), 3])), cpv_negative: out.cpv_negative || [],
      kinds: out.kinds || [] });
    msg.textContent = 'Gotowe — sprawdź i popraw przed zapisem (kody CPV zweryfikuj).';
  } catch (e) { msg.textContent = e && e.code === 'not_granted' ? 'Brak zgody na zapytanie do Claude.' : 'Nie udało się: ' + (e && e.message || e); }
  $('#e_ai').disabled = false;
}
let dbRef = null;
async function save() {
  const p = readForm(), msg = $('#e_msg');
  if (!p.slug || !Object.keys(p.keywords).length) { msg.textContent = 'Podaj nazwę i choć jedno słowo kluczowe.'; return; }
  dbRef = dbRef || await useCap('db');
  if (!dbRef) { msg.textContent = 'Zapisywanie niedostępne — skopiuj JSON i wklej go w czacie.'; return; }
  try { await dbRef.doc('profiles/' + p.slug).set({ ...p, updated: new Date().toISOString() });
    msg.innerHTML = `Zapisano jako <b>${esc(p.slug)}</b>. Napisz w czacie: „dodaj profil ${esc(p.slug)}”.`; listDrafts(); }
  catch (e) { msg.textContent = 'Zapis nie powiódł się: ' + (e && e.message || e); }
}
async function listDrafts() {
  dbRef = dbRef || await useCap('db'); const el = $('#e_list'); if (!el) return;
  if (!dbRef) { el.textContent = 'Zapisane szkice są niedostępne w tym widoku.'; return; }
  try { const snap = await dbRef.collection('profiles').get();
    const docs = (snap.docs || snap || []).map(d => (typeof d.data === 'function' ? d.data() : d)).filter(Boolean);
    el.innerHTML = docs.length ? docs.map(d => `<div><b>${esc(d.slug)}</b> — ${esc(d.name)} <span class="muted">(${esc(fmt(d.updated || ''))})</span> <button class="btn sec" data-load="${esc(d.slug)}" style="padding:2px 8px">wczytaj</button></div>`).join('') : 'Brak.';
    el.querySelectorAll('[data-load]').forEach(b => b.onclick = () => fillForm(docs.find(d => d.slug === b.dataset.load)));
  } catch (e) { el.textContent = 'Nie udało się wczytać szkiców.'; }
}

/* ---------- main render ---------- */
function render() {
  $('#tabs').innerHTML = TABS.map(([id, label, key]) => `<button class="tab ${id === cur ? 'on' : ''}" data-id="${id}">${label}${key ? `<span class="n">${filtered(P.tabs[key]).length}</span>` : ''}</button>`).join('');
  $('#bar').style.display = ['otwarte', 'wyniki', 'pozostale'].includes(cur) ? '' : 'none';
  const key = (TABS.find(t => t[0] === cur) || [])[2];
  if (key) $('#view').innerHTML = table(cur, filtered(P.tabs[key]));
  else if (cur === 'jak-startowac') $('#view').innerHTML = P.guideHtml;
  else if (cur === 'profil') $('#view').innerHTML = renderProfileInfo();
  else if (cur === 'edytor' && !$('#e_name')) {
    $('#view').innerHTML = editorHtml();
    $('#e_ai').onclick = suggest; $('#e_save').onclick = save; $('#e_load').onclick = () => fillForm(P.raw);
    $('#e_copy').onclick = async () => { try { await navigator.clipboard.writeText(JSON.stringify(readForm(), null, 2)); $('#e_msg').textContent = 'Skopiowano JSON.'; } catch (e) { $('#e_msg').textContent = 'Kopiowanie zablokowane — zaznacz i skopiuj ręcznie.'; } };
    listDrafts();
  }
}
function kpis() {
  const t = P.tabs, op = t.open, nx = op[0];
  const items = [['otwarte', op.length, 'otwarte postępowania', nx ? `najbliższy termin: ${fmt(nx.deadline)}` : 'brak'],
    ['wyniki', t.results.length, 'rozstrzygnięte z wynikiem', 'kwoty, oferty, zwycięzcy'],
    ['pozostale', t.rest.length, 'pozostałe zamknięte', 'bez ogłoszonego wyniku'],
    ['profil', Object.values(P.raw.keywords || {}).flat().length, 'słów kluczowych', `ostatni skan: ${fmt((P.meta || {}).run || '') || '—'}`]];
  $('#kpis').innerHTML = items.map(([id, n, l, s]) => `<div class="kpi" data-id="${id}"><b>${n}</b><span>${l}</span><div class="sub">${esc(s)}</div></div>`).join('');
}
function selectProfile(slug) {
  P = D.profiles.find(p => p.slug === slug) || D.profiles[0]; store.set('prof', P.slug);
  $('#pdesc').textContent = P.description;
  const all = [...P.tabs.open, ...P.tabs.results, ...P.tabs.rest];
  $('#country').innerHTML = '<option value="">Wszystkie kraje</option>' + [...new Set(all.map(r => r.country))].sort().map(c => `<option>${esc(c)}</option>`).join('');
  $('#kind').innerHTML = '<option value="">Każdy typ</option>' + P.kinds.map(k => `<option>${esc(k)}</option>`).join('');
  sort = null; openRow = null; kpis();
  if (cur === 'edytor') $('#view').innerHTML = '';
  render();
}
function init() {
  if (!D.profiles.length) { $('#view').innerHTML = '<div class="empty">Brak profili.</div>'; return; }
  $('#prof').innerHTML = D.profiles.map(p => `<option value="${esc(p.slug)}">${esc(p.name)}</option>`).join('');
  $('#prof').value = store.get('prof') || D.profiles[0].slug;
  $('#prof').onchange = e => selectProfile(e.target.value);
  ['q', 'country', 'kind', 'minscore', 'onlynew'].forEach(id => $('#' + id).addEventListener('input', () => { openRow = null; render(); }));
  document.addEventListener('click', e => {
    const tab = e.target.closest('.tab, .kpi'); if (tab) { location.hash = tab.dataset.id; return; }
    const th = e.target.closest('th[data-k]'); if (th) { const k = th.dataset.k; sort = sort && sort[0] === k ? (sort[1] > 0 ? [k, -1] : null) : [k, 1]; render(); return; }
    if (e.target.closest('a, button, input, textarea, select')) return;
    const tr = e.target.closest('tr.r'); if (tr) { openRow = openRow === tr.dataset.key ? null : tr.dataset.key; render(); }
  });
  const route = () => { const h = location.hash.slice(1); cur = TABS.some(t => t[0] === h) ? h : 'otwarte'; sort = null; openRow = null; render(); };
  window.addEventListener('hashchange', route);
  selectProfile($('#prof').value); route();
}
init();
</script>
</body>
</html>
"""
