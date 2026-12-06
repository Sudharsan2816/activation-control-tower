"""Tiny HTML helpers. Every input has a <label for=...> so Playwright can find it
with get_by_label("Email"), the way a person reads the page."""
from html import escape

from providers.config import ProviderConfig


def layout(cfg: ProviderConfig, title: str, body: str) -> str:
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>{escape(title)} - {escape(cfg.display_name)}</title>
<style>
 body {{ font-family: system-ui, sans-serif; max-width: 460px; margin: 40px auto; padding: 0 16px; }}
 header {{ color: {cfg.color}; font-weight: 700; font-size: 22px; }}
 label {{ display: block; margin-top: 12px; }}
 input, button {{ font-size: 16px; padding: 6px; margin-top: 4px; }}
 button {{ margin-top: 14px; margin-right: 8px; }}
 .error {{ color: #b00020; }}
 table {{ border-collapse: collapse; font-size: 13px; }} td, th {{ border: 1px solid #ccc; padding: 3px 6px; }}
</style></head>
<body><header>{escape(cfg.display_name)}</header><h1>{escape(title)}</h1>{body}</body></html>"""


def form(action: str, fields: list[tuple[str, str, str]], button: str,
         hidden: dict[str, str] | None = None) -> str:
    """fields = [(name, label, input type)]"""
    rows = "".join(
        f'<label for="{name}">{escape(label)}</label>'
        f'<input id="{name}" name="{name}" type="{kind}" required>'
        for name, label, kind in fields
    )
    hid = "".join(
        f'<input type="hidden" name="{escape(k)}" value="{escape(v)}">'
        for k, v in (hidden or {}).items()
    )
    return f'<form method="post" action="{action}">{rows}{hid}<button type="submit">{escape(button)}</button></form>'


def error(message: str) -> str:
    return f'<p class="error" id="error">{escape(message)}</p>'


def captcha_wall(captcha_id: str, next_path: str, message: str | None = None) -> str:
    # id="captcha-wall" is a stable marker; stage 3 also detects the wall by its heading.
    return (
        '<div id="captcha-wall">'
        "<p>Please confirm you're a person to continue.</p>"
        + (error(message) if message else "")
        + f'<img src="/captcha/{captcha_id}.png" alt="security challenge" width="230" height="80">'
        + form("/captcha", [("answer", "Type the characters you see", "text")], "Verify",
               hidden={"captcha_id": captcha_id, "next": next_path})
        + "</div>"
    )
