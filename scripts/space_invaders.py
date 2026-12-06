#!/usr/bin/env python3
"""Render the contribution graph as a space-invader animation (animated SVG).

A small ship flies under the grid from left to right, stopping under every
week that has contributions. Each green cell takes as many hits as its
contribution level (4 down to 1), stepping down through lighter shades of
green on every hit before being destroyed. Destroyed cells occasionally drop
random power-ups (Twin Blasters, Hyper Beam, Plasma Bomb) that fall to the
ship and change its weapon for the next few columns. After the sweep the ship
drifts around the grid while the cells refill, then loops seamlessly.

Writes a light and a dark SVG into the output directory (default: dist/).
Needs GITHUB_TOKEN (the Actions token is enough) for the GraphQL API.
"""
import json
import os
import random
import sys
import urllib.request

OWNER = os.environ.get("GH_OWNER", "yyoel")
OUT_DIR = sys.argv[1] if len(sys.argv) > 1 else "dist"

# Geometry (px)
CELL, GAP = 11, 3
PITCH = CELL + GAP
COLS, ROWS = 53, 7
PAD_X, PAD_Y = 36, 36  # room for the ship to fly around the grid
GRID_W, GRID_H = COLS * PITCH - GAP, ROWS * PITCH - GAP
SHIP_Y = PAD_Y + GRID_H + 22  # top of the ship in the bottom lane
TOP_Y = 8                     # top of the ship in the top lane
WIDTH, HEIGHT = GRID_W + 2 * PAD_X, SHIP_Y + 24

# Timing (seconds)
MOVE = 0.09          # ship travel per column
FIRE_GAP = 0.14      # time between normal shots
TWIN_GAP = 0.16      # time between twin-blaster volleys
TWIN_STAGGER = 0.045 # stagger between left and right twin bolts
BULLET_SPEED = 540   # px/s for normal & twin bolts
BOMB_SPEED = 420     # px/s for plasma bomb
DROP_SPEED = 145     # px/s for falling power-up capsules
FLASH = 0.07         # how long a hit cell flashes
BEAM_TICK = 0.075    # interval between damage ticks inside a hyper beam
START_HOLD = 0.8     # pause before the ship starts
DRIFT_SPEED = 230    # px/s while drifting around the grid
TURN = 0.35          # time to turn 90 degrees at a corner

POWERUP_TYPES = ("twin", "beam", "bomb")
POWERUP_CHARGES = {"twin": 3, "beam": 2, "bomb": 2}

LEVELS = ["NONE", "FIRST_QUARTILE", "SECOND_QUARTILE", "THIRD_QUARTILE", "FOURTH_QUARTILE"]
PALETTES = {
    "light": {
        "cells": ["#ebedf0", "#9be9a8", "#40c463", "#30a14e", "#216e39"],
        "ship": "#0969da",
        "bullet": "#bf8700",
        "flash": "#fb8f44",
        "twin": "#0284c7",
        "beam": "#db2777",
        "beam_core": "#ffffff",
        "bomb": "#d97706",
        "bomb_ring": "#ea580c",
        "pickup_glyph": "#ffffff",
    },
    "dark": {
        "cells": ["#161b22", "#0e4429", "#006d32", "#26a641", "#39d353"],
        "ship": "#58a6ff",
        "bullet": "#e3b341",
        "flash": "#ffa657",
        "twin": "#38bdf8",
        "beam": "#f43f5e",
        "beam_core": "#ffffff",
        "bomb": "#fbbf24",
        "bomb_ring": "#fb923c",
        "pickup_glyph": "#0d1117",
    },
}

# Pixel-art ship, 11 x 8; '#' is a filled pixel (2px each).
SHIP = [
    ".....#.....",
    "....###....",
    "....###....",
    ".#########.",
    "###########",
    "###########",
    "##.#####.##",
    "#.........#",
]
PX = 2
SHIP_W = len(SHIP[0]) * PX
SHIP_H = len(SHIP) * PX
LEFT_X = PAD_X - SHIP_W - 8          # left corner lane
RIGHT_X = PAD_X + GRID_W + 8         # right corner lane

QUERY = """
query($login: String!) {
  user(login: $login) {
    contributionsCollection {
      contributionCalendar {
        weeks { contributionDays { weekday contributionLevel } }
      }
    }
  }
}
"""


def fetch_grid():
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        sys.exit("GITHUB_TOKEN is not set")
    body = json.dumps({"query": QUERY, "variables": {"login": OWNER}}).encode()
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=body,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.load(resp)
    if "errors" in data:
        sys.exit(f"GraphQL error: {data['errors']}")
    weeks = data["data"]["user"]["contributionsCollection"]["contributionCalendar"]["weeks"]
    weeks = weeks[-COLS:]
    # grid[col][row] = level index, or None where the calendar has no day
    grid = [[None] * ROWS for _ in weeks]
    for c, week in enumerate(weeks):
        for day in week["contributionDays"]:
            grid[c][day["weekday"]] = LEVELS.index(day["contributionLevel"])
    return grid


def cell_xy(c, r):
    return PAD_X + c * PITCH, PAD_Y + r * PITCH


def ship_x(c):
    """Left edge of the ship when it is centred under column c."""
    return PAD_X + c * PITCH + CELL / 2 - SHIP_W / 2


def pick_drop_columns(active_cols, rng):
    """Choose well-spaced random columns (never the last) to drop power-ups."""
    candidates = active_cols[:-1]
    n = len(active_cols)
    if n < 2:
        return set()
    if n <= 5:
        count = 1
    elif n <= 12:
        count = 2
    elif n <= 24:
        count = 3
    else:
        count = 4
    count = min(count, len(candidates))
    chosen = set()
    for i in range(count):
        lo = i * len(candidates) // count
        hi = (i + 1) * len(candidates) // count
        if lo < hi:
            chosen.add(rng.choice(candidates[lo:hi]))
    return chosen


def plan(grid, rng=None):
    """Simulate the sweep, multi-hit cells, power-ups, refill and drift loop."""
    if rng is None:
        rng = random.Random()

    n_cols = len(grid)
    hp = [[(level or 0) for level in col] for col in grid]
    active_cols = [c for c in range(n_cols) if any(hp[c])]
    drop_cols = pick_drop_columns(active_cols, rng)

    # Shuffled deck of power-up types so sweeps show variety before repeating
    deck = list(POWERUP_TYPES)
    rng.shuffle(deck)
    deck_idx = 0

    def next_powerup_kind():
        nonlocal deck_idx
        if deck_idx >= len(deck):
            rng.shuffle(deck)
            deck_idx = 0
        kind = deck[deck_idx]
        deck_idx += 1
        return kind

    t = START_HOLD
    stops = [(0.0, LEFT_X, SHIP_Y, 0, "linear"), (t, LEFT_X, SHIP_Y, 0, "linear")]
    cell_hits = {}    # (c, r) -> list of (hit_time, new_level)
    bolts = []        # (col, x_offset, target_row, fire_time, hit_time, color_key, style)
    beams = []        # (col, top_y, start_time, end_time)
    explosions = []   # (col, row, impact_time)
    drops = []        # (col, row, drop_time, catch_time, kind)
    ship_colors = [(0.0, "ship")]

    active_powerup = None
    charges = 0
    pending_drops = 0
    last_event = t

    def record_hit(c, r, hit_t, dmg=1):
        """Apply dmg (1-by-1 with tiny stagger if >1) and return final hit_t."""
        nonlocal last_event
        applied = 0
        ht = hit_t
        while applied < dmg and hp[c][r] > 0:
            hp[c][r] -= 1
            ht = hit_t + applied * 0.065
            cell_hits.setdefault((c, r), []).append((ht, hp[c][r]))
            last_event = max(last_event, ht)
            applied += 1
        return ht

    def has_future_targets(after_col):
        return any(hp[nc][nr] > 0 for nc in range(after_col + 1, n_cols) for nr in range(ROWS))

    for c in range(n_cols):
        t += MOVE
        stops.append((t, ship_x(c), SHIP_Y, 0, "linear"))

        if c in drop_cols:
            pending_drops += 1

        if not any(hp[c]):
            continue

        last_col_hit = t
        last_destroyed_row = None
        used_powerup = active_powerup is not None

        if active_powerup == "beam":
            # Full-column hyper beam burns through every green cell in column c
            beam_targets = [r for r in range(ROWS - 1, -1, -1) if hp[c][r] > 0]
            top_row = min(beam_targets)
            top_y = cell_xy(c, top_row)[1]
            beam_start = t + 0.05
            beam_end = beam_start + 0.12
            for idx, r in enumerate(beam_targets):
                row_start = beam_start + 0.03 + idx * 0.015
                while hp[c][r] > 0:
                    hp[c][r] -= 1
                    cell_hits.setdefault((c, r), []).append((row_start, hp[c][r]))
                    beam_end = max(beam_end, row_start + 0.10)
                    last_col_hit = max(last_col_hit, row_start)
                    last_event = max(last_event, row_start)
                    row_start += BEAM_TICK
                last_destroyed_row = r
            beams.append((c, top_y, beam_start, beam_end))
            t = beam_end + 0.04

        elif active_powerup == "bomb":
            # Launch plasma bomb at bottom-most target; splash damages 3x3 area
            bottom_r = max(r for r in range(ROWS) if hp[c][r] > 0)
            fire = t + 0.04
            dist = SHIP_Y - (cell_xy(c, bottom_r)[1] + CELL)
            impact = fire + dist / BOMB_SPEED
            bolts.append((c, 0.0, bottom_r, fire, impact, "bomb", "orb"))
            explosions.append((c, bottom_r, impact))

            # Center takes 3 damage, surrounding 8 cells take 2 damage
            last_col_hit = max(last_col_hit, record_hit(c, bottom_r, impact, dmg=3))
            if hp[c][bottom_r] == 0:
                last_destroyed_row = bottom_r
            for dc in (-1, 0, 1):
                for dr in (-1, 0, 1):
                    if dc == 0 and dr == 0:
                        continue
                    nc, nr = c + dc, bottom_r + dr
                    if 0 <= nc < n_cols and 0 <= nr < ROWS and hp[nc][nr] > 0:
                        hit_end = record_hit(nc, nr, impact + 0.045, dmg=2)
                        last_col_hit = max(last_col_hit, hit_end)
                        if nc == c and hp[nc][nr] == 0:
                            last_destroyed_row = nr

            t = max(fire + 0.22, last_col_hit + 0.06)

            # Mop up any remaining cells in column c with normal shots
            for r in range(ROWS - 1, -1, -1):
                while hp[c][r] > 0:
                    fire = t
                    dist = SHIP_Y - (cell_xy(c, r)[1] + CELL)
                    hit = fire + dist / BULLET_SPEED
                    bolts.append((c, 0.0, r, fire, hit, "bullet", "bolt"))
                    last_col_hit = max(last_col_hit, record_hit(c, r, hit, dmg=1))
                    if hp[c][r] == 0:
                        last_destroyed_row = r
                    t += FIRE_GAP

        elif active_powerup == "twin":
            # Twin blasters: fire rapid pairs of cyan bolts (2 damage per volley)
            for r in range(ROWS - 1, -1, -1):
                while hp[c][r] > 0:
                    fire_l = t
                    dist_l = SHIP_Y - (cell_xy(c, r)[1] + CELL)
                    hit_l = fire_l + dist_l / BULLET_SPEED
                    bolts.append((c, -3.0, r, fire_l, hit_l, "twin", "bolt"))
                    last_col_hit = max(last_col_hit, record_hit(c, r, hit_l, dmg=1))
                    if hp[c][r] == 0:
                        last_destroyed_row = r

                    # Right bolt hits same cell if alive, or passes through to next target above
                    fire_r = t + TWIN_STAGGER
                    next_r = r if hp[c][r] > 0 else next(
                        (ur for ur in range(r - 1, -1, -1) if hp[c][ur] > 0), None
                    )
                    if next_r is not None:
                        dist_r = SHIP_Y - (cell_xy(c, next_r)[1] + CELL)
                        hit_r = fire_r + dist_r / BULLET_SPEED
                        bolts.append((c, 3.0, next_r, fire_r, hit_r, "twin", "bolt"))
                        last_col_hit = max(last_col_hit, record_hit(c, next_r, hit_r, dmg=1))
                        if hp[c][next_r] == 0:
                            last_destroyed_row = next_r
                    else:
                        # Visual symmetry: right bolt still fires into the cleared cell
                        bolts.append((c, 3.0, r, fire_r, hit_l + TWIN_STAGGER, "twin", "bolt"))
                    t += TWIN_GAP

        else:
            # Normal single-shot blaster: 1 damage per shot, stepping down each shade
            for r in range(ROWS - 1, -1, -1):
                while hp[c][r] > 0:
                    fire = t
                    dist = SHIP_Y - (cell_xy(c, r)[1] + CELL)
                    hit = fire + dist / BULLET_SPEED
                    bolts.append((c, 0.0, r, fire, hit, "bullet", "bolt"))
                    last_col_hit = max(last_col_hit, record_hit(c, r, hit, dmg=1))
                    if hp[c][r] == 0:
                        last_destroyed_row = r
                    t += FIRE_GAP

        # Consume power-up charge after firing in an active column
        if active_powerup is not None:
            charges -= 1
            if charges <= 0:
                expire_t = max(t, last_col_hit + 0.08)
                active_powerup = None
                ship_colors.append((expire_t, "ship"))

        # Spawn a falling power-up from the last destroyed cell on a normal-shot column
        if (
            pending_drops > 0
            and not used_powerup
            and active_powerup is None
            and last_destroyed_row is not None
            and has_future_targets(c)
        ):
            pending_drops -= 1
            kind = next_powerup_kind()
            drop_t = last_col_hit + 0.04
            start_y = cell_xy(c, last_destroyed_row)[1]
            fall_dist = (SHIP_Y + 3) - start_y
            catch_t = drop_t + fall_dist / DROP_SPEED
            drops.append((c, last_destroyed_row, drop_t, catch_t, kind))
            active_powerup = kind
            charges = POWERUP_CHARGES[kind]
            ship_colors.append((catch_t, kind))
            t = max(t, catch_t + 0.12)
            last_event = max(last_event, catch_t + 0.35)

        stops.append((t, ship_x(c), SHIP_Y, 0, "linear"))

    # Return ship to default color before the victory drift
    t = max(t, last_event) + 0.3
    if active_powerup is not None:
        active_powerup = None
        ship_colors.append((t - 0.1, "ship"))

    # Sort each cell's hit list chronologically (defensive against splash overlap)
    for hits in cell_hits.values():
        hits.sort(key=lambda item: item[0])

    # Drift around the grid: bottom-right -> top-right -> top-left -> bottom-left.
    ease = "ease-in-out"
    x = ship_x(n_cols - 1)
    stops.append((t, x, SHIP_Y, 0, ease))
    t += (RIGHT_X - x) / DRIFT_SPEED
    stops.append((t, RIGHT_X, SHIP_Y, 0, ease))
    t += (SHIP_Y - TOP_Y) / DRIFT_SPEED
    stops.append((t, RIGHT_X, TOP_Y, 0, ease))
    t += TURN
    stops.append((t, RIGHT_X, TOP_Y, -90, ease))
    refill_start = t
    t += (RIGHT_X - LEFT_X) / DRIFT_SPEED
    refill_end = t
    stops.append((t, LEFT_X, TOP_Y, -90, ease))
    t += TURN
    stops.append((t, LEFT_X, TOP_Y, -180, ease))
    t += (SHIP_Y - TOP_Y) / DRIFT_SPEED
    stops.append((t, LEFT_X, SHIP_Y, -180, ease))
    t += TURN
    stops.append((t, LEFT_X, SHIP_Y, -360, "linear"))  # same as 0deg: seamless loop

    return {
        "stops": stops,
        "cell_hits": cell_hits,
        "bolts": bolts,
        "beams": beams,
        "explosions": explosions,
        "drops": drops,
        "ship_colors": ship_colors,
        "refill": (refill_start, refill_end),
        "total": t,
    }


def pct(t, total):
    return f"{100 * t / total:.3f}%"


def powerup_glyph(kind, glyph_color):
    if kind == "twin":
        return (
            f'<rect x="2.8" y="2.5" width="2" height="6" rx="0.5" fill="{glyph_color}"/>'
            f'<rect x="6.2" y="2.5" width="2" height="6" rx="0.5" fill="{glyph_color}"/>'
        )
    if kind == "beam":
        return (
            f'<polygon points="6.6,1.5 2.8,6.1 5.4,6.1 4.4,9.5 8.2,4.9 5.6,4.9" '
            f'fill="{glyph_color}"/>'
        )
    # bomb
    return (
        f'<polygon points="5.5,1.6 6.6,4.4 9.4,5.5 6.6,6.6 5.5,9.4 4.4,6.6 1.6,5.5 4.4,4.4" '
        f'fill="{glyph_color}"/>'
    )


def render(grid, theme, timeline=None):
    pal = PALETTES[theme]
    if timeline is None:
        timeline = plan(grid)

    stops = timeline["stops"]
    cell_hits = timeline["cell_hits"]
    bolts = timeline["bolts"]
    beams = timeline["beams"]
    explosions = timeline["explosions"]
    drops = timeline["drops"]
    ship_colors = timeline["ship_colors"]
    refill_start, refill_end = timeline["refill"]
    total = timeline["total"]

    css, body = [], []
    css.append(
        f"rect.c{{width:{CELL}px;height:{CELL}px;rx:2px}}"
        f".a{{animation-duration:{total:.2f}s;animation-iteration-count:infinite;"
        f"animation-timing-function:linear}}"
        f".fx{{transform-box:fill-box;transform-origin:center}}"
    )

    # Static and multi-hit animated cells
    for c, col in enumerate(grid):
        for r, level in enumerate(col):
            if level is None:
                continue
            x, y = cell_xy(c, r)
            orig_color = pal["cells"][level]
            hits = cell_hits.get((c, r))
            if not hits:
                body.append(f'<rect class="c" x="{x}" y="{y}" fill="{orig_color}"/>')
                continue

            name = f"h{c}_{r}"
            segments = []
            cur_color = orig_color
            hold_start = 0.0
            for idx, (ht, new_lvl) in enumerate(hits):
                next_ht = hits[idx + 1][0] if idx + 1 < len(hits) else refill_start
                avail = max(0.02, next_ht - ht)
                f_in = min(0.015, avail * 0.25)
                f_hold = min(FLASH, avail * 0.55)
                f_out = min(f_hold + 0.015, avail * 0.80)

                segments.append(f"{pct(hold_start, total)},{pct(ht, total)}{{fill:{cur_color}}}")
                segments.append(
                    f"{pct(ht + f_in, total)},{pct(ht + f_hold, total)}{{fill:{pal['flash']}}}"
                )
                cur_color = pal["cells"][new_lvl]
                hold_start = ht + f_out

            segments.append(f"{pct(hold_start, total)},{pct(refill_start, total)}{{fill:{cur_color}}}")
            segments.append(f"{pct(refill_end, total)},100%{{fill:{orig_color}}}")
            css.append(f"@keyframes {name}{{{''.join(segments)}}}.{name}{{animation-name:{name}}}")
            body.append(f'<rect class="c a {name}" x="{x}" y="{y}" fill="{orig_color}"/>')

    # Hyper beams (rendered over the grid, under explosions)
    for idx, (c, top_y, start_t, end_t) in enumerate(beams):
        name = f"bm{idx}"
        cx = PAD_X + c * PITCH + CELL / 2
        beam_h = (SHIP_Y - 2) - top_y
        css.append(
            f"@keyframes {name}{{0%,{pct(start_t, total)}{{opacity:0}}"
            f"{pct(start_t + 0.03, total)},{pct(end_t, total)}{{opacity:1}}"
            f"{pct(end_t + 0.06, total)},100%{{opacity:0}}}}"
            f".{name}{{animation-name:{name}}}"
        )
        body.append(
            f'<g class="a {name}" opacity="0">'
            f'<rect x="{cx - 3.5:.1f}" y="{top_y}" width="7" height="{beam_h:.1f}" rx="2" '
            f'fill="{pal["beam"]}" fill-opacity="0.45"/>'
            f'<rect x="{cx - 1.2:.1f}" y="{top_y}" width="2.4" height="{beam_h:.1f}" rx="1" '
            f'fill="{pal["beam_core"]}"/>'
            f"</g>"
        )

    # Bullets and plasma orbs
    nose_y = SHIP_Y - 6
    for idx, (c, x_off, r, fire, hit, color_key, style) in enumerate(bolts):
        name = f"b{idx}"
        cx = PAD_X + c * PITCH + CELL / 2 + x_off
        target_y = cell_xy(c, r)[1] + CELL - 6
        dy = target_y - nose_y
        css.append(
            f"@keyframes {name}{{0%,{pct(fire, total)}{{opacity:0;transform:translateY(0)}}"
            f"{pct(fire + 0.015, total)}{{opacity:1;transform:translateY(0)}}"
            f"{pct(hit, total)}{{opacity:1;transform:translateY({dy:.1f}px)}}"
            f"{pct(hit + 0.015, total)},100%{{opacity:0;transform:translateY({dy:.1f}px)}}}}"
            f".{name}{{animation-name:{name}}}"
        )
        if style == "orb":
            body.append(
                f'<circle class="a {name}" cx="{cx:.1f}" cy="{nose_y + 2}" r="3.2" '
                f'fill="{pal[color_key]}" opacity="0"/>'
            )
        else:
            body.append(
                f'<rect class="a {name}" x="{cx - 1:.1f}" y="{nose_y}" width="2" height="6" '
                f'rx="1" fill="{pal[color_key]}" opacity="0"/>'
            )

    # Plasma bomb shockwave rings
    for idx, (c, r, impact) in enumerate(explosions):
        name = f"ex{idx}"
        cx, cy = cell_xy(c, r)
        cx += CELL / 2
        cy += CELL / 2
        css.append(
            f"@keyframes {name}{{0%,{pct(impact, total)}{{opacity:0;transform:scale(0.35)}}"
            f"{pct(impact + 0.03, total)}{{opacity:0.95;transform:scale(0.85)}}"
            f"{pct(impact + 0.36, total)}{{opacity:0;transform:scale(2.4)}}"
            f"{pct(impact + 0.38, total)},100%{{opacity:0;transform:scale(0.35)}}}}"
            f".{name}{{animation-name:{name}}}"
        )
        body.append(
            f'<circle class="a fx {name}" cx="{cx:.1f}" cy="{cy:.1f}" r="10" '
            f'fill="{pal["bomb"]}" fill-opacity="0.22" stroke="{pal["bomb_ring"]}" '
            f'stroke-width="2" opacity="0"/>'
        )

    # Falling power-up capsules and catch rings
    for idx, (c, r, drop_t, catch_t, kind) in enumerate(drops):
        name = f"pu{idx}"
        px, py = cell_xy(c, r)
        dy = (SHIP_Y + 3) - py
        css.append(
            f"@keyframes {name}{{0%,{pct(drop_t, total)}{{opacity:0;transform:translateY(0)}}"
            f"{pct(drop_t + 0.03, total)}{{opacity:1;transform:translateY(0)}}"
            f"{pct(catch_t, total)}{{opacity:1;transform:translateY({dy:.1f}px)}}"
            f"{pct(catch_t + 0.03, total)},100%{{opacity:0;transform:translateY({dy:.1f}px)}}}}"
            f".{name}{{animation-name:{name}}}"
        )
        body.append(
            f'<g transform="translate({px},{py})">'
            f'<g class="a {name}" opacity="0">'
            f'<rect width="{CELL}" height="{CELL}" rx="3" fill="{pal[kind]}"/>'
            f'{powerup_glyph(kind, pal["pickup_glyph"])}'
            f"</g></g>"
        )

        # Pickup ring around the ship when caught
        ring_name = f"pk{idx}"
        rcx = PAD_X + c * PITCH + CELL / 2
        rcy = SHIP_Y + SHIP_H / 2
        css.append(
            f"@keyframes {ring_name}{{0%,{pct(catch_t, total)}{{opacity:0;transform:scale(0.5)}}"
            f"{pct(catch_t + 0.03, total)}{{opacity:0.95;transform:scale(0.9)}}"
            f"{pct(catch_t + 0.34, total)}{{opacity:0;transform:scale(2.3)}}"
            f"{pct(catch_t + 0.36, total)},100%{{opacity:0;transform:scale(0.5)}}}}"
            f".{ring_name}{{animation-name:{ring_name}}}"
        )
        body.append(
            f'<circle class="a fx {ring_name}" cx="{rcx:.1f}" cy="{rcy:.1f}" r="9" '
            f'fill="none" stroke="{pal[kind]}" stroke-width="2" opacity="0"/>'
        )

    # Ship color keyframes (tints ship to active power-up color)
    if len(ship_colors) > 1:
        color_frames = []
        for idx, (ct, ckey) in enumerate(ship_colors):
            next_ct = ship_colors[idx + 1][0] if idx + 1 < len(ship_colors) else total
            if idx == 0:
                color_frames.append(f"0%,{pct(next_ct, total)}{{fill:{pal[ckey]}}}")
            else:
                color_frames.append(
                    f"{pct(ct + 0.02, total)},{pct(next_ct, total)}{{fill:{pal[ckey]}}}"
                )
        css.append(f"@keyframes shipcolor{{{''.join(color_frames)}}}.shipcolor{{animation-name:shipcolor}}")
        ship_color_cls = "a shipcolor"
    else:
        ship_color_cls = ""

    # Ship path: hold, sweep, drift around the grid back to the start
    frames = [
        f"{pct(t, total)}{{transform:translate({x:.1f}px,{y:.1f}px) rotate({a}deg);"
        f"animation-timing-function:{e}}}"
        for t, x, y, a, e in stops
    ]
    css.append(
        "@keyframes ship{" + "".join(frames) + "}"
        ".ship{animation-name:ship;transform-box:fill-box;transform-origin:center}"
    )
    pixels = "".join(
        f'<rect x="{i * PX}" y="{j * PX}" width="{PX}" height="{PX}"/>'
        for j, row in enumerate(SHIP)
        for i, ch in enumerate(row)
        if ch == "#"
    )
    body.append(
        f'<g class="a ship" transform="translate({LEFT_X} {SHIP_Y})">'
        f'<g class="{ship_color_cls}" fill="{pal["ship"]}">{pixels}</g></g>'
    )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}">'
        f"<style>{''.join(css)}</style>"
        f"{''.join(body)}</svg>\n"
    )


def main():
    grid = fetch_grid()
    seed = os.environ.get("POWERUP_SEED")
    rng = random.Random(int(seed)) if seed is not None else random.Random()
    timeline = plan(grid, rng)

    os.makedirs(OUT_DIR, exist_ok=True)
    for theme, filename in (("light", "space-invaders.svg"), ("dark", "space-invaders-dark.svg")):
        path = os.path.join(OUT_DIR, filename)
        with open(path, "w", encoding="utf-8") as f:
            f.write(render(grid, theme, timeline))
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
