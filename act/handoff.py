"""CAPTCHA hand-off: the robot stops, a PERSON solves the wall, the robot continues.

While a hand-off is open, the runner keeps the SAME browser open and loops:
  1. apply the person's clicks/typing (from the live-view page, via the DB)
  2. save a fresh screenshot of the page (the "live view" frame), secrets masked
  3. check: is the wall gone? -> resolved, the flow continues in this same browser
Nobody solves it within the time limit -> expired.

The robot never reads the challenge. It only notices that the wall is there, then gone.
"""
import os
import time
from pathlib import Path

from playwright.sync_api import Page

from act import db, flows

FRAME_DIR = Path(os.environ.get("ACT_DATA_DIR", "data")) / "handoffs"
TIMEOUT_S = int(os.environ.get("ACT_HANDOFF_TIMEOUT_S", "600"))  # 10 minutes
ALLOWED_KEYS = {"Enter", "Tab", "Backspace"}


def frame_path(handoff_id: int) -> Path:
    return FRAME_DIR / f"{handoff_id}.png"


def open_handoff(job_id: str, where: str) -> int:
    with db.open_db() as conn:
        return conn.execute("INSERT INTO handoffs (job_id, step) VALUES (?, ?)", (job_id, where)).lastrowid


def save_frame(page: Page, handoff_id: int) -> None:
    FRAME_DIR.mkdir(parents=True, exist_ok=True)
    tmp = frame_path(handoff_id).with_suffix(".tmp.png")
    # Viewport screenshot (not full page) so a click at (x, y) on the image = (x, y) in the browser.
    page.screenshot(path=str(tmp), mask=flows.secret_fields(page))
    tmp.replace(frame_path(handoff_id))  # swap in one go: the viewer never gets a half-written file


def apply_events(page: Page, handoff_id: int) -> None:
    with db.open_db() as conn:
        events = conn.execute("SELECT * FROM handoff_events WHERE handoff_id = ? AND applied = 0 ORDER BY id",
                              (handoff_id,)).fetchall()
    for ev in events:
        if ev["kind"] == "click":
            page.mouse.click(ev["x"], ev["y"])
        elif ev["kind"] == "type":
            page.keyboard.type(ev["text"] or "")
        elif ev["kind"] == "key" and ev["text"] in ALLOWED_KEYS:
            page.keyboard.press(ev["text"])
        with db.open_db() as conn:
            conn.execute("UPDATE handoff_events SET applied = 1 WHERE id = ?", (ev["id"],))


def wall_gone(page: Page) -> bool:
    try:
        page.wait_for_load_state()
        return not flows.wall_visible(page)
    except Exception:
        return False  # page is mid-navigation; look again on the next loop


def wait_for_human(page: Page, handoff_id: int, timeout_s: int = TIMEOUT_S) -> bool:
    """Blocks until the person clears the wall (True) or time runs out (False)."""
    deadline = time.monotonic() + timeout_s
    save_frame(page, handoff_id)
    while time.monotonic() < deadline:
        apply_events(page, handoff_id)
        try:
            save_frame(page, handoff_id)
        except Exception:
            pass  # mid-navigation; next frame will work
        if wall_gone(page):
            with db.open_db() as conn:
                conn.execute("UPDATE handoffs SET status = 'resolved', resolved_at = datetime('now')"
                             " WHERE id = ?", (handoff_id,))
            return True
        time.sleep(0.5)
    with db.open_db() as conn:
        conn.execute("UPDATE handoffs SET status = 'expired', resolved_at = datetime('now') WHERE id = ?",
                     (handoff_id,))
    return False


def wait_for_decision(page: Page, handoff_id: int, timeout_s: int = TIMEOUT_S) -> str:
    """A proposed repair: show the page as it is and wait for approve / reject. No clicks are
    passed to the page here. Returns 'resolved', 'rejected' or 'expired'."""
    save_frame(page, handoff_id)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with db.open_db() as conn:
            status = conn.execute("SELECT status FROM handoffs WHERE id = ?", (handoff_id,)).fetchone()["status"]
        if status != "open":
            return status
        time.sleep(0.5)
    with db.open_db() as conn:  # guarded, so an approval in the last half second still wins
        conn.execute("UPDATE handoffs SET status = 'expired', resolved_at = datetime('now')"
                     " WHERE id = ? AND status = 'open'", (handoff_id,))
        return conn.execute("SELECT status FROM handoffs WHERE id = ?", (handoff_id,)).fetchone()["status"]
