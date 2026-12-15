"""Shared look for every page: one stylesheet, three shells (member, operations, sandbox), small helpers.
No external CSS, fonts or scripts, so the product works offline."""
from html import escape

from act import db
from act.config import PROVIDERS

CSS = """
:root { --bg:#f3f6f4; --card:#fff; --ink:#12211c; --muted:#5a6b64; --line:#d9e1dd; --brand:#0b6b4f; --brand-ink:#084f3b;
        --soft:#e3f1ec; --red:#a8201a; --red-bg:#fbe9e7; --amber:#8a4b00; --amber-bg:#fdf0d5; --blue:#1d4f91; --blue-bg:#e4edf9; }
* { box-sizing:border-box; }
body { margin:0; font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--ink); }
a { color:var(--brand); } h1,h2,h3 { line-height:1.2; text-wrap:balance; letter-spacing:-.01em; }
h1 { font-size:28px; margin:0 0 6px; } h2 { font-size:18px; margin:32px 0 12px; } h3 { font-size:17px; margin:0; }
p { margin:0 0 12px; max-width:70ch; } .muted { color:var(--muted); } .sub { color:var(--muted); margin-bottom:20px; }
.small { font-size:13px; } .num { font-variant-numeric:tabular-nums; }
header.top { background:var(--card); border-bottom:1px solid var(--line); }
header.top > div { max-width:1240px; margin:auto; padding:0 24px; min-height:60px; display:flex; align-items:center; gap:6px 26px; flex-wrap:wrap; }
.brand { font-weight:800; font-size:20px; color:var(--ink); text-decoration:none; letter-spacing:-.03em; }
.brand span { color:var(--brand); }
nav { display:flex; flex-wrap:wrap; gap:4px; } nav a { color:var(--muted); text-decoration:none; padding:6px 10px; border-radius:6px; white-space:nowrap; }
nav a:hover { background:var(--bg); } nav a.on { color:var(--brand-ink); background:var(--soft); font-weight:600; }
.right { margin-left:auto; } .badge { background:var(--amber); color:#fff; border-radius:9px; padding:1px 7px; font-size:12px; font-weight:700; margin-left:5px; }
main { max-width:1240px; margin:auto; padding:30px 24px 70px; } main.narrow { max-width:860px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:20px; margin-bottom:14px; }
.stats { display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); background:var(--card); border:1px solid var(--line); border-radius:10px; overflow:hidden; gap:1px; }
.stats > div { padding:16px 20px; box-shadow:0 0 0 1px var(--line); } .stats b { display:block; font-size:28px; line-height:1.25; font-variant-numeric:tabular-nums; }
.scroll { overflow-x:auto; border:1px solid var(--line); border-radius:10px; background:var(--card); }
table { border-collapse:collapse; width:100%; font-size:14px; } th { text-align:left; color:var(--muted); font-weight:600; font-size:13px; white-space:nowrap; }
td,th { padding:10px 14px; border-bottom:1px solid var(--line); } tr:last-child td { border-bottom:0; }
.pill { display:inline-block; padding:2px 9px; border-radius:6px; font-size:13px; font-weight:600; background:#e8edea; color:#3c4b45; white-space:nowrap; }
.green { background:var(--soft); color:var(--brand-ink); } .red { background:var(--red-bg); color:var(--red); }
.amber { background:var(--amber-bg); color:var(--amber); } .blue { background:var(--blue-bg); color:var(--blue); }
button,.btn { font:inherit; font-size:14px; font-weight:600; padding:8px 14px; border-radius:7px; border:1px solid #b5c3bd; background:#fff; color:var(--ink); cursor:pointer; text-decoration:none; display:inline-block; }
button:hover,.btn:hover { border-color:var(--brand); } button.primary,.btn.primary { background:var(--brand); border-color:var(--brand); color:#fff; }
button.primary:hover,.btn.primary:hover { background:var(--brand-ink); } button.danger { color:var(--red); border-color:#dda7a4; } button:disabled { opacity:.45; cursor:not-allowed; }
:focus-visible { outline:3px solid #58b79a; outline-offset:2px; }
input[type=text],textarea,select { font:inherit; padding:9px 11px; border:1px solid #9fb0a9; border-radius:7px; background:#fff; color:var(--ink); max-width:100%; }
textarea { width:100%; min-height:76px; } form { margin:0; } label { font-weight:600; }
.row { display:flex; gap:10px; flex-wrap:wrap; align-items:center; } .flash { background:var(--blue-bg); color:var(--blue); padding:11px 15px; border-radius:8px; margin-bottom:18px; }
.icon { flex:none; width:42px; height:42px; border-radius:9px; color:#fff; font-weight:800; font-size:19px; display:grid; place-items:center; }
.icon.s { width:24px; height:24px; border-radius:6px; font-size:12px; display:inline-grid; margin-right:8px; vertical-align:middle; }
.svc { display:flex; gap:14px; align-items:flex-start; } .svc > .body { flex:1; min-width:0; } .svc .head { display:flex; gap:8px 12px; flex-wrap:wrap; align-items:center; }
.svc .head .pill { margin-left:auto; } .svc p { margin:8px 0 0; }
.pick { display:grid; grid-template-columns:repeat(auto-fit,minmax(300px,1fr)); gap:12px; border:0; padding:0; margin:0 0 20px; }
.pick label { display:flex; gap:12px; align-items:center; background:var(--card); border:2px solid var(--line); border-radius:10px; padding:16px; cursor:pointer; font-weight:400; }
.pick label:has(:checked) { border-color:var(--brand); background:var(--soft); } .pick input { width:18px; height:18px; accent-color:var(--brand); margin-left:auto; }
.pick b { display:block; font-size:17px; }
.stages { list-style:none; margin:12px 0 0; padding:0; display:grid; gap:7px; } .stages li { display:flex; gap:10px; color:var(--muted); }
.stages li::before { content:""; flex:none; width:12px; height:12px; margin-top:6px; border-radius:50%; border:2px solid #a9b8b2; }
.stages .done { color:var(--ink); } .stages .done::before { background:var(--brand); border-color:var(--brand); }
.stages .now { color:var(--ink); font-weight:600; } .stages .now::before { border-color:var(--brand); animation:pulse 1s infinite alternate; }
@keyframes pulse { to { background:var(--brand); } } @media (prefers-reduced-motion:reduce) { .stages .now::before { animation:none; } }
.log { list-style:none; margin:12px 0 0; padding:0; } .log li { display:grid; grid-template-columns:76px 1fr; gap:12px; padding:8px 0; border-top:1px solid var(--line); }
.log time { color:var(--muted); font-variant-numeric:tabular-nums; } .log li div { overflow-wrap:anywhere; } .card > .log { margin:0; } .card > .log li:first-child { border-top:0; }
#pstate { margin-bottom:14px; } #pstate p { margin-top:10px; }
.acts { display:flex; flex-wrap:wrap; gap:8px; margin-top:14px; } .acts details[open] { flex-basis:100%; border:1px solid var(--line); border-radius:8px; padding:14px; }
.acts summary { list-style:none; cursor:pointer; font-size:14px; font-weight:600; padding:8px 14px; border:1px solid #b5c3bd; border-radius:7px; width:max-content; }
.acts summary::-webkit-details-marker { display:none; } .acts details[open] summary { border:0; padding:0 0 10px; }
.acts label.opt { display:block; font-weight:400; margin:0 0 8px; }
.run { display:grid; grid-template-columns:minmax(270px,360px) 1fr; gap:20px; align-items:start; } .run > * { min-width:0; } @media (max-width:820px) { .run { grid-template-columns:1fr; } }
.steps { list-style:none; margin:0; padding:6px; } .steps button { width:100%; text-align:left; border:0; background:none; font-weight:400; display:flex; gap:10px; align-items:center; padding:9px 10px; }
.steps button.on { background:var(--soft); } .steps .pill { margin-left:auto; } .steps .detail { font-size:13px; color:var(--muted); padding:0 10px 8px; overflow-wrap:anywhere; }
.viewer { padding:0; overflow:hidden; } .viewer .bar { padding:10px 16px; border-bottom:1px solid var(--line); } .viewer img { display:block; width:100%; }
.bars { display:grid; grid-template-columns:max-content 1fr max-content; gap:12px 14px; align-items:center; } .bars i { display:block; height:14px; background:var(--brand); border-radius:3px; min-width:3px; }
.swap { display:grid; grid-template-columns:max-content 1fr; gap:10px 20px; margin:0; } .swap dt { color:var(--muted); } .swap dd { margin:0; } .swap .name { font-weight:700; font-size:18px; }
code { background:#e8edea; padding:1px 6px; border-radius:4px; font-size:13px; overflow-wrap:anywhere; }
"""

# Every block marked data-live is refreshed in place when the server's version differs.
# A block is left alone while the person is using it (an open panel, or focus inside).
JS = """
function local(root) { root.querySelectorAll("time[datetime]").forEach(t => {
  t.textContent = new Date(t.getAttribute("datetime")).toLocaleTimeString([], {hour:"2-digit", minute:"2-digit", second:"2-digit", hour12:false}); }); }
local(document);
if (document.querySelector("[data-live]")) setInterval(async () => {
  try {
    const doc = new DOMParser().parseFromString(await (await fetch(location.pathname + location.search)).text(), "text/html");
    local(doc);
    document.querySelectorAll("[data-live]").forEach(now => {
      const next = doc.getElementById(now.id);
      if (!next || now.innerHTML === next.innerHTML || now.contains(document.activeElement) || now.querySelector("details[open]")) return;
      now.innerHTML = next.innerHTML;
      now.dispatchEvent(new CustomEvent("fresh", {bubbles:true}));
    });
  } catch (e) {}  // server restarting: try again next second
}, 1000);
"""

NAV = [("/ops", "Overview"), ("/ops/runs", "Runs"), ("/ops/problems", "Problems"), ("/handoffs", "Hand-offs"),
       ("/ops/members", "Members"), ("/codes", "Code inbox")]

STATUS = {  # status in the database -> (words on the page, colour)
    "succeeded": ("Done", "green"), "active": ("Active", "green"), "ok": ("OK", "green"), "resolved": ("Resolved", "green"),
    "verified": ("Verified fixed", "green"), "failed": ("Failed", "red"), "error": ("Error", "red"),
    "expired": ("Expired", "red"), "rejected": ("Rejected", "red"), "payment_failed": ("Payment failed", "red"),
    "waiting_human": ("Waiting for a person", "amber"), "needs_person": ("Needs a person", "amber"), "open": ("Open", "amber"),
    "pending_approval": ("Waiting for approval", "amber"), "cancel_soon": ("Cancelling soon", "amber"),
    "cancelling": ("Cancelling", "blue"), "auto_notified": ("Notice sent", "amber"), "auto_kept": ("Kept by the member", "green"),
    "auto_cancelling": ("Cancelling", "blue"), "auto_verifying": ("Confirming", "blue"), "auto_cancelled": ("Cancelled, confirmed", "green"),
    "auto_failed": ("Did not finish", "red"), "auto_skipped": ("Not needed", ""),
    "retry_wait": ("Retrying soon", "amber"), "running": ("Running", "blue"), "checking": ("Checking", "blue"),
    "fixing": ("Fixing", "blue"), "verifying": ("Verifying", "blue"), "queued": ("Queued", ""), "closed": ("Closed by a person", ""),
    "cancelled": ("Cancelled", ""), "none": ("Not set up", ""), "unclaimed": ("Not used", ""),
    "new": ("New browser", ""), "reused": ("Saved login", "green"), "api": ("Partner API", "blue"),
}
VERB = {"activate": "Set up", "cancel": "Cancel", "check": "Check", "fix_payment": "Repair payment for"}


def pill(status: str | None) -> str:
    words, colour = STATUS.get(status or "", ((status or "-").replace("_", " "), ""))
    return f'<span class="pill {colour}">{escape(words)}</span>'


def icon(provider: str, small: bool = False) -> str:
    p = PROVIDERS[provider]
    return f'<span class="icon{" s" if small else ""}" style="background:{p["color"]}" aria-hidden="true">{p["name"][0]}</span>'


def service(provider: str) -> str:
    return f'<span style="white-space:nowrap">{icon(provider, True)}{PROVIDERS[provider]["name"]}</span>'


def clock(utc: str | None) -> str:
    """The database keeps UTC; the browser shows local time."""
    return f'<time datetime="{utc.replace(" ", "T")}Z">{utc[11:]} UTC</time>' if utc else "-"


def seconds(s: float | None) -> str:
    if s is None:
        return "-"
    return f"{s:.0f} s" if s < 90 else f"{s / 60:.0f} min"


def median(values: list[float]) -> float | None:
    values = sorted(values)
    n = len(values)
    return None if not n else values[n // 2] if n % 2 else (values[n // 2 - 1] + values[n // 2]) / 2


def pct(part: int | None, whole: int | None) -> str:
    return f"{100 * (part or 0) / whole:.0f}%" if whole else "-"


def table(headers: list[str], rows: list[list[str]], empty: str = "Nothing yet.") -> str:
    head = "".join(f"<th>{h}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    if not rows:
        body = f'<tr><td colspan="{len(headers)}" class="muted">{empty}</td></tr>'
    return f'<div class="scroll"><table><tr>{head}</tr>{body}</table></div>'


def stats(items: list[tuple[str, str, str]]) -> str:
    return '<div class="stats">' + "".join(
        f'<div>{label}<b>{value}</b><span class="muted small">{under}</span></div>' for label, value, under in items) + "</div>"


def live(id_: str, html: str, tag: str = "div", cls: str = "") -> str:
    return f'<{tag} id="{id_}" class="{cls}" data-live>{html}</{tag}>'


def page(title: str, head: str, body: str, msg: str | None = None, narrow: bool = False) -> str:
    flash = f'<div class="flash" role="status">{escape(msg)}</div>' if msg else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{escape(title)} - Tower</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><link rel="icon" href="data:,"><style>{CSS}</style></head><body>
<header class="top"><div>{head}</div></header><main class="{'narrow' if narrow else ''}">{flash}{body}</main><script>{JS}</script></body></html>"""


def member_page(title: str, body: str, who: str = "", msg: str | None = None) -> str:
    return page(title, f'<a class="brand" href="/">Tower<span>.</span></a><span class="right muted">{escape(who)}</span>', body, msg, True)


def layout(title: str, body: str, active: str = "/ops", msg: str | None = None) -> str:
    with db.open_db() as conn:
        waiting = {"/handoffs": conn.execute("SELECT COUNT(*) FROM handoffs WHERE status = 'open'").fetchone()[0],
                   "/ops/problems": conn.execute("SELECT COUNT(*) FROM incidents WHERE status = 'needs_person'").fetchone()[0]}
    links = "".join(f'<a href="{href}" class="{"on" if href == active else ""}">{label}'
                    f'{f"<span class=badge>{waiting[href]}</span>" if waiting.get(href) else ""}</a>' for href, label in NAV)
    head = (f'<a class="brand" href="/ops">Tower<span> operations</span></a>{live("nav", links, "nav")}'
            f'<nav class="right"><a href="/">Member site</a><a href="/sandbox" class="{"on" if active == "/sandbox" else ""}">Sandbox</a>'
            f'<a href="/admin" class="{"on" if active == "/admin" else ""}">Admin</a></nav>')
    return page(title, head, body, msg)
