import os
import re
import json

import pandas as pd
import streamlit as st

import advisor
import auth
import bridge
import cohort_pull
import config_store
import sleeper_sync
from utils import injury_severity, normalize_name

try:
    import espn_sync
    ESPN_OK = True
except Exception:              # espn-api not installed -> live sync simply unavailable
    ESPN_OK = False

POSITIONS = ["QB", "RB", "WR", "TE", "K"]
STARTER_CAP = {"QB": 1, "RB": 2, "WR": 2, "TE": 1, "K": 1}
FLEX_OK = {"RB", "WR", "TE"}
ROSTER_SLOTS = [("QB", "QB"), ("RB", "RB"), ("RB", "RB"), ("WR", "WR"), ("WR", "WR"),
                ("TE", "TE"), ("FLEX", "FLEX"), ("D/ST", "D/ST"), ("K", "K")]

RANK_OPTIONS = {"ADP": "adp_rank", "Everything": "rank_composite",
                "Value + experts": "rank_ecr", "Value": "overall_rank"}
# Risk-appetite dial (Everything tab): fades risky players by their bust probability (p_bust,
# which blends injury + boom/bust volatility). aversion 0 = rank purely on talent/value.
RISK_PEN = 80
RISK_LEVELS = ["Full send", "Aggressive", "Balanced", "Cautious", "Safe"]
RISK_AVERSION = {"Full send": 0.0, "Aggressive": 0.25, "Balanced": 0.5, "Cautious": 0.75, "Safe": 1.0}
RISK_DESC = {
    "Full send": "Ignore all risk — rank purely on talent and value (no injury or bust penalty).",
    "Aggressive": "Barely fade risk — lean into upside and boom/bust ceilings.",
    "Balanced": "Modest fade for injury-prone and boom/bust players.",
    "Cautious": "Fade risky players noticeably — favor safer floors.",
    "Safe": "Prioritize durable, high-floor players — fade all injury and boom/bust risk hard.",
}
BASE_COLS = ["full_name", "pos_label", "injury_status", "vona", "vols", "adp_rank", "ecr_rank",
             "value_gap", "market", "risk_tier", "xppg", "regression",
             "floor", "ceiling", "p_startable"]

COLUMN_CONFIG = {
    "Mine":      st.column_config.CheckboxColumn("Mine", width="small", help="My pick"),
    "Drafted":   st.column_config.CheckboxColumn("Drafted", width="small", help="Drafted by anyone"),
    "full_name": st.column_config.TextColumn("Player", width="medium"),
    "pos_label": st.column_config.TextColumn("Pos", width="small"),
    "vona":      st.column_config.NumberColumn("VONA", format="%.0f", width="small",
                                               help="Value Over Next Available — points you'd LOSE by "
                                                    "waiting on this player's position until your next "
                                                    "pick (his VOLS minus the best same-position player "
                                                    "ADP says could still be there). Sort by it to see "
                                                    "where the value cliffs are right now."),
    "vols":      st.column_config.NumberColumn("VOLS", format="%.1f"),
    "adp_rank":  st.column_config.NumberColumn("ADP", format="%.1f",
                                               help="ESPN average draft position (live)."),
    "ecr_rank":  st.column_config.NumberColumn("ECR", format="%.0f"),
    "value_gap": st.column_config.NumberColumn("Gap", format="%d"),
    "market":    st.column_config.TextColumn("Market", width="small"),
    "risk_tier": st.column_config.TextColumn("Risk", width="small"),
    "xppg":      st.column_config.NumberColumn("xPPG", format="%.1f",
                                               help="Expected fantasy PPG from 2024-25 opportunity"),
    "regression": st.column_config.TextColumn("Trend", width="small",
                                              help="Actual vs opportunity scoring (position-relative). "
                                                   "🔴 TD-lucky = regression risk · 🟢 Buy-low = efficient/unlucky"),
    "floor":     st.column_config.NumberColumn("Floor", format="%.0f"),
    "ceiling":   st.column_config.NumberColumn("Ceiling", format="%.0f"),
    "p_startable": st.column_config.ProgressColumn("P(start)", format="percent", min_value=0, max_value=1),
    "injury_status": st.column_config.TextColumn("Inj", width="small",
                                                 help="Live Sleeper injury status. The board has NO "
                                                      "health input, so this is a fact it can't see. "
                                                      "NOT a gate — a PUP player can still be value "
                                                      "at a discount."),
}

RISK_BG = {"Safe": "rgba(46,160,67,.20)", "Boom/Bust": "rgba(210,153,34,.20)",
           "Injury Risk": "rgba(229,83,75,.22)"}


@st.cache_data
def load_board(mtime, cohort_mtime):   # both mtime args bust the cache when their CSV is regenerated
    board = pd.read_csv("value_board.csv", dtype={"player_id": str})
    board["position"] = board["pos_label"].str.replace(r"\d+$", "", regex=True)
    # team_role (depth-chart slot, e.g. BUF WR1) + no-team FA flag are now produced by value_board.py.
    # Derive here only as a FALLBACK for an older board CSV that predates those columns.
    has_team = board["team"].notna() & ~board["team"].astype(str).str.upper().isin(["FA", "NAN", ""])
    if "team_role" not in board.columns:
        board["team_role"] = ""
        for (_, pos), grp in board[has_team].groupby(["team", "position"], sort=False):
            rank = grp["total_points"].rank(ascending=False, method="first").astype(int)
            board.loc[grp.index, "team_role"] = pos + rank.astype(str)
    if "no_team" not in board.columns:
        board["no_team"] = ~has_team
    # L34: cross-position target-competition gate for the WR alpha role bump. A nominal "team WR1" by
    # projection is only a LOCKED-TARGET alpha if no same-team RB/TE out-targets him — a receiving RB or
    # target-hog TE eats the looks first (Mike Evans on SF behind CMC + Kittle). role_alpha_ok = his
    # target share >= the top same-team RB/TE share; the advisor gates the WR alpha nudge + tag on it.
    # best-DEMONSTRATED target share (max of 2024/25) so a WR's down/injury year (Nabers) doesn't wrongly
    # strip his alpha; a mover's stale peak still fails when the new team's RB/TE out-targets even that
    # (Evans's 0.195 TB peak < CMC's 0.235). target_share_2024 isn't on the board -> pull from players_final.
    ts25 = board["target_share_2025"].fillna(0.0) if "target_share_2025" in board.columns else pd.Series(0.0, index=board.index)
    ts_demo = ts25
    try:
        _pf = pd.read_csv("players_final.csv", usecols=["full_name", "target_share_2024"]).drop_duplicates("full_name")
        ts24 = board["full_name"].map(_pf.set_index("full_name")["target_share_2024"]).fillna(0.0)
        ts_demo = pd.concat([ts25, ts24], axis=1).max(axis=1)
    except Exception:
        pass
    rbte_top = ts_demo.where(board["position"].isin(["RB", "TE"])).groupby(board["team"]).transform("max")
    # strip a WR's alpha only when an RB/TE out-targets even his BEST year by >3% (a receiving RB / target
    # TE genuinely eats the looks — Evans behind CMC); the margin protects co-alphas (Drake London + Pitts).
    board["role_alpha_ok"] = ts_demo >= (rbte_top.fillna(0.0) - 0.03)
    return cohort_pull.apply_pull(board)


def style_board(df):
    css = pd.DataFrame("", index=df.index, columns=df.columns)
    if "vona" in df:   # tint the biggest VONA cells green so the value cliffs pop as you scan
        v = df["vona"].fillna(0)
        thresh = v.quantile(0.75) if len(v) else 0
        css.loc[v >= max(thresh, 1), "vona"] = "background-color: rgba(46,160,67,.22)"
    if "value_gap" in df:
        css.loc[df["value_gap"] > 0, "value_gap"] = "background-color: rgba(46,160,67,.22)"
        css.loc[df["value_gap"] < 0, "value_gap"] = "background-color: rgba(229,83,75,.22)"
    if "risk_tier" in df:
        for tier, bg in RISK_BG.items():
            css.loc[df["risk_tier"] == tier, "risk_tier"] = f"background-color: {bg}"
    if "market" in df:
        css.loc[df["market"].str.contains("VALUE"), "market"] = "background-color: rgba(226,114,91,.25)"
        css.loc[df["market"].str.contains("REACH"), "market"] = "background-color: rgba(76,143,212,.25)"
    return css


@st.cache_data(ttl=900, show_spinner=False)
def injury_map():
    """{normalized_name: (status, note)} from Sleeper's public player feed.

    Kept OUT of load_board on purpose: that cache is keyed on file mtime, so folding injuries into
    it would pin them until the next board regen. This has its own 15-minute TTL (~4 fetches across
    a 2-hour draft) and FAILS OPEN — any network trouble returns {} and the app behaves exactly as
    it did before. The board itself has no health input, so these flags are facts it can't know.
    """
    try:
        import requests
        sl = requests.get("https://api.sleeper.app/v1/players/nfl", timeout=10).json()
    except Exception:
        return {}
    out = {}
    for p in sl.values():
        nm, status = p.get("full_name"), (p.get("injury_status") or "").strip()
        if nm and status:
            out[normalize_name(nm)] = (status, p.get("injury_notes") or "")
    return out


_cohort_mt = os.path.getmtime("cohort_data.csv") if os.path.exists("cohort_data.csv") else 0
board = load_board(os.path.getmtime("value_board.csv"), _cohort_mt)
# Attach live health flags. NOT a gate — a player on PUP can still be real value at a discount
# (user's call, Jul 27), so this only labels. Joined after load_board so the mtime cache stays clean.
_inj = injury_map()
if _inj:
    _st = board["full_name"].map(lambda n: _inj.get(normalize_name(n), ("", ""))[0])
    _nt = board["full_name"].map(lambda n: _inj.get(normalize_name(n), ("", ""))[1])
    board["injury_status"] = _st
    board["injury_note"] = _nt
    board["injury_sev"] = [injury_severity(s, n) for s, n in zip(_st, _nt)]

# Auto-play the fanfare once every time the draft page is OPENED (via the "Enter the draft"
# button or the top nav) — never on in-page reruns. The audio player is hidden via CSS in app.py,
# so it just autoplays. Drop your own assets/draft_theme.mp3 to override the built-in jingle.
# Fanfare: autoplays when you open the draft page (player hidden via CSS in app.py). Streamlit
# preserves the element across reruns, so it plays through once and never restarts mid-draft.
# Drop your own assets/draft_theme.mp3 to override the built-in jingle.
_theme = "assets/draft_theme.mp3" if os.path.exists("assets/draft_theme.mp3") else "assets/draft_theme.wav"
st.audio(_theme, autoplay=True)

# core columns shown in compact (phone / split-screen) mode — fits a narrow screen
CORE_COLS = ["full_name", "pos_label", "vona", "vols", "adp_rank", "market"]


@st.cache_resource
def get_advisor_client(api_key):   # cached so we reuse one Anthropic client
    return advisor.get_client(api_key)


@st.cache_resource
def prelook_pool():
    """One background worker for the advisor PRE-READ (speculative precompute). cache_resource so
    Streamlit's top-to-bottom reruns reuse ONE thread pool instead of leaking one per rerun. The
    thread only makes the API call and returns text — it never touches st.* (not thread-safe)."""
    from concurrent.futures import ThreadPoolExecutor
    return ThreadPoolExecutor(max_workers=1)


@st.cache_resource(show_spinner=False)
def connect_league(league_id, year, espn_s2, swid):   # one ESPN connection, reused for polling
    return espn_sync.connect(league_id, year, espn_s2, swid)


@st.cache_data(show_spinner=False)
def espn_maps(mtime):    # espn_id + name lookups from the board (mtime busts on regen)
    return espn_sync.build_maps(board)


@st.cache_data(show_spinner=False)
def board_name_map(mtime):   # {normalized_name -> full_name} for the browser bridge (no espn dep)
    return {normalize_name(n): n for n in board["full_name"]}


@st.cache_data(show_spinner=False)
def board_pos_map(mtime):    # {normalized_name -> position} for the opponent-aware survival read
    return {normalize_name(n): p for n, p in zip(board["full_name"], board["position"])}


@st.cache_data(show_spinner=False)
def board_run_map(mtime):    # {normalized_name -> (position, adp_rank)} for the POSITION RUN read
    return {normalize_name(n): (p, a) for n, p, a in
            zip(board["full_name"], board["position"], board["adp_rank"])}


def bump():
    st.session_state.version += 1
    st.rerun()


def request_reset():
    st.session_state.confirm_reset = True


def do_reset():
    st.session_state.drafted = set()
    st.session_state.mine = set()
    st.session_state.mine_dst = None
    st.session_state.drafted_dsts = set()
    st.session_state.confirm_reset = False
    st.session_state.version += 1


def cancel_reset():
    st.session_state.confirm_reset = False


def render_roster(mine_df):
    """Draw the slot-filled roster + projected-points metric into the current container.

    Greedy fill: starters first (up to STARTER_CAP per position), then one FLEX from the
    RB/WR/TE overflow, then everything else to the bench. Shared by the sidebar panel and
    the main-page popover so both read identically.
    """
    filled = {k: [] for k in ["QB", "RB", "WR", "TE", "K", "FLEX", "BN"]}
    for _, p in mine_df.iterrows():
        pos = p["position"]
        if pos in STARTER_CAP and len(filled[pos]) < STARTER_CAP[pos]:
            filled[pos].append(p["full_name"])
        elif pos in FLEX_OK and not filled["FLEX"]:
            filled["FLEX"].append(p["full_name"])
        else:
            filled["BN"].append(p["full_name"])
    pools = {k: list(v) for k, v in filled.items()}
    if st.session_state.get("mine_dst"):          # defenses aren't on the board; tracked separately
        pools["D/ST"] = [st.session_state.mine_dst]
    for label, key in ROSTER_SLOTS:
        pool = pools.get(key, [])
        st.markdown(f"**{label}** &nbsp; {pool.pop(0) if pool else '—'}")
    for name in pools["BN"]:
        st.markdown(f"**BN** &nbsp; {name}")
    st.metric("Projected points", f"{mine_df['total_points'].sum():.0f}")
    if mine_df.empty:
        st.caption("Your picks land here as you draft — check **Mine** on the board.")


def render_reset(key_prefix):
    """Reset button + two-step confirm. key_prefix keeps the button IDs unique so the same
    control can render in both the sidebar and the main-page popover (Streamlit forbids
    duplicate widget IDs). The confirm_reset flag + callbacks are shared, so confirming in
    either place clears the draft.
    """
    st.button("Reset draft", icon=":material/refresh:", on_click=request_reset,
              width="stretch", key=f"reset_{key_prefix}")
    if st.session_state.confirm_reset:
        st.warning("Clear all drafted players?", icon=":material/warning:")
        st.button("Yes, reset", on_click=do_reset, width="stretch", key=f"reset_yes_{key_prefix}")
        st.button("Cancel", on_click=cancel_reset, width="stretch", key=f"reset_no_{key_prefix}")


available = board[~board["full_name"].isin(st.session_state.drafted)]
scarcity = {pos: int(((available["position"] == pos) & (available["vols"] >= 0)).sum())
            for pos in POSITIONS}
mine_df = (board[board["full_name"].isin(st.session_state.mine)]
           .sort_values("total_points", ascending=False))

with st.sidebar:
    st.subheader(":material/inventory_2: Position scarcity")
    with st.container(border=True):
        for pos in POSITIONS:
            left = scarcity[pos]
            thin = " :red-badge[thin]" if left <= 5 else ""
            st.markdown(f"**{pos}** &nbsp; {left} startable{thin}")

    st.subheader(":material/groups: My roster")
    with st.container(border=True):
        render_roster(mine_df)

    render_reset("sidebar")

# Compact top strip — exit + the pre-draft knobs tucked into a popover so they don't compete
# with the board during a live draft.
with st.container(horizontal=True):
    if st.button("Exit draft", icon=":material/arrow_back:"):
        config_store.save(auth.current_user_key())   # keep disk current for the setup reseed
        st.switch_page("app_pages/setup.py")
    with st.popover("Draft settings", icon=":material/settings:"):
        _tm = int(st.session_state.get("teams", 12))
        if int(st.session_state.get("slot", 1)) > _tm:   # keep slot within the league
            st.session_state["slot"] = _tm
        st.number_input("My draft slot", 1, _tm, key="slot")
        st.number_input("Teams in league", 2, 20, key="teams")
        st.checkbox("Opponent-aware survival", value=True, key="use_opp",
                    help="When live-synced, fold the actual rosters of the teams picking before your "
                         "next turn into survival/VONA (a position no one left needs lasts longer). "
                         "Off = plain ADP survival. Flip off instantly if a read looks wrong.")
        _plog = st.session_state.get("pick_log", [])
        if _plog:   # L47: exactly what the advisor saw each pick — download to debug an odd recommendation
            st.download_button(f"Download pick log ({len(_plog)})",
                               json.dumps(_plog, indent=2, default=str), "pick_log.json", "application/json",
                               help="The roster + full context the advisor saw on each Recommend — hand it over if a pick looks wrong.")
    # Roster + Reset on the main page too — the sidebar auto-collapses on a phone, so this keeps
    # both one tap away during a live draft. The "· N" is a glanceable pick count.
    with st.popover(f"My roster · {len(st.session_state.mine)}", icon=":material/groups:"):
        render_roster(mine_df)
        render_reset("main")
    st.toggle("Compact view", key="compact",
              help="Trims the board to core columns for phone / split-screen.")

# scarcity readout — always visible on the main page (the sidebar can be hard to reach mid-draft)
strip = " &nbsp;·&nbsp; ".join(f"**{p}** {scarcity[p]} startable left"
                               + (" :red-badge[thin]" if scarcity[p] <= 5 else "")
                               for p in POSITIONS)
st.markdown(f":material/inventory_2: &nbsp; {strip}")

# ---- Live draft sync ----
# Two possible sources. The browser bridge (a userscript posting picks to a Firebase mailbox)
# takes precedence because it works LIVE on any draft site; the ESPN API path is the fallback
# (it only reflects picks after the draft finalizes, so it's for post-draft / testing).
sync_active = False
bridge_url = bridge.db_url()
try:
    espn_cfg = dict(st.secrets.get("espn", {})) if ESPN_OK else {}
except Exception:
    espn_cfg = {}

sleeper_draft = st.session_state.get("sleeper_draft_id")
if sleeper_draft:
    # Sleeper live sync — poll Sleeper's PUBLIC API directly (no userscript, no Firebase), normalize
    # to the mailbox shape, and reuse bridge.resolve. `mine` is stamped per-pick from the API's own
    # draft_slot (ground truth), so my_team=None here.
    st.session_state.setdefault("sleeper_meta_applied", False)
    with st.container(border=True):
        c1, c2 = st.columns([3, 1])
        with c1:
            st.markdown("**Sleeper live sync** — polling your draft directly (no extension needed).")
        with c2:
            sync_active = st.toggle("Live", value=True, key="live_on",
                                    help="Auto-pull picks from Sleeper's public API every few seconds.")
        dot = "🟢 live" if sync_active else "⚪ paused"
        n = st.session_state.get("pick_count", 0)
        shape = (f" · seat {st.session_state.get('slot')} of {st.session_state.get('teams')} (auto)"
                 if st.session_state.get("sleeper_meta_applied") else "")
        st.caption(f"{dot} · Sleeper draft {sleeper_draft} · {n} pick{'s' if n != 1 else ''}{shape}")

    if sync_active:
        by_name = board_name_map(os.path.getmtime("value_board.csv"))
        my_uid = st.session_state.get("sleeper_user_id")

        @st.fragment(run_every=4)
        def poll_sleeper():
            try:
                payload = sleeper_sync.fetch(sleeper_draft, my_uid)
            except Exception:
                return   # transient Sleeper hiccup — keep last state, retry next tick
            raw, meta = payload["picks"], payload["meta"]
            if meta and not st.session_state.sleeper_meta_applied:
                pend = False
                if meta.get("teams"):
                    st.session_state["teams_pending"] = int(meta["teams"]); pend = True
                if meta.get("slot"):
                    st.session_state["slot_pending"] = int(meta["slot"]); pend = True
                st.session_state.sleeper_meta_applied = True
                if pend:
                    st.rerun(scope="app")   # let app.py apply teams/slot, then re-poll
            drafted, mine, _teams, total = bridge.resolve(raw, by_name, my_team=None)
            my_dst = bridge.my_dst(raw)   # defenses aren't on the board — tracked via the mine flag
            drafted_dst = bridge.drafted_dsts(raw)   # all D/STs taken (any team) — filter the ranking (L36)
            st.session_state.sync_picks = raw   # per-pick owners for opponent-aware survival
            if (drafted != st.session_state.drafted or mine != st.session_state.mine
                    or total != st.session_state.get("pick_count")
                    or my_dst != st.session_state.get("mine_dst")
                    or drafted_dst != st.session_state.get("drafted_dsts")):
                st.session_state.drafted, st.session_state.mine = drafted, mine
                st.session_state.mine_dst = my_dst
                st.session_state.drafted_dsts = drafted_dst
                st.session_state.pick_count = total
                st.session_state.version += 1
                st.rerun(scope="app")   # refresh the whole board with the new picks
        poll_sleeper()

elif bridge_url:
    st.session_state.setdefault("bridge_teams", [])   # team names discovered from incoming picks
    st.session_state.setdefault("bridge_meta_applied", False) # league shape auto-applied once
    with st.container(border=True):
        c1, c2 = st.columns([3, 1])
        with c1:
            team_opts = ["—"] + st.session_state.bridge_teams
            st.selectbox("Which team is yours?", team_opts, key="bridge_my_team",
                         help="Auto-fills your roster. Fills in once picks start arriving "
                              "(or your browser script can flag your picks directly).")
        with c2:
            sync_active = st.toggle("Live", value=True, key="live_on",
                                    help="Auto-pull picks from your draft site via the browser bridge.")
        n = st.session_state.get("pick_count", 0)
        shape = (f" · seat {st.session_state.get('slot')} of {st.session_state.get('teams')} (auto)"
                 if st.session_state.get("bridge_meta_applied") else "")
        # The light must never be green while the mailbox is unreachable — that exact lie (green +
        # "0 picks received" against a 401'd mailbox) is what hid a month-long outage. `bridge_fails`
        # is set by poll_bridge below; this caption only re-renders on a full app rerun, so the
        # fragment ALSO renders its own error box (which does refresh every tick).
        if not sync_active:
            dot = "⚪ paused"
        elif st.session_state.get("bridge_fails"):
            dot = "🔴 not reaching the mailbox"
        else:
            dot = "🟢 live"
        st.caption(f"{dot} · browser bridge · {n} pick{'s' if n != 1 else ''} received{shape}")
        # Verify the pipe without opening the browser console — the setup step most likely to be
        # done by someone who has never pressed F12.
        if st.button("Test connection", icon=":material/network_check:",
                     help="One-shot read of the Firebase mailbox, with the real reason if it fails."):
            try:
                _probe = bridge.fetch(bridge_url)
            except Exception as _exc:
                st.error(f"Bridge offline — {bridge.classify(_exc)[1]}", icon=":material/link_off:")
            else:
                _np = len(_probe["picks"])
                st.success(f"Mailbox reachable · {_np} pick{'s' if _np != 1 else ''} in it"
                           + (" (empty — the userscript hasn't sent anything yet)" if not _np else ""),
                           icon=":material/check_circle:")

    if sync_active:
        by_name = board_name_map(os.path.getmtime("value_board.csv"))

        @st.fragment(run_every=4)
        def poll_bridge():
            try:
                payload = bridge.fetch(bridge_url)
            except Exception as exc:
                kind, why = bridge.classify(exc)
                fails = st.session_state.get("bridge_fails", 0) + 1
                st.session_state["bridge_fails"] = fails
                # Shout immediately for a PERMANENT failure (rules denied, wrong URL) — retrying
                # can't fix it and mid-draft seconds matter. A network blip only after it has failed
                # twice in a row (~8s), so an ordinary hiccup stays quiet.
                if not bridge.is_transient(kind) or fails >= 2:
                    st.error(f"Bridge offline — {why}", icon=":material/link_off:")
                # The status caption lives OUTSIDE this fragment, so it only re-renders on a full
                # app rerun — and during an outage no picks arrive to trigger one, which is how the
                # dot stayed green. Force exactly ONE rerun on the 0->failing transition so the dot
                # goes red; later consecutive failures don't rerun, so this can't loop.
                if fails == 1:
                    st.rerun(scope="app")
                return   # keep last state either way; the next tick retries
            if st.session_state.get("bridge_fails"):
                st.session_state["bridge_fails"] = 0
                st.rerun(scope="app")      # recovered — put the dot back to green
            st.session_state["bridge_fails"] = 0
            raw, meta = payload["picks"], payload["meta"]

            # Apply the league shape ESPN gave us — ONCE, so manual tweaks afterward stick. teams/slot
            # go through the same *_pending path the AI advisor uses (app.py applies them before the
            # widgets render); myPicks + the team name are stored for mine-detection below.
            #
            # The decision itself is bridge.meta_updates (pure + unit-tested): keep listening until
            # ESPN actually gives us the SEAT, and only emit values that really changed (L58).
            updates, latch_now = bridge.meta_updates(
                meta, st.session_state.get("teams"), st.session_state.get("slot"),
                st.session_state.bridge_meta_applied)
            for key, val in updates.items():
                st.session_state[f"{key}_pending"] = val
            if latch_now:
                st.session_state.bridge_meta_applied = True
            if updates:
                st.rerun(scope="app")   # let app.py apply teams/slot, then re-poll

            # The detected team is refreshed on EVERY poll, outside the latch above: it is ground truth
            # from ESPN, and the "Which team is yours?" dropdown still overrides it three lines down,
            # so a late-arriving name can never stomp a manual choice.
            if meta.get("myTeam"):
                st.session_state.bridge_detected_team = meta["myTeam"]

            # Your roster = picks whose fantasy owner is YOUR team (auto-detected from ESPN, or the
            # dropdown). Ground truth from the draft site — never guessed from seat numbers, which is
            # what used to pull other teams' picks onto your roster.
            my_team = st.session_state.get("bridge_my_team")
            my_team = None if my_team in (None, "—") else my_team
            my_team = my_team or st.session_state.get("bridge_detected_team")

            drafted, mine, teams_seen, total = bridge.resolve(raw, by_name, my_team)
            my_dst = bridge.my_dst(raw, my_team)   # defenses aren't on the board — track separately
            drafted_dst = bridge.drafted_dsts(raw)   # all D/STs taken (any team) — filter the ranking (L36)
            st.session_state.sync_picks = raw      # per-pick owners for opponent-aware survival
            teams_changed = teams_seen != st.session_state.get("bridge_teams", [])
            if teams_changed:
                st.session_state.bridge_teams = teams_seen
            if (drafted != st.session_state.drafted or mine != st.session_state.mine
                    or total != st.session_state.get("pick_count") or teams_changed
                    or my_dst != st.session_state.get("mine_dst")
                    or drafted_dst != st.session_state.get("drafted_dsts")):
                st.session_state.drafted, st.session_state.mine = drafted, mine
                st.session_state.mine_dst = my_dst
                st.session_state.drafted_dsts = drafted_dst
                st.session_state.pick_count = total
                st.session_state.version += 1
                st.rerun(scope="app")   # refresh the whole board with the new picks
        poll_bridge()

elif espn_cfg.get("league_id"):
    with st.container(border=True):
        try:
            league = connect_league(str(espn_cfg["league_id"]), int(espn_cfg.get("year", 2026)),
                                    espn_cfg.get("espn_s2"), espn_cfg.get("swid"))
            team_opts = espn_sync.teams(league)                     # [(id, name)]
            name_to_id = {name: tid for tid, name in team_opts}
            c1, c2 = st.columns([3, 1])
            with c1:
                chosen = st.selectbox("Which team is yours?", ["—"] + [n for _, n in team_opts],
                                      key="my_team_name")
                st.session_state.my_team_id = name_to_id.get(chosen)
            with c2:
                sync_active = st.toggle("Live", value=True, key="live_on",
                                        help="Auto-track picks from your ESPN draft every few seconds.")
            dot = "🟢 live" if sync_active else "⚪ paused"
            hint = "" if st.session_state.get("my_team_id") else " — pick your team to auto-fill your roster"
            st.caption(f"{dot} · ESPN league {espn_cfg['league_id']} · {len(team_opts)} teams{hint}")
        except Exception as e:
            st.warning(f"Couldn't reach your ESPN draft: {e}", icon=":material/wifi_off:")

    if sync_active:
        by_espn, by_name = espn_maps(os.path.getmtime("value_board.csv"))

        @st.fragment(run_every=5)
        def poll_draft():
            try:
                picks = espn_sync.fetch_picks(league, by_espn, by_name)
            except Exception:
                return   # transient ESPN hiccup — keep last state, retry next tick
            drafted = {p["name"] for p in picks if p["name"]}
            mine = {p["name"] for p in picks
                    if p["name"] and p["team_id"] == st.session_state.get("my_team_id")}
            total = len(picks)   # ALL made picks incl. D/ST (which don't map to our board) — keeps
            #                      the on-the-clock count exact even when a pick isn't on our board
            # Adapt to the mailbox shape (pick/player/team) for opponent-aware survival. team_name is
            # blank from this API, so key the owner off team_id (consistent ground truth); player =
            # our resolved name, falling back to ESPN's for the position lookup.
            st.session_state.sync_picks = [
                {"pick": p["overall"],
                 "team": p["team_name"] or (f"team{p['team_id']}" if p.get("team_id") is not None else ""),
                 "player": p["name"] or p.get("espn_name", "")} for p in picks]
            if (drafted != st.session_state.drafted or mine != st.session_state.mine
                    or total != st.session_state.get("pick_count")):
                st.session_state.drafted, st.session_state.mine = drafted, mine
                st.session_state.pick_count = total
                st.session_state.version += 1
                st.rerun(scope="app")   # refresh the whole board with the new picks
        poll_draft()

# Current pick + your next picks, computed from how many players are marked drafted (slot/teams
# come from the Draft settings popover above) and handed to the advisor as exact facts.
slot, teams = int(st.session_state.slot), int(st.session_state.teams)
# when live-synced, use ESPN's exact total pick count (incl. D/ST etc.); else count board removals
made = st.session_state.get("pick_count", 0) if sync_active else len(st.session_state.drafted)
overall_now = made + 1
# My pick numbers = my seat in a standard snake. Computed live from slot + teams (ESPN auto-sets
# the slot, and the Draft settings popover lets me change it), so it always tracks the current
# seat — no sticky hidden state. advisor.my_pick_schedule is the SINGLE source of truth for this
# arithmetic (it used to be duplicated here and in the punt read, and the punt read's copy was wrong).
my_picks = [pk for _, pk in advisor.my_pick_schedule(slot, teams, 16)]
upcoming = [p for p in my_picks if p >= overall_now]
next_pick = upcoming[0] if upcoming else None
following = upcoming[1] if len(upcoming) > 1 else None
my_turn = next_pick == overall_now
picks_away = (next_pick - overall_now) if next_pick else None
draft_pos = {"slot": slot, "teams": teams, "overall_now": overall_now, "my_turn": my_turn,
             "next_pick": next_pick, "following": following, "picks_away": picks_away,
             "total_rounds": 16}   # league draft length (streamer-alert timing)
if my_turn:
    nxt = f" &nbsp;·&nbsp; next at #{following}" if following else ""
    st.markdown(f"### :material/sports_football: YOUR PICK — overall #{overall_now}{nxt}")
elif next_pick:
    st.markdown(f"**On the clock:** #{overall_now} &nbsp;·&nbsp; **you're up at #{next_pick}** "
                f"({picks_away} away, then #{following})")

# VONA — points you'd lose by waiting on a position until your next pick. Computed here on the WHOLE
# available board so the AI advisor and the board's VONA column always agree (see advisor.add_vona).
# Delegated to advisor._horizon so there is exactly ONE definition: this line used to repeat the
# expression, and when the advisor's copy was fixed (L52 Tier 2) a duplicate here would have silently
# desynced the board's VONA column from the advisor's context.
horizon = advisor._horizon(draft_pos)

# Opponent-aware survival: when live-synced, fold the ACTUAL rosters of the teams picking before my
# wheel into a per-position effective horizon (a position no one left needs survives longer; one
# everyone's chasing goes sooner). Seat->owner is a majority vote over observed picks (bridge), never
# used to assign a player to a roster. No sync / early draft / unknown seats -> opp None -> plain ADP.
# Kill-switch: the "Opponent-aware survival" toggle in Draft settings (default on) forces plain ADP.
opp = None
if st.session_state.get("use_opp", True) and sync_active and st.session_state.get("sync_picks") and horizon:
    _raw_picks = st.session_state.sync_picks
    _seat_owners = bridge.seat_owners(_raw_picks, teams)
    _rosters = bridge.rosters(_raw_picks, board_pos_map(os.path.getmtime("value_board.csv")))
    _w_start = overall_now + 1 if my_turn else overall_now
    _window_owners = [_seat_owners.get(bridge.seat_of(n, teams)) for n in range(_w_start, horizon)]
    opp = advisor.opponent_read(available, draft_pos, _window_owners, _rosters)

# COLD POSITION (roadmap #3): the ordered live pick stream -> (position, adp) per pick for the
# advisor's cold read. Sync-only — manual mode keeps no pick order (`drafted` is a set). Unresolved
# picks (D/ST, unmatched names) map to None but still occupy window slots. Advisory context line
# only; the VONA/wheel math is untouched.
recent_picks = None
if sync_active and st.session_state.get("sync_picks"):
    _rmap = board_run_map(os.path.getmtime("value_board.csv"))
    recent_picks = [_rmap.get(normalize_name(str(p.get("player") or "")))
                    for p in sorted(st.session_state.sync_picks, key=lambda p: p.get("pick") or 0)]

available = advisor.add_vona(available, horizon, opp=opp["eff"] if opp else None)

# Manual pick tracking — only when NOT live-synced (during a live draft the poller owns this)
if not sync_active:
    with st.container(border=True):
        dc, mc = st.columns(2)
        with dc:
            just_drafted = st.selectbox("Someone drafted", [""] + sorted(available["full_name"]),
                                        key=f"dbox_{st.session_state.version}",
                                        help="Type a name and pick it — removes them from the board.")
        with mc:
            my_pick = st.selectbox("I drafted (my pick)", [""] + sorted(available["full_name"]),
                                   key=f"mbox_{st.session_state.version}",
                                   help="Type your pick — adds to your roster and removes from the board.")
        if my_pick:
            st.session_state.mine.add(my_pick)
            st.session_state.drafted.add(my_pick)
            bump()
        if just_drafted:
            st.session_state.drafted.add(just_drafted)
            bump()

REC_PROMPT = ("I'm on the clock. Given my roster, the board, and my strategy, who should I "
              "take right now and why? Note who'll likely still be there at my next pick.")


def _setup_note():
    """Feed the pre-draft setup (league, scoring, strategy) to the advisor as context."""
    bits = []
    if st.session_state.get("league_name"):
        bits.append(f"League: {st.session_state['league_name']}")
    if st.session_state.get("site"):
        _site = st.session_state["site"]
        if _site == "Other" and st.session_state.get("site_other"):
            _site = st.session_state["site_other"]
        bits.append(f"Draft site: {_site}")
    if st.session_state.get("scoring"):
        sc = st.session_state["scoring"]
        if sc == "Custom" and st.session_state.get("scoring_parsed"):
            bits.append(f"Scoring (custom, my exact league rules):\n{st.session_state['scoring_parsed']}")
        else:
            bits.append(f"Scoring: {sc}")
    return "MY LEAGUE SETUP — " + "; ".join(bits) if bits else ""


# ---- the computed READ STACK, rendered for the HUMAN (not just the model) ----
# Every number that decides a pick is computed in Python before the model is ever called: the TOP
# PICKS ranking, and the punt/defer/hedge/handcuff/dart/cold/streamer reads. Until now all of it went
# ONLY into the prompt, so an API failure — or missing secrets on Streamlit Cloud — left you with no
# pick at all, even though a fully ranked answer already existed a millisecond earlier. This surfaces
# it, and it sits OUTSIDE the api_key gate on purpose so it works when the advisor is unavailable.
READ_PREFIXES = ("ROSTER NEEDS", "POSITION SHAPE", "WHEEL WINDOW", "COLD POSITION", "ROSTER RISK",
                 "HEDGE READ", "HANDCUFF READ", "DART READ", "PUNT READ", "STREAMER ALERT")


def _read_lines(ctx):
    """{prefix: line} for whichever precomputed reads are live in this context."""
    out = {}
    for line in (ctx or "").splitlines():
        for p in READ_PREFIXES:
            if line.startswith(p) and p not in out:
                out[p] = line
                break
    return out


def _top_picks(ctx):
    """The Python-ranked shortlist as ['1. Name (RB1, VONA 42, safe)', ...].

    The TOP PICKS line is a long prose preamble followed by ' | '-joined entries, so each chunk is
    cut at its LAST 'N. ' marker — that strips the preamble off the first entry without assuming the
    preamble is free of digits.
    """
    for line in (ctx or "").splitlines():
        if not line.startswith("TOP PICKS NOW"):
            continue
        out = []
        for chunk in line.split(" | "):
            marks = list(re.finditer(r"\d+\.\s", chunk))
            if marks:
                out.append(chunk[marks[-1].start():].strip())
        return out
    return []


def _pick_name(entry):
    """'1. *Bijan Robinson (RB2, VONA 42, safe)' -> 'Bijan Robinson'."""
    name = re.sub(r"^\d+\.\s*\*?", "", entry or "").strip()
    return name.split(" (")[0].strip()


def render_computed_reads(ctx, failed=False):
    """Show the Python-computed answer. Returns the top entry (or None). Never raises."""
    picks, reads = _top_picks(ctx), _read_lines(ctx)
    if not picks and not reads:
        return None
    label = ("🧮 The AI is unavailable — here is the computed pick" if failed else
             "🧮 What the math says — computed in Python, works without the AI")
    with st.expander(label, expanded=failed):
        if picks:
            st.markdown("**TOP PICKS NOW** — ranked by VONA + roster/lineup gates, "
                        "before the AI sees anything.")
            for p in picks[:6]:
                st.markdown(f"- {p}")
        if reads:
            st.markdown("**The reads behind it**")
            for line in reads.values():
                st.caption(line)
    return picks[0] if picks else None


with st.container(border=True):
    st.subheader(":material/smart_toy: AI draft advisor")
    # Build the context ONCE and reuse it for the panel, the pre-read, and the live call — so what
    # you see can never drift from what the model was actually told. ~25ms on the full board.
    try:
        ctx_now = advisor.build_context(available, mine_df, scarcity, draft_pos,
                                        my_dst=st.session_state.get("mine_dst"),
                                        drafted_dsts=st.session_state.get("drafted_dsts"),
                                        strategy=st.session_state.get("strategy"), opp=opp,
                                        recent_picks=recent_picks)
    except Exception:
        ctx_now = None          # a display failure must never take down the draft page
    render_computed_reads(ctx_now)

    try:
        api_key = st.secrets.get("ANTHROPIC_API_KEY")
    except Exception:   # no secrets.toml file at all -> treat as "no key"
        api_key = None
    if not api_key:
        st.caption("Add `ANTHROPIC_API_KEY` to `.streamlit/secrets.toml` (and Streamlit Cloud "
                   "secrets) to enable the AI. The computed pick above still works without it.")
    else:
        client = get_advisor_client(api_key)

        # ---- speculative PRE-READ: think BEFORE the pick, answer instantly ON it ----
        # Every new pick fully reruns this script (the sync fragments call st.rerun(scope="app")),
        # so within PRELOOK_WINDOW picks of my turn we fire a deep background advisor call for the
        # CURRENT board. The answer is stamped with an exact board fingerprint; on the clock we show
        # it instantly only if the board hasn't changed since — otherwise fall back to the live call.
        PRELOOK_WINDOW = 3
        cur_key = (frozenset(st.session_state.drafted), frozenset(st.session_state.mine),
                   st.session_state.get("mine_dst"),
                   frozenset(st.session_state.get("drafted_dsts") or ()),
                   st.session_state.get("use_opp", True), _setup_note())
        pl = st.session_state.setdefault("prelook", {"key": None, "future": None, "text": None})
        near_turn = my_turn or (picks_away is not None and picks_away <= PRELOOK_WINDOW)
        if near_turn and pl["key"] != cur_key and ctx_now:
            ctx = ctx_now                       # same string the panel above renders
            note = _setup_note()
            pre_ctx = (f"{note}\n\n{ctx}" if note else ctx) + f"\n\n{REC_PROMPT}"
            if pl["future"] is not None:
                pl["future"].cancel()           # stale board — drop the queued call if unstarted
            pl["key"], pl["text"] = cur_key, None
            pl["future"] = prelook_pool().submit(advisor.prelook, client, pre_ctx)
        if pl["future"] is not None and pl["future"].done():
            try:
                pl["text"] = pl["future"].result()
            except Exception:
                pl["text"] = None               # background failure -> live call covers it
            pl["future"] = None

        history_box = st.container(height=240 if st.session_state.compact else 360)
        with history_box:
            if not st.session_state.chat:
                st.caption("Tell me your draft slot, strategy, and risk appetite to start — "
                           "e.g. \"I'm picking 7th in a 12-team snake, Hero-RB, moderate risk.\"")
            for msg in st.session_state.chat:
                with st.chat_message(msg["role"]):
                    st.markdown(msg["content"])

        with st.container(horizontal=True):
            rec = st.button("Recommend my pick", icon=":material/bolt:", type="primary")
            if st.button("Clear chat", icon=":material/delete_sweep:"):
                st.session_state.chat = []
                st.rerun()
        if pl["text"] and pl["key"] == cur_key:
            st.caption("⚡ pick pre-read ready — the button answers instantly")

        typed = st.chat_input("Talk to the advisor…", submit_mode="disable")
        prompt = REC_PROMPT if rec else typed
        mode = "pick" if rec else "chat"   # button = fast terse pick; typing = conversation

        if prompt:
            st.session_state.chat.append({"role": "user", "content": prompt})
            # reuse the hoisted context; rebuild only if that call failed (keeps old behavior)
            context = ctx_now if ctx_now else advisor.build_context(
                available, mine_df, scarcity, draft_pos,
                my_dst=st.session_state.get("mine_dst"),
                drafted_dsts=st.session_state.get("drafted_dsts"),
                strategy=st.session_state.get("strategy"), opp=opp, recent_picks=recent_picks)
            note = _setup_note()
            full_context = f"{note}\n\n{context}" if note else context
            # PICK-CONTEXT LOG (L47): capture EXACTLY what the advisor saw each turn — the roster it read
            # + the full context (ROSTER NEEDS, TOP PICKS shortlist). A live-mock recommendation that
            # can't be reproduced offline means the live roster STATE differed; this makes it diagnosable.
            # In-memory (Streamlit Cloud's disk is ephemeral) + a Draft-settings download button.
            try:
                st.session_state.setdefault("pick_log", []).append({
                    "overall": int(overall_now), "mode": mode, "my_turn": bool(my_turn),
                    "roster": [f"{r.get('pos_label', '?')}={r.get('full_name', '?')}"
                               for _, r in mine_df.iterrows()],
                    "prompt": prompt, "context": full_context,
                })
            except Exception:
                pass
            api_messages = (st.session_state.chat[:-1]
                            + [{"role": "user", "content": f"{full_context}\n\n{prompt}"}])
            # PICK button: serve the pre-read ONLY if it ALREADY finished for this exact board (the
            # .done() check above populates pl["text"] across reruns). NEVER block on an in-flight
            # pre-read — a live draft can't wait ~20s for the deep call, and since every opponent pick
            # restarts it, it's rarely ready in time anyway. Not ready -> straight to the fast PICK
            # call (~4-5s). If I sit on the clock a moment, a rerun lands the pre-read and the next
            # click serves it instantly; a fast click just gets the live call. Either way: no 20s wait.
            prelook_hit = pl["text"] if (mode == "pick" and pl["key"] == cur_key and pl["text"]) else None
            with history_box:
                with st.chat_message("user"):
                    st.markdown(prompt)
                with st.chat_message("assistant"):
                    if prelook_hit:
                        st.markdown(prelook_hit)
                        st.caption("⚡ pre-computed while the other teams picked")
                        reply = prelook_hit
                    else:
                        try:
                            reply = st.write_stream(advisor.stream_advice(client, api_messages, mode))
                        except Exception as e:
                            # The API is down, but the Python answer already exists — serve THAT
                            # rather than leaving me with nothing on a 90-second clock.
                            top = _top_picks(context)
                            if top:
                                reply = (f"⚠️ AI unavailable ({type(e).__name__}) — the computed "
                                         f"pick is **{_pick_name(top[0])}**.\n\n"
                                         f"Ranked shortlist: "
                                         + " · ".join(_pick_name(t) for t in top[:4])
                                         + "\n\n*(VONA + roster gates, no AI involved. Open "
                                           "“The AI is unavailable” below for the full reads.)*")
                                st.markdown(reply)
                                render_computed_reads(context, failed=True)
                            else:
                                reply = f"⚠️ Advisor error: {e}"
                                st.error(reply)
            # the advisor can set the risk dial + my draft slot/teams from chat via [[tags]]
            rtag = re.search(r"\[\[risk:\s*([^\]]+)\]\]", reply, re.I)
            if rtag:
                lvl = next((L for L in RISK_LEVELS if L.lower() == rtag.group(1).strip().lower()), None)
                if lvl:
                    st.session_state["risk_pending"] = lvl
            stag = re.search(r"\[\[slot:\s*(\d+)\]\]", reply, re.I)
            if stag:
                st.session_state["slot_pending"] = int(stag.group(1))
            ttag = re.search(r"\[\[teams:\s*(\d+)\]\]", reply, re.I)
            if ttag:
                st.session_state["teams_pending"] = int(ttag.group(1))
            reply = re.sub(r"\s*\[\[(?:risk|slot|teams):[^\]]+\]\]\s*", "", reply, flags=re.I).strip()
            st.session_state.chat.append({"role": "assistant", "content": reply})
            if any(k in st.session_state for k in ("risk_pending", "slot_pending", "teams_pending")):
                st.rerun()   # re-render so the dial / slot / board reflect the AI's changes

with st.container(horizontal=True):   # wraps to multiple rows on narrow screens
    picked_pos = st.multiselect("Position", POSITIONS, width=200)
    top_n = st.slider("Show top N", min_value=10, max_value=200, value=100, step=10, width=240)
    search = st.text_input("Search player", width=200)
    steals = st.checkbox("🔥 Steals only")
    reaches = st.checkbox("⚠️ Reaches only")

rank_choice = st.segmented_control("Rank by", list(RANK_OPTIONS), default="ADP")
rank_col = RANK_OPTIONS.get(rank_choice, "adp_rank")

# Everything tab: a risk-appetite dial that fades risky (injury-prone / boom-bust) players.
# The AI sets this when you tell it your risk in chat.
if rank_choice == "Everything":
    risk_level = st.select_slider("Risk appetite", RISK_LEVELS, key="risk_level",
                                  help="How hard to fade risky players (injury-prone or boom/bust) on the "
                                       "Everything board. Tell the AI your risk in chat and it moves this for you.")
    st.caption(f":material/tune: **{risk_level}** — {RISK_DESC[risk_level]}")
    av = RISK_AVERSION[risk_level]
    adj = available["rank_composite"] + av * RISK_PEN * available["p_bust"].fillna(0)
    available = available.assign(everything_adj=adj.rank(method="min").astype(int))
    rank_col = "everything_adj"

view = available
if picked_pos:
    view = view[view["position"].isin(picked_pos)]
if search:
    view = view[view["full_name"].str.contains(search, case=False, na=False)]
if steals or reaches:
    allowed = (["VALUE"] if steals else []) + (["REACH"] if reaches else [])
    view = view[view["market"].isin(allowed)]
view = view.sort_values(rank_col).head(top_n)

st.caption(f"{len(view)} available · {len(st.session_state.drafted)} drafted "
           f"({len(st.session_state.mine)} mine) · {len(board)} total")

base_cols = CORE_COLS if st.session_state.compact else BASE_COLS
# dedupe: rank_col may already be in base_cols (e.g. adp_rank) — show it once, first
display_cols = [rank_col] + [c for c in base_cols if c != rank_col]
editor_df = view[display_cols].copy()
editor_df["market"] = editor_df["market"].map({"VALUE": "🔥 VALUE", "REACH": "⚠️ REACH"}).fillna("")
if "regression" in editor_df:
    editor_df["regression"] = editor_df["regression"].map(
        {"TD-lucky": "🔴 TD-lucky", "Buy-low": "🟢 Buy-low"}).fillna("")
editor_df.insert(0, "Drafted", False)
editor_df.insert(0, "Mine", False)

# The sorted column shows as a whole-number "Rank" — EXCEPT ADP, which keeps its decimal
# "ADP" config so you see ESPN's actual number (e.g. 6.3) when sorting by it.
cc = dict(COLUMN_CONFIG)
if rank_col != "adp_rank":
    cc[rank_col] = st.column_config.NumberColumn("Rank", format="%d", width="small")
edited = st.data_editor(
    editor_df.style.apply(style_board, axis=None),
    column_config=cc,
    disabled=display_cols,
    hide_index=True,
    height=460 if st.session_state.compact else 700,
    key=f"board_{st.session_state.version}",
)

newly_mine = edited.loc[edited["Mine"], "full_name"].tolist()
newly_drafted = edited.loc[edited["Drafted"], "full_name"].tolist()
if newly_mine or newly_drafted:
    st.session_state.mine.update(newly_mine)
    st.session_state.drafted.update(newly_mine)
    st.session_state.drafted.update(newly_drafted)
    bump()

with st.expander(f"Drafted ({len(st.session_state.drafted)}) — uncheck to undo", icon=":material/undo:"):
    if st.session_state.drafted:
        undo_df = pd.DataFrame({"Drafted": True, "Player": sorted(st.session_state.drafted)})
        undo_edited = st.data_editor(
            undo_df,
            column_config={"Drafted": st.column_config.CheckboxColumn("Drafted", width="small"),
                           "Player": st.column_config.TextColumn("Player", width="large")},
            disabled=["Player"],
            hide_index=True,
            key=f"undo_{st.session_state.version}",
        )
        restored = undo_edited.loc[~undo_edited["Drafted"], "Player"].tolist()
        if restored:
            st.session_state.drafted.difference_update(restored)
            st.session_state.mine.difference_update(restored)
            bump()
    else:
        st.caption("No players drafted yet.")
