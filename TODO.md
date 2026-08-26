# Fantasy Analyzer — road to "other people can use this"

**Status (Aug 16, 2026):** first live draft ran Aug 7 and went well. The draft tool works — *for one
league*. This list is what stands between that and strangers using it, then the in-season features.

**Two deadlines shape the order:** Week 1 kicks off **Wed Sept 9, 2026** (24 days). Anything
in-season — waivers, start/sit, trades — is worthless if it lands after the season starts. The
draft tool has no deadline until next August, so it gets *correctness* work now and polish later.

> **The honest framing.** The gap between "worked great for me" and "a stranger can use it" is not
> polish — the UI is already good. It's that **four things are hardcoded to my league**, and every
> one of them fails *silently*: the numbers still render, they're just wrong. Silent wrongness is
> this project's signature bug (the whole L1–L58 series). Fix those first; everything else is
> ordinary work.

---

## PHASE 0 — the one decision that gates half this list

- [ ] **Decide the scoring boundary.** `value_board.csv` is computed from `scoring_config.py`, which
  is *my* ESPN league, verified line-by-line (L41). A user's custom scoring reaches the **advisor's
  prose only** (`app_pages/draft.py:633` pastes `scoring_parsed` into the prompt) — it never touches
  VOLS, VONA, floor, `p_bust`, or the Monte-Carlo outcomes. So the AI talks as if it adapted while
  every number underneath is still mine. Two honest paths:
  - **(A) Narrow the promise.** Ship for "PPR / half-PPR, standard roster" only, detect when a user's
    league is outside that, and say so loudly instead of quietly being wrong. Days, not weeks.
  - **(B) Per-league boards.** Make scoring a runtime object, re-run the scoring chain per league,
    cache the result. This is the real product and the moat — but it's a backend, a job queue, and a
    cache, and it touches the frozen pipeline.
  - Recommendation: **A now, B as v2.** A is what makes testing possible this season; B is what makes
    it a product.

---

## PHASE 1 — blockers (each one is silently wrong for someone else)

- [ ] **1.1 Scoring generalization** — whatever Phase 0 decides. If (A): a compatibility check on the
  setup page + a banner on the board + the advisor told, in the prompt, that the numbers are
  PPR-based when the user's league isn't.
- [ ] **1.2 Roster shape is hardcoded.** `STARTER_CAP` / `ROSTER_SLOTS` (`app_pages/draft.py:23-26`)
  and the prompt text (`advisor.py:195`) both hardcode 1QB/2RB/2WR/1TE/1FLEX/D-ST/K. A superflex,
  2-QB, TE-premium, or no-kicker league gets wrong replacement baselines *and* wrong advice — and
  the two sources of truth can drift apart. Make it one config object read by both.
- [ ] **1.3 The bridge mailbox collides.** Every user reads the same Firebase path — `<db_url>/draft.json`
  (`bridge.py`). Two people drafting at once read each other's picks. Needs a per-user or per-draft
  key, and the userscript has to write to the matching one.
- [ ] **1.4 Per-user settings don't survive a restart.** `config_store.py` writes `configs/<user>.json`,
  but `configs/` is **gitignored** and Streamlit Cloud containers have ephemeral disk. On Cloud there
  is effectively no saved config: every reload falls back to `app.py:50`'s defaults. Mid-draft
  restart = league size, slot, strategy, and risk dial all silently reset. Needs real storage
  (Supabase is already available as a connector).

---

## PHASE 2 — access and cost (do before sharing any link)

- [ ] **2.1 VERIFY THE DEPLOYED APP IS GATED — do this first, it's five minutes.** Local
  `.streamlit/secrets.toml` has **no `[auth]` block and no `app_password`**, and `auth.py`'s
  `require_login()` falls through to *open* when neither exists. Cloud secrets are configured
  separately, so this may already be handled — but if it isn't, the public URL is unauthenticated
  and anyone who finds it spends my Anthropic key. Check Cloud → Settings → Secrets.
- [ ] **2.2 Per-user spend limits.** One owner key pays for every tester
  (`app_pages/draft.py:721`, `setup.py:158`). A tester who leaves the chat open all night is a real
  bill. Need a per-user daily message/token cap with a friendly "you're out for today" state.
- [ ] **2.3 Decide open vs. allow-list.** `allowed_emails` already works with Google sign-in
  (`auth.py`), and the "not on the guest list" screen is built. For friends-testing, allow-list is
  right. Open signup needs 2.2 finished first.
- [ ] **2.4 Confirm model IDs and tiers** — `MODEL_FAST` / `MODEL_ADVISOR` in `advisor.py`. Cheap
  model for parsing, strong model on the clock; make sure both are current-generation.

---

## PHASE 3 — onboarding (the actual "people can test it" work)

- [ ] **3.1 The userscript is a hard stop for non-technical testers.** Installing Tampermonkey and
  pasting a script is where a normal person quits. Options: a guided install page with screenshots,
  or a bookmarklet, or lean on ESPN league-ID sync for people who won't install anything.
- [ ] **3.2 A genuinely good no-bridge manual mode.** Clicking players off as they go must feel
  first-class, not like the fallback — most testers will never wire the bridge.
- [ ] **3.3 Demo / sandbox draft.** Let someone try the whole thing against a simulated room without
  waiting for a real draft. The mock machinery already exists in `icm/work/mc_research/`.
- [ ] **3.4 Explain the jargon in-app.** VOLS, VONA, `safe→#19 (81%)`, PUNT READ, DART, COLD are
  opaque to anyone who didn't build them. Tooltips or a one-screen glossary.
- [ ] **3.5 First-run checklist** so a new user knows what's required before draft day.

---

## PHASE 4 — data freshness and ops

- [ ] **4.1 The board is hand-built.** `run_all.py` is run manually and the outputs are committed
  CSVs; `nflreadpy` isn't even installed in production. Fine for one draft I babysit — not for other
  people, and impossible for anything weekly. Needs a scheduled refresh job.
- [ ] **4.2 Extend the snapshot ritual** (`tools/weekly_snapshot.py`, `data/snapshots/`) into that
  automated job rather than writing a second thing.
- [ ] **4.3 Error visibility.** When it breaks for a stranger, nobody tells me. Minimum: catch and
  surface failures in-app instead of a Streamlit stack trace.

---

## PHASE 5 — proof (this is what "polished" actually means)

- [ ] **5.1 League-shape tests.** 18 suites / 339 checks exist and **not one runs a non-default
  league** — every test assumes 12 teams and my roster shape. Parametrize the core suites over
  superflex, 10-team, and no-kicker. This is the test that would have caught 1.2.
- [ ] **5.2 Someone else drafts with it, start to finish, while I watch and say nothing.** Every real
  bug in this project came from a live mock, not from tests (L47 passed 195 checks and died in a
  mock). Cheapest, highest-value item on this whole list.
- [ ] **5.3 Write down what broke** in `icm/reference/lessons.md`, same as always.

---

## PHASE 6 — the season features (waivers / start-sit / trades)

These read like three features. They're really **one missing layer plus three thin views on top**,
and the layer is the whole job:

- [ ] **6.1 Weekly data layer** — in-season stats each week, rest-of-season projections that update,
  injury/usage deltas. The draft board is a *preseason snapshot*; none of it refreshes. Nothing in
  this phase is possible before this exists.
- [ ] **6.2 League roster state** — who owns whom, all season. The bridge reads a *draft*, then stops.
  Waivers and trades are meaningless without knowing every team's roster.
- [ ] **6.3 Start/sit** — cheapest and most useful first: my roster × this week's matchup × the
  existing floor/ceiling machinery. Ship this by **Sept 9** if anything ships.
- [ ] **6.4 Waiver suggester** — free-agent pool × rest-of-season value × *my specific holes*. Needs
  6.1 + 6.2.
- [ ] **6.5 Trade analyzer/suggester** — hardest and last: two-sided roster value, positional scarcity
  on both sides, remaining schedule, and a plausibility read on whether the other manager says yes.

**Sequencing call:** 6.1 and 6.2 are the real cost. Build them once, then 6.3 → 6.4 → 6.5 come fast.
Trying to ship all three by Week 1 means shipping three broken things.

---

## Before charging money — legal/business gate (unchanged, still true)

Free testing with friends is fine. Money changes all of this.
- [ ] **Get Dad in the loop** — Stripe needs someone 18+ and probably an LLC; a 14-year-old can't take
  payments or sign a data license.
- [ ] **Licensed data can't ship in a paid product as-is:**
  - FantasyPros **ECR + ADP** (`load_ecr.py`, `load_fp_adp.py`) — licensed.
  - Vegas totals from **firstdown.studio** — scraped/gray-area.
  - **espn-api** live sync — unofficial endpoints, against ESPN ToS for commercial use.
  - Paths: (a) own the projections (hardest, the real moat — the modeling is already here),
    (b) license them, or (c) bring-your-own-CSV (fastest legal path, weakest product).
- [ ] Metering / bring-your-own-key (same as 2.2, but mandatory once it's paid).

---

## Needs you (I can't do these)

- [ ] Check/set Cloud secrets — `app_password` or the `[auth]` block (Phase 2.1). **Do this first.**
- [ ] Wire Google sign-in if not done: Google Cloud OAuth client → `[auth]` block
  (checklist in `.streamlit/secrets.toml.example`).
- [ ] Pick the testers — 2 or 3 people, ideally in leagues that are *not* shaped like mine, because
  those are the ones who'll find Phase 1 bugs.
- [ ] Decide Phase 0 (A or B). Everything downstream branches on it.

---

## Recently done

- [x] First live draft, Aug 7, 2026 — the whole stack held up under real conditions
- [x] L52–L55 advisor grounding chain (wheel referent, horizon, MY PICKS, rest-of-draft lookahead)
- [x] L56 QB sack shrinkage (`K_SACK=768`); L57 retraction lesson; L58 bridge league-shape latch
- [x] ENTANGLEMENT research blueprint + preregistration
- [x] Google sign-in + allow-list + branded login screen (`auth.py`)
- [x] Custom-scoring "decipher" block, per-user saved setup, mobile pass, brand lockup
