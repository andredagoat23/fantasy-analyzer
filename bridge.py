"""Browser-bridge live sync.

A small browser userscript running on the draft site (ESPN/Sleeper/Yahoo — any of them)
writes each pick into a Firebase Realtime Database "mailbox". This module reads that
mailbox and resolves every pick to one of our board players by normalized name. Because
the picks come from the browser (not a site API), it works live on ANY draft site.

Mailbox shape at  <db_url>/draft.json :
    {"meta":  {"teams": 12, "slot": 5, "myTeam": "Team A", "myPicks": [5, 20, 29, ...]},
     "picks": [{"pick": 1, "player": "Bijan Robinson", "team": "Team A", "mine": false}, ...]}

Each pick: player + team names exactly as shown on the draft site, plus its overall pick number;
optional `mine` flag the userscript sets on your own picks. `meta` (optional) carries the league
shape the userscript read from ESPN's API — team count, your seat, and your exact pick numbers for
whatever draft order the league uses. app.py owns the URL (st.secrets); this is pure I/O.
"""
import os
from collections import Counter

import requests

from utils import normalize_name


def db_url():
    """Firebase mailbox URL: FA_BRIDGE_URL env (dev) first, else [bridge] url in secrets. None = off."""
    url = os.environ.get("FA_BRIDGE_URL")
    if not url:
        try:
            import streamlit as st
            url = st.secrets.get("bridge", {}).get("url")
        except Exception:
            url = None
    return url.rstrip("/") if url else None


def fetch(url):
    """Read the mailbox once. Returns {"picks": [pick dicts], "meta": {league shape}}.

    Tolerates the old picks-only shapes (a bare list, or {"picks": [...]}) — those just come back
    with an empty meta, so an older userscript keeps working.
    """
    r = requests.get(f"{url}/draft.json", timeout=4)
    r.raise_for_status()
    data = r.json() or {}
    if isinstance(data, list):                  # bare list of picks
        picks, meta = data, {}
    else:
        picks = data.get("picks") or []
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    return {"picks": [p for p in picks if isinstance(p, dict)], "meta": meta}


def fetch_raw(url):
    """Back-compat: just the list of raw pick dicts."""
    return fetch(url)["picks"]


def classify(exc):
    """Turn a fetch() failure into (kind, human message). Pure, so it can be unit-tested.

    WHY THIS EXISTS: poll_bridge() used to swallow every exception and return, so the draft page
    kept showing a green "live · 0 picks received" light while the mailbox was completely dead.
    That is the worst possible failure on draft day — it looks connected. The mailbox 401'd for a
    month before anyone noticed (Firebase test-mode rules expire ~30 days after the database is
    created, and nothing surfaced it).

    A 401/403 is NEVER transient: the Firebase rules deny access and no amount of retrying fixes it.
    A connection error usually IS transient, so the caller can stay quiet for a tick before shouting.
    """
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int) and status >= 400:
        if status in (401, 403):
            return "denied", ("the mailbox refused us (permission denied). The Firebase rules have "
                              "expired or deny access — set .read/.write to true in the Realtime "
                              "Database Rules tab, then Publish.")
        if status == 404:
            return "missing", "the mailbox doesn't exist (404) — check the [bridge] url in secrets."
        return "http", f"the mailbox returned HTTP {status}."
    if isinstance(exc, ValueError):        # includes JSON decode errors (status was fine)
        return "bad_data", "the mailbox returned something that isn't valid JSON."
    return "offline", "can't reach the mailbox right now (network) — still retrying."


def is_transient(kind):
    """True when a failure is worth retrying quietly instead of alarming mid-draft."""
    return kind == "offline"


def meta_updates(meta, cur_teams=None, cur_slot=None, latched=False):
    """What a mailbox `meta` should change about the league shape, and whether to stop listening.

    LATCH ON SUCCESS, NOT ON ATTEMPT (L58). The userscript posts a PARTIAL meta — teams only,
    e.g. {"teams": 12, "myTeam": ""} — as soon as it reads the league size, before ESPN's API
    resolves the seat and team name. The app used to apply that and immediately stop listening,
    which froze it with no team (resolve() then returns an EMPTY roster by design) and the seat
    left at the setup-page default, so every pick number, VONA and wheel band was computed for
    a seat the user wasn't in. No control in the UI could un-stick the seat.

    Returns (updates, latch_now):
      updates    {"teams": n} / {"slot": n}, ONLY for values that differ from what's applied.
                 Filtering to real changes is what keeps the caller from firing a rerun every
                 poll when a meta never resolves a slot (a rerun storm mid-draft).
      latch_now  True once meta actually carries a seat — that's the success condition.
    """
    if latched or not meta:
        return {}, bool(latched)
    updates = {}
    teams, slot = meta.get("teams"), meta.get("slot")
    if teams and int(teams) != int(cur_teams or 0):
        updates["teams"] = int(teams)
    if slot and int(slot) != int(cur_slot or 0):
        updates["slot"] = int(slot)
    return updates, bool(slot)


def _pick_no(p):
    """The overall pick number if this row carries a valid one (v0.2.0 stamps it on every row),
    else None. bool is excluded because it's an int subclass in Python."""
    n = p.get("pick")
    return n if isinstance(n, int) and not isinstance(n, bool) and n >= 1 else None


def my_dst(raw_picks, my_team=None):
    """The D/ST you drafted (its name), if any — detected by owner + a D/ST-looking name. Defenses
    aren't in value_board.csv, so they never enter `mine` via resolve(); this is the only way the
    app/advisor learns you have one. Returns None if you haven't drafted a D/ST."""
    for p in raw_picks:
        name = str(p.get("player", ""))
        mine = p.get("mine") or (my_team and p.get("team") == my_team)
        if mine and ("D/ST" in name.upper() or name.upper().endswith(" DST") or "DEFENSE" in name.upper()):
            return name
    return None


def drafted_dsts(raw_picks):
    """Every D/ST already drafted by ANY team — their pick names. Defenses aren't on our board, so this
    is how the advisor learns which are gone and stops recommending a taken one (L36)."""
    out = set()
    for p in raw_picks:
        name = str(p.get("player", ""))
        u = name.upper()
        if "D/ST" in u or u.endswith(" DST") or "DEFENSE" in u:
            out.add(name)
    return out


def resolve(raw_picks, by_name, my_team=None):
    """Raw browser picks -> (drafted set, mine set, sorted team names seen, total pick count).

    Player is matched to our board by normalized name. A pick lands in `mine` ONLY if it is
    definitively yours: the userscript flagged it (`mine: true`), or its fantasy owner equals your
    team (`my_team` — auto-detected from ESPN, or the team you picked in the dropdown). This is
    ground truth from the draft site's own data, so it never claims another team's pick.

    (An earlier version also flagged `mine` by seat/pick-number math; that mis-fired whenever the
    seat was even slightly off and grabbed OTHER teams' picks onto your roster — removed.)

    Only REAL picks count: a row must either resolve to a board player OR carry a valid pick
    number (the latter keeps D/ST picks — which aren't on our board — in the on-the-clock count,
    same rule as the ESPN sync). Junk rows (a stale/mis-scrape blob that matches no player and has
    no pick number) are ignored, so they can't inflate the count or mislead the advisor.
    """
    drafted, mine, teams = set(), set(), set()
    counted = 0
    for p in raw_picks:
        name = by_name.get(normalize_name(p.get("player", "")))
        if not name and _pick_no(p) is None:
            continue                      # junk row — not a real pick
        team = p.get("team")
        if team:
            teams.add(team)
        if name:
            drafted.add(name)
            if p.get("mine") or (my_team and team == my_team):
                mine.add(name)
        counted += 1
    # "How far along" prefers ESPN's own pick numbering — exact even if a row is briefly missing
    # from the grid — and falls back to the count of real picks for sites without pick numbers.
    max_pick = max((_pick_no(p) or 0 for p in raw_picks), default=0)
    return drafted, mine, sorted(teams), max(counted, max_pick)


# ---- Opponent-aware helpers (used by the advisor's effective-horizon survival read) -------------
# These are PURE (picks in, structures out) and additive — resolve() above is untouched. Seat math
# here is used ONLY to predict WHICH team picks next; it never assigns a player to anyone's roster
# (that stays owner-name ground truth, per the seat-math misfire lesson).

def seat_of(overall, teams):
    """The snake seat (1..teams) that makes a given overall pick number, standard snake order.
    Round 1 goes 1..teams, round 2 reverses, etc. Mirrors the my_picks formula in draft.py."""
    if not teams or teams < 1 or overall is None or overall < 1:
        return None
    rnd, idx = divmod(overall - 1, teams)      # 0-based round, 0-based position within it
    return idx + 1 if rnd % 2 == 0 else teams - idx


def seat_owners(raw_picks, teams):
    """Map each snake seat -> the fantasy-team name that owns it, by MAJORITY VOTE over the picks
    we've actually seen that seat make (seat = seat_of(pick_no)). Evidence only: a seat with no
    observed pick, or a genuine tie between two team names, is omitted so the caller treats it as
    unknown and falls back to the plain ADP horizon there. This self-protects against a non-standard
    draft order — if seat math disagreed with the site's own team labels, the seat just goes unknown."""
    tally = {}
    for p in raw_picks:
        n, team = _pick_no(p), p.get("team")
        if n is None or not team:
            continue
        seat = seat_of(n, teams)
        if seat is None:
            continue
        tally.setdefault(seat, Counter())[team] += 1
    owners = {}
    for seat, c in tally.items():
        top = c.most_common(2)
        if len(top) == 1 or top[0][1] > top[1][1]:   # a clear plurality winner
            owners[seat] = top[0][0]
    return owners


def rosters(raw_picks, name_to_pos):
    """Position counts per fantasy team from the picks so far: {team_name: {pos: count}}. Player ->
    position via name_to_pos (normalized-name -> board position); a D/ST-looking name counts as
    'DST'. Owner is the pick's `team` field (draft-site ground truth). Unresolved names (not on our
    board / no position) are skipped — they can't affect the QB/TE-fill gates the advisor reads."""
    out = {}
    for p in raw_picks:
        team = p.get("team")
        if not team:
            continue
        name = str(p.get("player", ""))
        up = name.upper()
        if "D/ST" in up or up.endswith(" DST") or "DEFENSE" in up:
            pos = "DST"
        else:
            pos = name_to_pos.get(normalize_name(name))
        if not pos:
            continue
        room = out.setdefault(team, {})
        room[pos] = room.get(pos, 0) + 1
    return out
