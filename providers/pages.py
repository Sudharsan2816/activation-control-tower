"""Tiny HTML helpers. Every input has a <label for=...> so Playwright can find it
with get_by_label("Email"), the way a person reads the page."""
from html import escape

from providers.config import ProviderConfig


def layout(cfg: ProviderConfig, title: str, body: str) -> str:
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>{escape(title)} - {escape(cfg.display_name)}</title>
<style>
 * {{ box-sizing: border-box; }}
 body {{ font-family: system-ui, sans-serif; margin: 0; background: #f3f3f5; color: #1b1b1f; line-height: 1.5; }}
 header {{ background: {cfg.color}; color: #fff; font-weight: 800; font-size: 24px; letter-spacing: -.5px; padding: 16px 32px; }}
 main {{ background: #fff; max-width: 520px; margin: 36px auto; padding: 28px 36px 36px; border-radius: 10px; border: 1px solid #dedee4; }}
 h1 {{ font-size: 26px; margin: 0 0 14px; }}
 label {{ display: block; margin-top: 14px; font-weight: 600; font-size: 14px; }}
 input:not([type=radio]):not([type=checkbox]) {{ display: block; width: 100%; font-size: 16px; padding: 10px 12px; margin-top: 5px; border: 1px solid #b9b9c4; border-radius: 6px; }}
 input[type=radio] {{ margin-right: 8px; }}
 button, .button {{ display: inline-block; font: inherit; font-weight: 700; padding: 10px 18px; margin: 18px 8px 0 0; border-radius: 6px; border: 1px solid {cfg.color}; background: {cfg.color}; color: #fff; text-decoration: none; }}
 form[action="/logout"] button, form[action="/cancel"] button {{ background: #fff; color: {cfg.color}; }}
 .error {{ color: #a80020; font-weight: 600; }}
 dl {{ display: grid; grid-template-columns: 90px 1fr; gap: 10px; margin: 0; }} dt {{ color: #62626e; }} dd {{ margin: 0; font-weight: 600; overflow-wrap: anywhere; }}
 table {{ border-collapse: collapse; font-size: 13px; }} td, th {{ border: 1px solid #ccc; padding: 3px 6px; }}
</style></head>
<body><header>{escape(cfg.display_name)}</header><main><h1>{escape(title)}</h1>{body}</main></body></html>"""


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
