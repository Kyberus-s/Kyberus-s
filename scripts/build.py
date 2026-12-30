#!/usr/bin/env python3
"""Render the profile: live GitHub data + config.toml -> SVGs and README.

    python scripts/build.py                  # live data, needs GITHUB_TOKEN
    python scripts/build.py --data x.json    # render from a saved snapshot
    python scripts/build.py --save x.json    # live data, and keep a snapshot

Nothing is written unless every request succeeded, so an API failure leaves
the previous version of the profile in place.
"""

from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import math
import os
import random
import re
import sys
import tomllib
import urllib.request
from html import escape
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"

# Tron Legacy: near-black blue, light cyan, and CLU's orange as the accent.
BG, PANEL, LINE = "#04070c", "#070d15", "#12303f"
CYAN, ICE, DIM = "#19c9f0", "#d9f7ff", "#5f8a9b"
ORANGE, GREEN, RED = "#ff9a2e", "#3ddc97", "#ff5f56"
FONT = "ui-monospace,SFMono-Regular,Consolas,'Liberation Mono',Menlo,monospace"


# ── data ────────────────────────────────────────────────────────────────────

def gql(query: str, **variables):
    request = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "User-Agent": "profile-readme",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = json.load(response)
    if body.get("errors"):
        raise RuntimeError(body["errors"])
    return body["data"]


def fetch(login: str) -> dict:
    user = gql(
        """query($login:String!){user(login:$login){
             id createdAt avatarUrl(size:460) followers{totalCount}
             contributionsCollection{contributionCalendar{totalContributions
               weeks{contributionDays{date contributionCount weekday}}}}}}""",
        login=login,
    )["user"]

    repos, cursor = [], None
    while True:
        page = gql(
            """query($login:String!,$cursor:String){user(login:$login){
                 repositories(first:50,after:$cursor,ownerAffiliations:OWNER,
                   isFork:false,privacy:PUBLIC,orderBy:{field:PUSHED_AT,direction:DESC}){
                   pageInfo{hasNextPage endCursor}
                   nodes{name description url stargazerCount pushedAt
                     languages(first:10,orderBy:{field:SIZE,direction:DESC}){
                       edges{size node{name}}}}}}}""",
            login=login, cursor=cursor,
        )["user"]["repositories"]
        repos += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]

    added = deleted = 0
    for repo in repos:
        if repo["name"].lower() == login.lower():
            continue  # generated files here would inflate the count
        cursor = None
        while True:
            ref = gql(
                """query($login:String!,$name:String!,$id:ID!,$cursor:String){
                     repository(owner:$login,name:$name){defaultBranchRef{target{
                       ... on Commit{history(first:100,after:$cursor,author:{id:$id}){
                         pageInfo{hasNextPage endCursor}
                         nodes{additions deletions}}}}}}}""",
                login=login, name=repo["name"], id=user["id"], cursor=cursor,
            )["repository"]["defaultBranchRef"]
            if ref is None:  # empty repository
                break
            history = ref["target"]["history"]
            added += sum(c["additions"] for c in history["nodes"])
            deleted += sum(c["deletions"] for c in history["nodes"])
            if not history["pageInfo"]["hasNextPage"]:
                break
            cursor = history["pageInfo"]["endCursor"]

    calendar = user["contributionsCollection"]["contributionCalendar"]
    return {
        "created": user["createdAt"],
        "avatar": user["avatarUrl"],
        "followers": user["followers"]["totalCount"],
        "contributions": calendar["totalContributions"],
        "weeks": [
            [[d["date"], d["weekday"], d["contributionCount"]] for d in w["contributionDays"]]
            for w in calendar["weeks"]
        ],
        "added": added,
        "deleted": deleted,
        "repos": [
            {
                "name": r["name"], "description": r["description"] or "", "url": r["url"],
                "stars": r["stargazerCount"], "pushed": r["pushedAt"],
                "languages": {e["node"]["name"]: e["size"] for e in r["languages"]["edges"]},
            }
            for r in repos
        ],
    }


def flatten(image: Image.Image) -> Image.Image:
    """Put transparent images on black instead of exposing hidden pixels."""
    image = image.convert("RGBA")
    return Image.alpha_composite(Image.new("RGBA", image.size, "black"), image).convert("RGB")


def load_avatar(url: str) -> Image.Image:
    if not url.startswith("https://"):
        return flatten(Image.open(url))
    request = urllib.request.Request(url, headers={"User-Agent": "profile-readme"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return flatten(Image.open(io.BytesIO(response.read())))


# ── svg helpers ─────────────────────────────────────────────────────────────

def text(x, y, value, fill=ICE, size=15, extra=""):
    return f'<text x="{x}" y="{y}" fill="{fill}" font-size="{size}" {extra}>{escape(str(value))}</text>'


def svg(width, height, title, css, body):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" font-family="{FONT}">'
        f"<title>{escape(title)}</title><style>text{{white-space:pre}}{css}"
        "@media (prefers-reduced-motion:reduce){*{animation:none!important}}</style>"
        '<defs><filter id="glow" x="-50%" y="-50%" width="200%" height="200%">'
        '<feGaussianBlur stdDeviation="4" result="b"/><feMerge><feMergeNode in="b"/>'
        '<feMergeNode in="SourceGraphic"/></feMerge></filter></defs>'
        f'<rect x=".5" y=".5" width="{width - 1}" height="{height - 1}" rx="12" '
        f'fill="{BG}" stroke="{LINE}"/>' + "".join(body) + "</svg>\n"
    )


def plural(n, unit):
    return f"{n} {unit}{'' if n == 1 else 's'}"


def uptime(since: str, today: dt.date) -> str:
    start = dt.date.fromisoformat(since)
    months = (today.year - start.year) * 12 + today.month - start.month
    if today.day < start.day:
        months -= 1
    if months < 1:
        return plural((today - start).days, "day")
    years, months = divmod(months, 12)
    return ", ".join(plural(n, u) for n, u in ((years, "year"), (months, "month")) if n)


# ── identity.svg ────────────────────────────────────────────────────────────

COLS, ROWS = 84, 50
CELL_W, CELL_H = 4.4, 7.4
CX, CY = 220, 290
# Several glyphs per density step, so flat areas read as code and not as a fill.
RAMP = [" ", ".:'", "-;~", "=+*", "x?7v", "01c3", "5S4A", "8#0B", "@M%W"]


def avatar_ascii(image: Image.Image, seed: str) -> list[list[tuple[str, int]]]:
    """Avatar -> rows of (glyph, brightness level). Level 0 is empty."""
    rng = random.Random(seed)
    image = ImageOps.fit(image, (COLS * 4, COLS * 4))
    side = image.width - 1
    border = [image.getpixel((i, j)) for i in range(side + 1) for j in (0, side)]
    border += [image.getpixel((j, i)) for i in range(side + 1) for j in (0, side)]
    background = tuple(sorted(c[k] for c in border)[len(border) // 2] for k in range(3))
    spread = sum(sum(abs(c[k] - background[k]) for k in range(3)) for c in border) / len(border)

    if spread < 12:
        # Flat backdrop (identicon, logo): what differs from it is the subject.
        data = image.convert("RGB").tobytes()
        distance = bytes(
            min(255, sum(abs(data[i + k] - background[k]) for k in range(3)))
            for i in range(0, len(data), 3)
        )
        gray = ImageOps.autocontrast(Image.frombytes("L", image.size, distance))
    else:
        # Equalize the subject only, so dark pictures keep their detail and a
        # black backdrop stays empty.
        gray = ImageOps.autocontrast(ImageOps.grayscale(image), cutoff=1)
        subject = gray.point(lambda v: 255 if v > 14 else 0)
        if subject.getbbox():
            even = ImageOps.equalize(gray, mask=subject)
            gray = Image.composite(Image.blend(gray, even, .6), gray, subject)
        gray = gray.filter(ImageFilter.UnsharpMask(radius=6, percent=90, threshold=2))

    gray = gray.resize((COLS, ROWS), Image.Resampling.LANCZOS)
    rows = []
    for y in range(ROWS):
        row = []
        for x in range(COLS):
            level = round(gray.getpixel((x, y)) / 255 * (len(RAMP) - 1))
            row.append((rng.choice(RAMP[level]), level))
        rows.append(row)
    return rows


def arc_ring(radius, width, dashes, color, speed, opacity=1.0):
    """A rotating ring; dashes are fractions of the circumference."""
    length = 2 * math.pi * radius
    pattern = " ".join(f"{d * length:.1f}" for d in dashes)
    return (
        f'<circle r="{radius}" fill="none" stroke="{color}" stroke-width="{width}" '
        f'stroke-dasharray="{pattern}" opacity="{opacity}" '
        f'style="animation:spin {abs(speed)}s linear infinite{" reverse" if speed < 0 else ""}"/>'
    )


def identity_svg(cfg: dict, data: dict, avatar: Image.Image, today: dt.date) -> str:
    user = cfg["user"]
    # One 16 s loop: disc -> cubes fly -> avatar -> cubes return -> disc.
    css = (
        "@keyframes spin{to{transform:rotate(360deg)}}"
        "@keyframes disc{0%,36%{opacity:1}42%,92%{opacity:0}98%,100%{opacity:1}}"
        "@keyframes face{0%,41%{opacity:0}47%,86%{opacity:1}92%,100%{opacity:0}}"
        "@keyframes cube{0%,34%{opacity:0;transform:none}37%{opacity:1;transform:none}"
        "46%{opacity:1;transform:translate(var(--x),var(--y))}"
        "49%,84%{opacity:0;transform:translate(var(--x),var(--y))}"
        "87%{opacity:1;transform:translate(var(--x),var(--y))}"
        "95%{opacity:1;transform:none}98%,100%{opacity:0;transform:none}}"
        "@keyframes blink{50%{opacity:0}}@keyframes scan{from{transform:translateY(0)}"
        "to{transform:translateY(410px)}}"
        ".disc{animation:disc 16s infinite}.f{opacity:0;animation:face 16s infinite}"
        ".c{opacity:0;animation:cube 16s ease-in-out infinite}"
        ".cur{animation:blink 1.1s steps(1) infinite}.scan{animation:scan 6s linear infinite}"
    )
    out = [
        text(24, 32, f"{cfg['prompt']}:~$", CYAN, 15, 'font-weight="700"'),
        text(24 + 8.9 * (len(cfg["prompt"]) + 4), 32, "./identify --live", ICE),
        f'<path d="M1 50H999" stroke="{LINE}"/>',
        f'<rect x="20" y="70" width="400" height="450" rx="6" fill="{PANEL}" stroke="{LINE}"/>',
        # corner brackets
        f'<path d="M32 98V82H48M392 82H408V98M408 492V508H392M48 508H32V492" '
        f'fill="none" stroke="{CYAN}" stroke-width="2" opacity=".8"/>',
    ]

    # Identity disc.
    out += [
        f'<g transform="translate({CX} {CY})"><g class="disc" filter="url(#glow)">',
        f'<circle r="150" fill="{BG}" stroke="{CYAN}" stroke-width="2" opacity=".9"/>',
        arc_ring(138, 11, (.30, .03, .14, .03, .47, .03), CYAN, 24, .9),
        arc_ring(120, 2, (.01, .015), CYAN, -40, .55),
        arc_ring(104, 5, (.22, .11, .08, .09), ICE, -14),
        arc_ring(88, 2, (.4, .1), CYAN, 18, .7),
        arc_ring(74, 7, (.06, .27), ORANGE, 9),
        f'<circle r="54" fill="none" stroke="{ICE}" stroke-width="4"/>',
        f'<circle r="44" fill="none" stroke="{CYAN}" stroke-width="1" opacity=".6"/>',
        text(0, 13, user[0].upper(), ICE, 38, 'text-anchor="middle" font-weight="700"'),
        "</g></g>",
    ]

    # Avatar, one text run per stretch of similar brightness. textLength pins the
    # grid so it lines up whatever monospace font the visitor has.
    glyphs = avatar_ascii(avatar, user)
    x0, y0 = CX - COLS * CELL_W / 2, CY - ROWS * CELL_H / 2
    lit = []
    for r, row in enumerate(glyphs):
        delay = (r % 7) * 0.07
        out.append(f'<g class="f" style="animation-delay:{delay:.2f}s" font-size="7.3">')
        c = 0
        while c < COLS:
            band = (row[c][1] + 2) // 3
            start = c
            while c < COLS and (row[c][1] + 2) // 3 == band:
                if row[c][1] >= 4:
                    lit.append((x0 + c * CELL_W, y0 + r * CELL_H))
                c += 1
            if band == 0:
                continue
            run = escape("".join(g for g, _ in row[start:c]))
            color = {1: "#0f5f78", 2: CYAN, 3: "#a9efff"}[band]
            out.append(
                f'<text x="{x0 + start * CELL_W:g}" y="{y0 + (r + .8) * CELL_H:g}" '
                f'textLength="{(c - start) * CELL_W:g}" fill="{color}">{run}</text>'
            )
        out.append("</g>")

    # Derezz cubes travelling from the disc to the avatar.
    rng = random.Random(user)
    for target in rng.sample(lit, min(170, len(lit))):
        angle, radius = rng.uniform(0, 2 * math.pi), rng.choice((54, 104, 138, 150))
        x, y = CX + radius * math.cos(angle), CY + radius * math.sin(angle)
        color = ORANGE if rng.random() < .12 else CYAN
        out.append(
            f'<rect class="c" x="{x:.0f}" y="{y:.0f}" width="5" height="5" fill="{color}" '
            f'style="--x:{target[0] - x:.0f}px;--y:{target[1] - y:.0f}px;'
            f'animation-delay:{rng.uniform(0, .5):.2f}s"/>'
        )
    out.append(f'<rect class="scan" x="33" y="84" width="374" height="2" fill="{CYAN}" opacity=".22"/>')

    # Terminal panel.
    left, right = 450, 976

    def row(y, key, value, color=ICE):
        # .62em is wider than any common monospace font, so leaders never collide.
        a = left + 22 + (len(key) + 1) * 9.3
        b = right - (len(value) + 1) * 9.3
        dots = (
            f'<path d="M{a:.0f} {y - 4}H{b:.0f}" stroke="{LINE}" stroke-width="2" stroke-dasharray="2 6"/>'
            if b > a else ""
        )
        return (
            text(left, y, ">", LINE) + text(left + 18, y, key, CYAN) + dots
            + text(right, y, value, color, 15, 'text-anchor="end"')
        )

    def header(y, title):
        a = left + (len(title) + 1) * 9.6
        return (
            text(left, y, title, ORANGE, 15, 'font-weight="700"')
            + f'<path d="M{a:.0f} {y - 5}H{right}" stroke="{ORANGE}" opacity=".45"/>'
        )

    y = 88
    out.append(header(y, f"IDENTITY // {cfg.get('name', user)}"))
    for key, value in cfg["identity"][:8]:
        if "{uptime}" in value:
            birthdate = os.environ.get("BIRTHDATE")
            if not birthdate:
                sys.exit("{uptime} needs the BIRTHDATE variable (YYYY-MM-DD)")
            value = value.replace("{uptime}", uptime(birthdate, today))
        y += 27
        out.append(row(y, key, value))

    y = 336
    out.append(header(y, "TELEMETRY // GitHub"))
    stats = [
        ("Programs (repos)", f"{len(data['repos']):,}"),
        ("Stars", f"{sum(r['stars'] for r in data['repos']):,}"),
        ("Contributions, last year", f"{data['contributions']:,}"),
        ("Followers", f"{data['followers']:,}"),
    ]
    for key, value in stats:
        y += 27
        out.append(row(y, key, value))
    y += 27
    plus, minus = f"+{data['added']:,}", f"-{data['deleted']:,}"
    out.append(row(y, "Lines of code", f"{plus} {minus}", "none"))
    out.append(
        f'<text x="{right}" y="{y}" text-anchor="end" font-size="15">'
        f'<tspan fill="{GREEN}">{plus}</tspan> <tspan fill="{RED}">{minus}</tspan></text>'
    )
    out += [
        text(left, 512, "$", CYAN),
        f'<rect class="cur" x="{left + 18}" y="499" width="9" height="17" fill="{CYAN}"/>',
        text(right, 512, f"last sync {today.isoformat()} UTC", DIM, 12, 'text-anchor="end"'),
    ]
    return svg(1000, 540, f"{user} identity panel", css, out)


# ── typing.svg ──────────────────────────────────────────────────────────────

def typing_svg(phrases: list[str]) -> str:
    """Phrases typed left to right in a loop, one key press per frame."""
    size, advance, y = 24, 14.4, 41
    frames, clock = [], 0.0  # (time, phrase, visible characters)
    for p, phrase in enumerate(phrases):
        for n in range(len(phrase) + 1):
            frames.append((clock, p, n))
            clock += .07
        clock += 2.2
        for n in range(len(phrase) - 1, -1, -1):
            frames.append((clock, p, n))
            clock += .02
        clock += .35

    times = ";".join(f"{t / clock:.5f}" for t, _, _ in frames)
    left = [500 - len(phrase) * advance / 2 for phrase in phrases]

    def animate(attribute, values):
        return (
            f'<animate attributeName="{attribute}" dur="{clock:.2f}s" repeatCount="indefinite" '
            f'calcMode="discrete" keyTimes="{times}" values="{";".join(values)}"/>'
        )

    def line(p, extra=""):
        return text(f"{left[p]:.1f}", y, phrases[p], CYAN, size,
                    f'font-weight="700" textLength="{len(phrases[p]) * advance:.1f}" {extra}')

    out = ['<g class="live">']
    for p in range(len(phrases)):
        widths = [f"{n * advance:.1f}" if q == p else "0" for _, q, n in frames]
        out.append(
            f'<clipPath id="t{p}"><rect x="{left[p]:.1f}" y="8" width="0" height="48">'
            f'{animate("width", widths)}</rect></clipPath>' + line(p, f'clip-path="url(#t{p})"')
        )
    cursor = [f"{left[p] + n * advance + 3:.1f}" for _, p, n in frames]
    out.append(
        f'<rect x="{cursor[0]}" y="20" width="12" height="26" fill="{ICE}">{animate("x", cursor)}</rect></g>'
        f'<g class="still">{line(0)}</g>'
    )
    css = (
        ".still{display:none}@media (prefers-reduced-motion:reduce)"
        "{.live{display:none}.still{display:inline}}"
    )
    return svg(1000, 64, " ".join(phrases), css, out)


# ── grid.svg ────────────────────────────────────────────────────────────────

def grid_svg(data: dict) -> str:
    """Contribution calendar as an oblique city, with light cycles between lanes."""
    weeks = data["weeks"][-53:]
    peak = max((d[2] for w in weeks for d in w), default=0)
    step, skew, depth, x0, y0 = 16.4, 9, 13, 100, 128

    def at(week, day):
        return x0 + week * step - day * skew, y0 + day * depth

    css = (
        "@keyframes ride{0%{transform:translateX(-160px)}100%{transform:translateX(1160px)}}"
        "@keyframes back{0%{transform:translateX(1160px)}100%{transform:translateX(-160px)}}"
        ".r{animation:ride 7s linear infinite}.b{animation:back 9s linear infinite}"
    )
    out = [
        '<defs><linearGradient id="tc"><stop offset="0" stop-color="#19c9f0" stop-opacity="0"/>'
        '<stop offset="1" stop-color="#19c9f0"/></linearGradient>'
        '<linearGradient id="to"><stop offset="0" stop-color="#ff9a2e"/>'
        '<stop offset="1" stop-color="#ff9a2e" stop-opacity="0"/></linearGradient>'
        '<clipPath id="in"><rect x="1" y="50" width="998" height="195"/></clipPath></defs>',
        text(24, 32, "THE GRID", ORANGE, 15, 'font-weight="700"'),
        text(112, 32, "// one year of contributions", DIM, 14),
        text(976, 32, f"{data['contributions']:,} total", ICE, 14, 'text-anchor="end"'),
        '<g clip-path="url(#in)">',
    ]

    def cycle(y, forward):
        name, grad, color = ("r", "tc", CYAN) if forward else ("b", "to", ORANGE)
        head = 120 if forward else -14
        return (
            f'<g class="{name}"><rect x="0" y="{y - 5}" width="120" height="5" fill="url(#{grad})"/>'
            f'<rect x="{head}" y="{y - 8}" width="14" height="8" rx="4" fill="{color}" filter="url(#glow)"/></g>'
        )

    out.append(cycle(y0 - 4, False))
    for day in range(7):
        for i, week in enumerate(weeks):
            entry = next((d for d in week if d[1] == day), None)
            if entry is None:
                continue
            x, y = at(i, day)
            w, sx, sy = step - 3, -skew * .8, depth * .8
            floor = f"M{x:.1f} {y:.1f}h{w:.1f}l{sx:.1f} {sy:.1f}h{-w:.1f}z"
            count = entry[2]
            if not count:
                out.append(f'<path d="{floor}" fill="#091a26" stroke="#164458" stroke-width=".7"/>')
                continue
            level = math.sqrt(count / peak)
            h = 5 + 55 * level
            front, side, top = (
                ("#8a4c0c", "#5e3308", ORANGE) if count == peak and peak > 1
                else ("#0b6b86", "#07465a", CYAN if level < .75 else "#a9efff")
            )
            fx, fy = x + sx, y + sy
            out.append(
                f"<g><title>{entry[0]}: {count}</title>"
                f'<path d="M{fx:.1f} {fy:.1f}h{w:.1f}v{-h:.1f}h{-w:.1f}z" fill="{front}"/>'
                f'<path d="M{fx + w:.1f} {fy:.1f}l{-sx:.1f} {-sy:.1f}v{-h:.1f}l{sx:.1f} {sy:.1f}z" fill="{side}"/>'
                f'<path d="M{x:.1f} {y - h:.1f}h{w:.1f}l{sx:.1f} {sy:.1f}h{-w:.1f}z" fill="{top}"/></g>'
            )
    out.append(cycle(y0 + 7 * depth + 8, True))
    out.append("</g>")
    return svg(1000, 250, "Contributions over the last year", css, out)


# ── languages.svg ───────────────────────────────────────────────────────────

def languages(repos: list[dict]) -> list[tuple[str, float]]:
    totals: dict[str, int] = {}
    for repo in repos:
        for name, size in repo["languages"].items():
            totals[name] = totals.get(name, 0) + size
    whole = sum(totals.values())
    top = sorted(totals.items(), key=lambda kv: -kv[1])[:6]
    return [(name, size / whole) for name, size in top] if whole else []


def languages_svg(mix: list[tuple[str, float]]) -> str:
    css = (
        "@keyframes grow{from{transform:scaleX(0)}}"
        ".g{transform-box:fill-box;transform-origin:left;animation:grow 1.2s ease-out}"
    )
    out = [
        text(24, 32, "ENERGY SOURCES", ORANGE, 15, 'font-weight="700"'),
        text(170, 32, "// languages in my public repos, by code size", DIM, 14),
    ]
    for i, (name, share) in enumerate(mix):
        y = 66 + i * 28
        out += [
            text(24, y, name[:18], CYAN),
            f'<rect x="210" y="{y - 11}" width="690" height="10" fill="#0a1a24"/>',
            f'<rect class="g" x="210" y="{y - 11}" width="{max(3, 690 * share):.1f}" height="10" fill="{CYAN}"/>',
            text(976, y, f"{share:.1%}", ICE, 15, 'text-anchor="end"'),
        ]
    return svg(1000, 66 + len(mix) * 28 - 4, "Languages in public repositories", css, out)


# ── readme ──────────────────────────────────────────────────────────────────

def md(value: str) -> str:
    """Repo descriptions are free text: keep them from breaking the table."""
    return re.sub(r"([\\`*_\[\]|@])", r"\\\1", escape(" ".join(value.split())))


def live_section(cfg: dict, repos: list[dict], mix) -> str:
    parts = []
    if cfg.get("arsenal"):
        parts.append("### `$ cat arsenal.yml`\n\n| | |\n|:--|:--|\n" + "\n".join(
            f"| **{md(k)}** | {' '.join(f'`{tool}`' for tool in tools)} |"
            for k, tools in cfg["arsenal"].items()
        ))
    if repos:
        table = "### `$ ls -t ./programs`\n\n| Program | What it does | ★ | Last push |\n|:--|:--|--:|:--|\n"
        table += "\n".join(
            f"| [**{md(r['name'])}**]({r['url']}) | {md(r['description']) or '—'} | {r['stars']} | {r['pushed'][:10]} |"
            for r in repos[:6]
        )
        parts.append(table)
    if mix:
        alt = ", ".join(f"{name} {share:.0%}" for name, share in mix)
        parts.append(f'<img src="assets/languages.svg" width="1000" alt="Languages: {escape(alt)}">')
    if cfg.get("links"):
        parts.append("### `$ connect --list`\n\n" + " · ".join(
            f"[{md(name)}]({url})" for name, url in cfg["links"].items()
        ))
    return "\n\n".join(parts)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, help="render from a snapshot instead of the API")
    parser.add_argument("--save", type=Path, help="also save the fetched data")
    parser.add_argument("--out", type=Path, default=ROOT, help="output folder (default: this repo)")
    args = parser.parse_args()

    cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    if args.data:
        data = json.loads(args.data.read_text(encoding="utf-8"))
    elif os.environ.get("GITHUB_TOKEN"):
        data = fetch(cfg["user"])
    else:
        sys.exit("Set GITHUB_TOKEN, or pass --data snapshot.json")
    if args.save:
        args.save.write_text(json.dumps(data, indent=1), encoding="utf-8")

    today = dt.datetime.now(dt.timezone.utc).date()
    hidden = {name.lower() for name in cfg.get("hide_repos", [])} | {cfg["user"].lower()}
    shown = [r for r in data["repos"] if r["name"].lower() not in hidden]
    mix = languages(shown)

    avatar = load_avatar(data["avatar"])
    if crop := cfg.get("avatar_crop"):
        avatar = avatar.crop(tuple(round(f * n) for f, n in zip(crop, avatar.size * 2)))

    # Render everything first, write last.
    files = {
        "assets/identity.svg": identity_svg(cfg, data, avatar, today),
        "assets/typing.svg": typing_svg(cfg["typing"]),
        "assets/grid.svg": grid_svg(data),
    }
    if mix:
        files["assets/languages.svg"] = languages_svg(mix)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    start, end = "<!-- live:start -->", "<!-- live:end -->"
    if start not in readme or end not in readme:
        sys.exit(f"README.md must keep the {start} and {end} markers")
    head, tail = readme.split(start)[0], readme.split(end)[1]
    live = live_section(cfg, shown, mix)
    files["README.md"] = f"{head}{start}\n{live + chr(10) if live else ''}{end}{tail}"

    for name, content in files.items():
        path = args.out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        print(f"{name}: {len(content.encode()):,} bytes")


if __name__ == "__main__":
    main()
