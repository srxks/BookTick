"""Link previews: what WhatsApp, Twitter/X, Telegram and others show when someone shares BookTick.

They read a few tags in the page's HTML head (og:title, og:description, og:image and Twitter's
twin tags) without running the page's script. Gradio's page template has slots for them but
leaves the image and description empty, and points og:url at gradio.app. So once the app is up
(register): the template's og:url becomes this app's address and its Gradio credit goes, the
config gets the image and description the template reads, and /share.png serves a 1200x630
card, drawn here on first request (no image file in the repo: a Space takes plain git pushes).
"""
import io
import os
import threading

import requests

from .config import APP_NAME, NOTICE, PUBLIC_URL

SHARE_TITLE = f"{APP_NAME}: ticket alerts for District"
SHARE_DESCRIPTION = ("Get pinged the second tickets open for your movie. Pick a cinema (or any in your city), and "
                     "BookTick alerts you on ntfy, Telegram or Discord. Free.")
W, H = 1200, 630
_card = {"png": None}
_card_lock = threading.Lock()


def font(bold, size):
    from PIL import ImageFont

    import matplotlib  # its DejaVu fonts come with Gradio, on the Space too

    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    path = os.path.join(os.path.dirname(matplotlib.__file__), "mpl-data", "fonts", "ttf", name)
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default()


def glow(size, color, box, blur):
    from PIL import Image, ImageDraw, ImageFilter

    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).ellipse(box, fill=color)
    return layer.filter(ImageFilter.GaussianBlur(blur))


def poster(url, height):
    """A movie poster from District's CDN, scaled to `height`, or None if it won't load."""
    from PIL import Image

    try:
        res = requests.get(url, timeout=6)
        res.raise_for_status()
        img = Image.open(io.BytesIO(res.content)).convert("RGB")
    except Exception:
        return None
    return img.resize((round(img.width * height / img.height), height))


def draw_card():
    """The share card: BookTick's mark, name and promise, and the posters config.NOTICE shows."""
    from PIL import Image, ImageDraw

    card = Image.new("RGBA", (W, H), (18, 19, 42, 255))
    card = Image.alpha_composite(card, glow((W, H), (255, 107, 74, 120), (-260, -300, 620, 440), 120))
    card = Image.alpha_composite(card, glow((W, H), (244, 63, 122, 105), (640, 260, 1500, 980), 140))
    d = ImageDraw.Draw(card)

    # The mark: a rounded square in the brand gradient, with a white ticket and a tick
    x, y, s = 80, 78, 120
    mark = Image.new("RGBA", (s, s))
    md = ImageDraw.Draw(mark)
    for i in range(s):  # top-left orange to bottom-right pink
        t = i / (s - 1)
        md.line([(0, i), (s, i)], fill=(round(255 - 11 * t), round(107 - 44 * t), round(74 + 48 * t), 255))
    rounded = Image.new("L", (s, s), 0)
    ImageDraw.Draw(rounded).rounded_rectangle((0, 0, s - 1, s - 1), radius=34, fill=255)
    card.paste(mark, (x, y), rounded)
    u = s / 48
    d.rounded_rectangle((x + 10 * u, y + 14 * u, x + 38 * u, y + 34 * u), radius=round(3 * u), fill="white")
    for cx in (x + 10 * u, x + 38 * u):  # the ticket's notches
        d.ellipse((cx - 4 * u, y + 20 * u, cx + 4 * u, y + 28 * u), fill=(250, 85, 98, 255))
    d.line([(x + 18 * u, y + 24.5 * u), (x + 22 * u, y + 28.5 * u), (x + 30 * u, y + 20 * u)],
           fill=(246, 74, 104, 255), width=round(3.4 * u), joint="curve")

    # The name and the promise
    big = font(True, 112)
    d.text((80, 230), "Book", font=big, fill="white")
    d.text((80 + d.textlength("Book", font=big), 230), "Tick", font=big, fill=(255, 112, 140, 255))
    body = font(False, 40)
    d.text((80, 382), "Get pinged the second tickets", font=body, fill=(230, 230, 240, 235))
    d.text((80, 432), "open for your movie on District.", font=body, fill=(230, 230, 240, 235))
    small = font(True, 28)
    chip = "Free · ntfy · Telegram · Discord"
    pill = Image.new("RGBA", (W, H), (0, 0, 0, 0))  # see-through: drawn on its own layer, then laid on
    ImageDraw.Draw(pill).rounded_rectangle((80, 516, 80 + d.textlength(chip, font=small) + 44, 568), radius=26,
                                           fill=(255, 255, 255, 30), outline=(255, 255, 255, 70), width=2)
    card = Image.alpha_composite(card, pill)
    d = ImageDraw.Draw(card)
    d.text((102, 526), chip, font=small, fill=(255, 255, 255, 235))

    # The movies everyone's watching for, tilted side by side
    posters = [poster(src, 360) for _, src in ((NOTICE or {}).get("posters") or [])[:2]]
    for i, img in enumerate(p for p in posters if p is not None):
        framed = Image.new("RGBA", (img.width + 12, img.height + 12), (255, 255, 255, 235))
        framed.paste(img, (6, 6))
        tilted = framed.rotate(7 if i == 0 else -6, expand=True, resample=Image.BICUBIC)
        card.alpha_composite(tilted, (730 + i * 165, 105 + i * 40))

    out = io.BytesIO()
    card.convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()


def card_png():
    with _card_lock:
        if _card["png"] is None:
            _card["png"] = draw_card()
        return _card["png"]


def patch_template():
    """Gradio's page template, with this app's address in og:url, its own image size, and no
    Gradio credit. Returns False if the template isn't as expected (a Gradio upgrade): then the
    previews keep Gradio's defaults, and nothing breaks."""
    import jinja2
    from gradio import routes

    env = routes.templates.env
    try:
        source = env.loader.get_source(env, "frontend/index.html")[0]
    except Exception:
        return False
    old_url = '<meta property="og:url" content="https://gradio.app/" />'
    credit = '<meta name="twitter:creator" content="@teamGradio" />'
    if old_url not in source:
        return False
    source = source.replace(old_url, (
        "<meta property=\"og:url\" content=\"{{ config.get('og_url') or '' }}\" />\n"
        f'\t\t<meta property="og:site_name" content="{APP_NAME}" />\n'
        f'\t\t<meta property="og:image:width" content="{W}" />\n'
        f'\t\t<meta property="og:image:height" content="{H}" />'))
    source = source.replace(credit, "")
    env.loader = jinja2.ChoiceLoader([jinja2.DictLoader({"frontend/index.html": source}), env.loader])
    if getattr(env, "cache", None) is not None:
        env.cache.clear()
    return True


def register(demo):
    """Once the app is up: the preview tags, and /share.png."""
    from fastapi.responses import Response

    base = PUBLIC_URL or ""
    demo.config["thumbnail"] = f"{base}/share.png" if base else ""
    demo.config["simple_description"] = SHARE_DESCRIPTION
    demo.config["og_url"] = f"{base}/" if base else ""
    demo.config["title"] = demo.config.get("title") or SHARE_TITLE
    patch_template()

    @demo.app.get("/share.png")
    async def share_card():
        import anyio  # drawing it takes a moment the first time: not on the event loop
        png = await anyio.to_thread.run_sync(card_png)
        return Response(png, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})
