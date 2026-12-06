"""Shared look for every control-tower page: one layout, one stylesheet, small helpers.
No external CSS or fonts, so the demo works offline."""
from html import escape

from act import db

CSS = """
:root { --bg:#f6f7f9; --card:#fff; --ink:#1d2330; --muted:#6b7280; --line:#e5e7eb;
        --blue:#2563eb; --green:#15803d; --red:#b91c1c; --amber:#b45309; --violet:#6d28d9; }
* { box-sizing: border-box; }
body { margin:0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background:var(--bg); color:var(--ink); }
header { background:#111827; color:#fff; padding:0 28px; display:flex; align-items:center; gap:28px; height:56px; }
header .brand { font-weight:700; letter-spacing:.2px; }
header nav a { color:#cbd5e1; text-decoration:none; margin-right:18px; font-size:14px; }
header nav a.on, header nav a:hover { color:#fff; }
.badge { background:#f59e0b; color:#111; border-radius:10px; padding:1px 7px; font-size:12px; font-weight:700; margin-left:4px; }
main { padding:24px 28px 60px; max-width:1240px; }
h1 { font-size:22px; margin:4px 0 18px; } h2 { font-size:16px; margin:28px 0 10px; }
.sub { color:var(--muted); font-size:13px; margin:-10px 0 16px; }
.cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:14px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:14px 16px; }
.card .k { color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.5px; }
.card .v { font-size:26px; font-weight:700; margin-top:4px; } .card .n { color:var(--muted); font-size:12px; }
table { border-collapse:collapse; width:100%; background:var(--card); border:1px solid var(--line); border-radius:10px; overflow:hidden; font-size:14px; }
th { text-align:left; background:#f9fafb; color:var(--muted); font-weight:600; font-size:12px; text-transform:uppercase; letter-spacing:.4px; }
td, th { padding:9px 12px; border-bottom:1px solid var(--line); vertical-align:middle; }
tr:last-child td { border-bottom:none; }
code { background:#f3f4f6; padding:1px 5px; border-radius:4px; font-size:12px; }
.pill { display:inline-block; padding:2px 9px; border-radius:999px; font-size:12px; font-weight:600; background:#e5e7eb; color:#374151; }
.p-green { background:#dcfce7; color:var(--green); } .p-red { background:#fee2e2; color:var(--red); }
.p-amber { background:#fef3c7; color:var(--amber); } .p-blue { background:#dbeafe; color:var(--blue); }
.p-violet { background:#ede9fe; color:var(--violet); }
button, .btn { font:inherit; font-size:13px; padding:6px 12px; border-radius:7px; border:1px solid #d1d5db; background:#fff; cursor:pointer; color:var(--ink); text-decoration:none; display:inline-block; }
button.primary, .btn.primary { background:var(--blue); border-color:var(--blue); color:#fff; }
button.danger { background:#fff; border-color:#fca5a5; color:var(--red); }
form.inline { display:inline-flex; gap:6px; align-items:center; margin:0 6px 0 0; }
input[type=text], select { font:inherit; font-size:13px; padding:6px 8px; border:1px solid #d1d5db; border-radius:7px; }
.flash { background:#eff6ff; border:1px solid #bfdbfe; color:#1e3a8a; padding:10px 14px; border-radius:8px; margin-bottom:16px; }
.muted { color:var(--muted); } .row { display:flex; gap:14px; flex-wrap:wrap; align-items:center; }
.shot { max-width:320px; border:1px solid var(--line); border-radius:6px; }
"""

NAV = [("/", "Dashboard"), ("/members", "Members & jobs"), ("/handoffs", "Hand-offs"), ("/codes", "Code inbox")]

PILL = {  # status -> colour
    "succeeded": "p-green", "active": "p-green", "ok": "p-green", "resolved": "p-green",
    "failed": "p-red", "error": "p-red", "expired": "p-red",
    "waiting_human": "p-amber", "open": "p-amber", "retry_wait": "p-amber",
    "running": "p-blue", "queued": "", "cancelled": "", "none": "",
    "new": "p-amber", "reused": "p-green", "api": "p-violet",
}


def pill(status: str | None) -> str:
    s = status or "-"
    return f'<span class="pill {PILL.get(s, "")}">{escape(s)}</span>'


def table(headers: list[str], rows: list[list[str]], empty: str = "nothing yet") -> str:
    head = "".join(f"<th>{h}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    if not rows:
        body = f'<tr><td colspan="{len(headers)}" class="muted">{empty}</td></tr>'
    return f"<table><tr>{head}</tr>{body}</table>"


def card(label: str, value: str, note: str = "") -> str:
    return f'<div class="card"><div class="k">{label}</div><div class="v">{value}</div><div class="n">{note}</div></div>'


def pct(part: int | None, whole: int | None) -> str:
    return f"{100 * (part or 0) / whole:.0f}%" if whole else "-"


def open_handoffs() -> int:
    with db.open_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM handoffs WHERE status = 'open'").fetchone()[0]


def layout(title: str, body: str, active: str = "/", refresh: int | None = None, msg: str | None = None) -> str:
    n = open_handoffs()
    links = "".join(
        f'<a href="{href}" class="{"on" if href == active else ""}">{label}'
        f'{f"<span class=badge>{n}</span>" if href == "/handoffs" and n else ""}</a>'
        for href, label in NAV)
    meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    flash = f'<div class="flash">{escape(msg)}</div>' if msg else ""
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>{escape(title)} - Activation Control Tower</title>
{meta}<style>{CSS}</style></head><body>
<header><div class="brand">Activation Control Tower</div><nav>{links}</nav></header>
<main>{flash}{body}</main></body></html>"""
