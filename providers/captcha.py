"""Our OWN fake CAPTCHA: random characters drawn into a noisy PNG.

The automation never reads this image. A person does, through the hand-off.
"""
import io
import random
import secrets

from PIL import Image, ImageDraw, ImageFont

# No 0/O or 1/I/L, so a person isn't tricked by look-alike characters.
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def new_answer(length: int = 5) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def render_png(answer: str) -> bytes:
    img = Image.new("RGB", (230, 80), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=40)
    for _ in range(8):  # noise lines
        start = (random.randint(0, 230), random.randint(0, 80))
        end = (random.randint(0, 230), random.randint(0, 80))
        draw.line([start, end], fill=(170, 170, 170), width=2)
    x = 15
    for ch in answer:  # each character at a slightly different height
        colour = (random.randint(0, 90), random.randint(0, 90), random.randint(0, 90))
        draw.text((x, random.randint(8, 28)), ch, font=font, fill=colour)
        x += 40
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
