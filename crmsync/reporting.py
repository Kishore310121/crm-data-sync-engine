"""Run reports: a CSV of every row and a self-contained HTML summary."""
from __future__ import annotations

from html import escape
from pathlib import Path

import pandas as pd

ACTION_ORDER = ["CREATE", "UPDATE", "NO_CHANGE", "INVALID", "DUPLICATE_IN_SHEET", "AMBIGUOUS_MATCH",
                "MISSING_IN_CRM"]
STATUS_ORDER = ["VERIFIED", "APPLIED", "PENDING", "SKIPPED", "CONFLICT", "MISMATCH", "FAILED"]
STATUS_TONE = {"VERIFIED": "good", "APPLIED": "good", "PENDING": "neutral", "SKIPPED": "neutral",
               "CONFLICT": "warn", "MISMATCH": "bad", "FAILED": "bad"}
ACTION_TONE = {"CREATE": "info", "UPDATE": "info", "NO_CHANGE": "neutral", "INVALID": "bad",
               "DUPLICATE_IN_SHEET": "warn", "AMBIGUOUS_MATCH": "warn", "MISSING_IN_CRM": "warn"}

CSS = """
:root{--bg:#f6f7f9;--surface:#fff;--ink:#1a1d21;--ink2:#5c6470;--line:#e3e6ea;
--good:#0b7a23;--good-bg:#e5f5e8;--bad:#b42318;--bad-bg:#fdecea;--warn:#8a5a00;--warn-bg:#fff4d6;
--info:#1d5fbf;--info-bg:#e6effc;--neutral:#4a5260;--neutral-bg:#eef0f3}
@media (prefers-color-scheme:dark){:root{--bg:#111316;--surface:#1a1d21;--ink:#eceef1;--ink2:#9aa3ae;--line:#2c3138;
--good:#5fd07a;--good-bg:#173321;--bad:#ff8a80;--bad-bg:#3a1d1b;--warn:#f5c451;--warn-bg:#3a2f12;
--info:#79a8ff;--info-bg:#18294a;--neutral:#b6bdc7;--neutral-bg:#262a31}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:1180px;margin:0 auto;padding:28px 16px 48px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 10px}
.sub{color:var(--ink2);margin:0 0 20px}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}
.tile{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.tile .n{font-size:24px;font-weight:600}.tile .l{color:var(--ink2);font-size:12px;letter-spacing:.02em}
.card{background:var(--surface);border:1px solid var(--line);border-radius:10px;overflow:auto}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--ink2);font-weight:600;position:sticky;top:0;background:var(--surface)}
td.num{font-variant-numeric:tabular-nums;color:var(--ink2)}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap}
.good{color:var(--good);background:var(--good-bg)}.bad{color:var(--bad);background:var(--bad-bg)}
.warn{color:var(--warn);background:var(--warn-bg)}.info{color:var(--info);background:var(--info-bg)}
.neutral{color:var(--neutral);background:var(--neutral-bg)}
.filters{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 10px}
.filters button{font:inherit;font-size:12px;border:1px solid var(--line);background:var(--surface);color:var(--ink);
border-radius:999px;padding:3px 10px;cursor:pointer}.filters button[aria-pressed=true]{border-color:var(--info);color:var(--info)}
code{font-size:12px;white-space:nowrap}.muted{color:var(--ink2)}
"""

JS = """
document.querySelectorAll('.filters button').forEach(b=>b.addEventListener('click',()=>{
 document.querySelectorAll('.filters button').forEach(x=>x.setAttribute('aria-pressed','false'));
 b.setAttribute('aria-pressed','true');const f=b.dataset.f;
 document.querySelectorAll('#items tbody tr').forEach(r=>{r.hidden=!(f==='ALL'||r.dataset.a===f||r.dataset.s===f)});}));
"""


def _tiles(counts: dict, order: list[str], tones: dict) -> str:
    cells = []
    for name in order:
        n = counts.get(name, 0)
        if n or name in ("CREATE", "UPDATE", "VERIFIED"):
            cells.append(f'<div class="tile"><div class="n">{n:,}</div>'
                         f'<div class="l"><span class="pill {tones.get(name, "neutral")}">{escape(name)}</span></div></div>')
    return '<div class="tiles">' + "".join(cells) + "</div>"


def write_csv(results: pd.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    results.to_csv(path, index=False)
    return path


def render_html(run: dict, results: pd.DataFrame, events: list[dict]) -> str:
    plan_counts = run["plan_counts"]
    result_counts = run.get("result_counts") or {}
    rows_html = []
    for r in results.itertuples(index=False):
        rows_html.append(
            f'<tr data-a="{r.sync_action}" data-s="{r.sync_status}"><td class="num">{r.row_number}</td>'
            f"<td><code>{escape(str(r.record_key or ''))}</code></td>"
            f'<td><span class="pill {ACTION_TONE.get(r.sync_action, "neutral")}">{r.sync_action}</span></td>'
            f'<td><span class="pill {STATUS_TONE.get(r.sync_status, "neutral")}">{r.sync_status}</span></td>'
            f"<td><code>{escape(str(r.crm_id or ''))}</code></td><td>{escape(str(r.sync_message or ''))}</td>"
            f'<td class="muted">{escape(str(r.changes or ""))}</td></tr>')
    present = [a for a in ACTION_ORDER if plan_counts.get(a)] + [s for s in STATUS_ORDER if result_counts.get(s)]
    buttons = '<button data-f="ALL" aria-pressed="true">All</button>' + "".join(
        f'<button data-f="{p}" aria-pressed="false">{p}</button>' for p in present)
    events_html = "".join(f'<tr><td class="num">{escape(e["ts"])}</td><td>{escape(e["level"])}</td>'
                          f'<td>{escape(e["message"])}</td></tr>' for e in events)
    missing = run.get("missing_in_sheet", [])
    results_block = (f"<h2>Apply results</h2>{_tiles(result_counts, STATUS_ORDER, STATUS_TONE)}"
                     if result_counts else '<p class="muted">Dry run: nothing has been written to the CRM yet.</p>')
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Sync run {escape(run['run_id'])}</title>
<style>{CSS}</style></head><body><main>
<h1>Sync run <code>{escape(run['run_id'])}</code></h1>
<p class="sub">Source <b>{escape(run['source'])}</b> · status <b>{escape(run['status'])}</b> ·
planned {escape(run['created_at'])}{(' · finished ' + escape(run['finished_at'])) if run.get('finished_at') else ''}
· creates {'on' if run['allow_create'] else 'off'}</p>
<h2>Plan</h2>{_tiles(plan_counts, ACTION_ORDER, ACTION_TONE)}
<p class="muted">{len(missing):,} CRM record(s) are not in this sheet. They are reported only and never deleted.</p>
{results_block}
<h2>Rows</h2><div class="filters">{buttons}</div>
<div class="card"><table id="items"><thead><tr><th>Row</th><th>Key</th><th>Action</th><th>Status</th><th>CRM id</th>
<th>Message</th><th>Changes</th></tr></thead><tbody>{''.join(rows_html)}</tbody></table></div>
<h2>Execution log</h2><div class="card"><table><thead><tr><th>Time (UTC)</th><th>Level</th><th>Message</th></tr></thead>
<tbody>{events_html}</tbody></table></div>
</main><script>{JS}</script></body></html>"""


def write_html(run: dict, results: pd.DataFrame, events: list[dict], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_html(run, results, events), encoding="utf-8")
    return path
