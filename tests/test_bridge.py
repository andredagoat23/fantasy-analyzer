"""Regression tests for bridge.py — the browser-bridge pick resolver.

Plain asserts, no pytest dependency (keeps requirements.txt = streamlit + pandas + requests).
Run:  .venv/bin/python tests/test_bridge.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bridge

# A tiny stand-in board: normalized name -> canonical name (mirrors what draft.py builds).
BY_NAME = {
    "bijan robinson": "Bijan Robinson",
    "jahmyr gibbs": "Jahmyr Gibbs",
    "puka nacua": "Puka Nacua",
    "chase brown": "Chase Brown",
    "christian mccaffrey": "Christian McCaffrey",
}

passed = 0


def check(label, cond):
    global passed
    assert cond, f"FAIL: {label}"
    passed += 1
    print(f"  ok  {label}")


# ---- _pick_no ----
check("_pick_no accepts a positive int", bridge._pick_no({"pick": 7}) == 7)
check("_pick_no rejects zero", bridge._pick_no({"pick": 0}) is None)
check("_pick_no rejects missing", bridge._pick_no({}) is None)
check("_pick_no rejects bool True (int subclass)", bridge._pick_no({"pick": True}) is None)
check("_pick_no rejects non-int", bridge._pick_no({"pick": "3"}) is None)

# ---- resolve: junk filtering ----
junk = [
    {"player": "RankPLAYERNo players in queue", "team": ""},          # blob, no pick# -> ignored
    {"player": "PickPlayerTeam...Bijan Robinson...", "team": "ATL"},  # blob, no pick# -> ignored
    {"pick": 1, "player": "Bijan Robinson", "team": "Team 7"},        # real
]
drafted, mine, teams, total = bridge.resolve(junk, BY_NAME)
check("junk blobs excluded from drafted", drafted == {"Bijan Robinson"})
check("junk blobs don't inflate total", total == 1)
check("junk teams (NFL abbrevs) not in dropdown", teams == ["Team 7"])

# ---- resolve: mine by pick number (any draft order) ----
picks = [
    {"pick": 1, "player": "Bijan Robinson", "team": "Landon's Optimum Team"},
    {"pick": 5, "player": "Puka Nacua", "team": "Whoever"},
    {"pick": 20, "player": "Chase Brown", "team": "Someone Else"},
    {"pick": 7, "player": "Christian McCaffrey", "team": "Not Me"},
]
drafted, mine, teams, total = bridge.resolve(picks, BY_NAME)
check("total tracks the max pick number", total == 20)

# ---- resolve: mine by owner name ONLY (never by seat/pick-number) ----
drafted, mine, teams, total = bridge.resolve(picks, BY_NAME, my_team="Landon's Optimum Team")
check("mine-by-owner flags exactly my team's picks", mine == {"Bijan Robinson"})
check("no team selected -> empty roster, never guessed",
      bridge.resolve(picks, BY_NAME, my_team=None)[1] == set())
# a pick that lands on a 'seat' number but belongs to another owner must NEVER be mine
seat_bait = [{"pick": 5, "player": "Puka Nacua", "team": "Some Other Team"}]
check("pick at a seat number but another owner is NOT mine",
      bridge.resolve(seat_bait, BY_NAME, my_team="Me")[1] == set())

# ---- resolve: mine by explicit flag ----
flagged = [{"pick": 3, "player": "Jahmyr Gibbs", "team": "X", "mine": True}]
drafted, mine, teams, total = bridge.resolve(flagged, BY_NAME)
check("mine-by-flag honored", mine == {"Jahmyr Gibbs"})

# ---- resolve: D/ST (real pick, valid #, not on board) still counts ----
dst = [
    {"pick": 5, "player": "Puka Nacua", "team": "Me"},
    {"pick": 6, "player": "49ers D/ST", "team": "Them"},   # not on board
]
drafted, mine, teams, total = bridge.resolve(dst, BY_NAME)
check("D/ST not added to board-drafted set", drafted == {"Puka Nacua"})
check("D/ST still counts toward total via its pick #", total == 6)

# ---- my_dst: defenses aren't on the board, so they're detected by owner + name ----
dst_picks = [{"pick": 5, "player": "Puka Nacua", "team": "Me"},
             {"pick": 130, "player": "Broncos D/ST", "team": "Me"},
             {"pick": 131, "player": "Bills D/ST", "team": "Other"}]
check("my_dst finds my defense", bridge.my_dst(dst_picks, "Me") == "Broncos D/ST")
check("my_dst ignores another team's defense", bridge.my_dst(dst_picks, "Nobody") is None)
check("my_dst None when I have no defense", bridge.my_dst([{"pick": 5, "player": "Puka Nacua", "team": "Me"}], "Me") is None)
check("my_dst honors the mine flag", bridge.my_dst([{"pick": 9, "player": "49ers D/ST", "mine": True}], None) == "49ers D/ST")

# ---- resolve: empty ----
drafted, mine, teams, total = bridge.resolve([], BY_NAME)
check("empty picks -> empty everything", (drafted, mine, teams, total) == (set(), set(), [], 0))

# ---- resolve: gap in pick numbers -> total is the max, not the count ----
drafted, mine, teams, total = bridge.resolve(
    [{"pick": 1, "player": "Bijan Robinson", "team": "A"},
     {"pick": 24, "player": "Jahmyr Gibbs", "team": "B"}], BY_NAME)
check("total = max pick# even with gaps (round survives a missing row)", total == 24)

# ---- fetch: shape tolerance (mock the network) ----
_orig_get = bridge.requests.get


class _Resp:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self._data


def _fetch_with(payload):
    bridge.requests.get = lambda *a, **k: _Resp(payload)
    try:
        return bridge.fetch("http://x")
    finally:
        bridge.requests.get = _orig_get


out = _fetch_with({"meta": {"teams": 12}, "picks": [{"pick": 1, "player": "x"}]})
check("fetch reads new {meta,picks} shape", out["meta"] == {"teams": 12} and len(out["picks"]) == 1)
out = _fetch_with({"picks": [{"pick": 1, "player": "x"}]})
check("fetch tolerates old {picks} shape (empty meta)", out["meta"] == {} and len(out["picks"]) == 1)
out = _fetch_with([{"pick": 1, "player": "x"}])
check("fetch tolerates a bare list", out["meta"] == {} and len(out["picks"]) == 1)
out = _fetch_with(None)
check("fetch tolerates null/empty mailbox", out == {"picks": [], "meta": {}})
out = _fetch_with({"picks": "not-a-list", "meta": "not-a-dict"})
check("fetch guards against wrong-typed fields", out == {"picks": [], "meta": {}})

# ---- meta_updates: LATCH ON SUCCESS, NOT ON ATTEMPT (L58) ----
# The exact draft-day regression. The userscript posts a teams-only meta the moment it reads the
# league size, while ESPN's API is still resolving the seat; the real meta lands seconds later.
# Latching on the first one left the roster empty and the seat at the setup default, unrecoverable
# from the UI. cur_teams/cur_slot below are the setup-page defaults the app boots with.
partial = {"teams": 12, "myTeam": ""}
u, latch = bridge.meta_updates(partial, cur_teams=12, cur_slot=12, latched=False)
check("partial meta emits no change when teams already match", u == {})
check("partial meta does NOT latch — it carries no seat", latch is False)

real = {"teams": 12, "slot": 11, "myTeam": "Like a good Naber Malik is gone"}
u, latch = bridge.meta_updates(real, cur_teams=12, cur_slot=12, latched=latch)
check("the real seat still gets applied after a partial meta", u == {"slot": 11})
check("meta latches once the seat actually arrives", latch is True)

# Once latched, manual tweaks must stick — the original reason the latch exists at all.
u, latch2 = bridge.meta_updates({"teams": 12, "slot": 11}, cur_teams=12, cur_slot=7, latched=True)
check("a latched app ignores further shape (manual slot sticks)", u == {} and latch2 is True)

# Idempotence — re-polling an already-applied meta must not keep firing reruns every 4s.
u, _ = bridge.meta_updates(real, cur_teams=12, cur_slot=11, latched=False)
check("no update when the values already match (no rerun storm)", u == {})

u, latch = bridge.meta_updates({"teams": 10, "slot": 3}, cur_teams=12, cur_slot=12, latched=False)
check("a complete meta applies both teams and slot", u == {"teams": 10, "slot": 3})
check("a complete meta latches immediately", latch is True)

u, latch = bridge.meta_updates({}, cur_teams=12, cur_slot=12, latched=False)
check("empty meta changes nothing and does not latch", u == {} and latch is False)
u, latch = bridge.meta_updates(None, cur_teams=12, cur_slot=12, latched=False)
check("null meta (empty mailbox) changes nothing and does not latch", u == {} and latch is False)
u, latch = bridge.meta_updates({"teams": 12, "slot": 0}, cur_teams=12, cur_slot=12, latched=False)
check("slot 0 is not a seat — does not latch", latch is False)


# ---- classify / is_transient: the mailbox must never fail silently -------------------------------
# A green "live · 0 picks received" light against a dead mailbox hid a month-long outage. These pin
# the two things that matter: a 401 is permanent and says WHY, a network blip stays transient.
import requests


def _exc(status):
    """A requests HTTPError carrying a response with this status, as raise_for_status() raises it."""
    r = requests.Response()
    r.status_code = status
    return requests.HTTPError(f"{status}", response=r)


check("401 classifies as denied", bridge.classify(_exc(401))[0] == "denied")
check("403 classifies as denied", bridge.classify(_exc(403))[0] == "denied")
check("denied message names the Firebase rules fix", "Rules" in bridge.classify(_exc(401))[1])
check("404 classifies as missing", bridge.classify(_exc(404))[0] == "missing")
check("missing message points at the secrets url", "secrets" in bridge.classify(_exc(404))[1])
check("500 classifies as http", bridge.classify(_exc(500))[0] == "http")
check("http message carries the status code", "500" in bridge.classify(_exc(500))[1])
check("connection error classifies as offline",
      bridge.classify(requests.ConnectionError("boom"))[0] == "offline")
check("timeout classifies as offline", bridge.classify(requests.Timeout("slow"))[0] == "offline")
check("bare JSON error classifies as bad_data", bridge.classify(ValueError("nope"))[0] == "bad_data")
check("a 2xx response on the exception is NOT read as an HTTP error",
      bridge.classify(_exc(200))[0] != "http")
check("every kind returns a non-empty message",
      all(bridge.classify(e)[1].strip() for e in (_exc(401), _exc(404), _exc(500),
                                                  requests.ConnectionError("x"), ValueError("y"))))
check("only offline is transient", bridge.is_transient("offline") is True)
check("denied is NOT transient — retrying cannot fix rules", bridge.is_transient("denied") is False)
check("missing is NOT transient", bridge.is_transient("missing") is False)
check("bad_data is NOT transient", bridge.is_transient("bad_data") is False)

print(f"\n{passed} checks passed ✅")
