# Install Fantasy Analyzer on someone else's computer

Every step below was run end-to-end on a clean clone (macOS, Aug 16 2026) before it was written.
Where a step has a trap, the trap is called out.

**Time:** ~15 minutes. **Disk:** ~51 MB repo + ~400 MB for the Python packages.

---

## Before you start — is a local install actually what you want?

| Route | Effort | Who pays for the AI | Use when |
|---|---|---|---|
| **Share the Cloud URL** | 0 min | **You do** | They just want to look. Requires the app be password/Google gated first. |
| **Local install** (this doc) | ~15 min | They do (own key) | They want to really use it, in their own draft. |
| **They deploy their own** free Streamlit Cloud from the public repo | ~20 min | They do | They want it on their phone at their draft. |

The repo is **public** — `https://github.com/andredagoat23/fantasy-analyzer` — so they don't need a
GitHub account or any access from you to clone it.

---

## Part A — prerequisites

- [ ] **A1. Install Python 3.12.**
  **This is the step that breaks.** macOS ships Python **3.9.6**, and Streamlit needs **3.10+**. If
  they use the built-in `python3`, the install dies with a confusing wall of version numbers ending
  in `No matching distribution found for streamlit==1.59.1`. Verified — that is exactly what happens.
  - **Mac:** install [Homebrew](https://brew.sh), then:
    ```bash
    brew install python@3.12
    ```
  - **Windows:** download the 3.12 installer from python.org and **check "Add Python to PATH".**
- [ ] **A2. Confirm the right Python is there.** Must print 3.12.x, not 3.9:
  ```bash
  python3.12 --version
  ```
- [ ] **A3. Install git** if they don't have it (Mac: `xcode-select --install`; Windows: git-scm.com).

---

## Part B — install

- [ ] **B1. Clone the repo.**
  ```bash
  git clone https://github.com/andredagoat23/fantasy-analyzer.git
  ```
- [ ] **B2. Go into it.**
  ```bash
  cd fantasy-analyzer
  ```
- [ ] **B3. Make the virtual environment — name the version explicitly.**
  Do **not** use plain `python3` here; on a Mac that grabs 3.9 and everything downstream fails.
  ```bash
  python3.12 -m venv .venv
  ```
  *(Windows: `py -3.12 -m venv .venv`)*
- [ ] **B4. Install the app's packages.** Takes 1-2 minutes.
  ```bash
  .venv/bin/pip install -r requirements.txt
  ```
  *(Windows: `.venv\Scripts\pip install -r requirements.txt`)*
  Use `requirements.txt`, **not** `requirements-pipeline.txt` — that second one is only for
  rebuilding the player board from raw NFL data, and they don't need it.
- [ ] **B5. Check it landed.** Should print `streamlit 1.59.1 | pandas 3.0.3 | numpy 2.4.6`:
  ```bash
  .venv/bin/python -c "import streamlit,pandas,numpy,anthropic;print('streamlit',streamlit.__version__,'| pandas',pandas.__version__,'| numpy',numpy.__version__)"
  ```

---

## Part C — first run

- [ ] **C1. Start it.**
  ```bash
  .venv/bin/streamlit run app.py
  ```
  It opens `http://localhost:8501` in their browser automatically.
- [ ] **C2. Confirm the board loads.** Click **Enter the draft**. They should see the position
  scarcity strip, an empty roster, and **541 players**. *Verified working on a clean clone with no
  configuration at all.*
- [ ] **C3. Know what "no key" looks like.** Without an API key the advisor box says *"Add
  `ANTHROPIC_API_KEY`… The computed pick above still works without it."* That's correct and expected
  — **all the Python math works with no key.** Only the AI chat is off. They can genuinely test the
  tool this way for free.
- [ ] **C4. Stop it** with `Ctrl-C` in the terminal. To start it again later, they only repeat C1.

---

## Part D — optional add-ons

### D1. Turn on the AI advisor
- [ ] They get **their own** Anthropic API key at `console.anthropic.com`. **Do not put your key on
      their machine** — it has no per-user limit and their usage lands on your bill.
- [ ] Create the file `.streamlit/secrets.toml` inside the project with one line:
      ```
      ANTHROPIC_API_KEY = "sk-ant-..."
      ```
- [ ] Restart the app. `.streamlit/secrets.toml` is gitignored, so it can never be committed.
- [ ] A full annotated template lives at `.streamlit/secrets.toml.example`.

### D2. Add a password (only if the machine is shared)
- [ ] Add `app_password = "something"` to the same file. **With no secrets file at all there is no
      login gate — the app opens straight to setup.** Fine on a personal laptop; not fine on a
      shared one.

### D3. Live draft sync — pick the right path FIRST

Which site is their draft on? This changes everything:

| Draft site | What's needed |
|---|---|
| **Sleeper** | **Nothing.** No extension, no Firebase — the app polls Sleeper's public API directly. Paste the draft ID and go. Skip the rest of D3. |
| **ESPN** | Tampermonkey + a working Firebase mailbox. Steps below. |
| **Yahoo / other** | No live sync. Use manual mode (click players off) — it works fine. |

#### ESPN path

**Mailbox status: WORKING as of this check** — read and write both return 200, and it currently
holds **192 picks** (your completed Aug 7 draft). It was returning `401 Permission denied` earlier
today; Firebase test-mode rules expire ~30 days after the database is created, so expect this to
happen again and re-check before any draft.

- [ ] **0a. Make the rules permanent** so it can't expire mid-season. Firebase console → your
  project → **Build → Realtime Database → Rules**. If the rule contains a timestamp, replace it:
  ```json
  { "rules": { ".read": true, ".write": true } }
  ```
  Press **Publish**.
- [ ] **0b. CLEAR THE MAILBOX before their draft.** It still holds all 192 picks from Aug 7. If you
  don't clear it, the app will load a completed draft the moment it connects and every player will
  show as taken. From the ESPN page console: `FAB.clear()`. Or:
  ```bash
  curl -X DELETE "https://fantasy-analyzer-3741d-default-rtdb.firebaseio.com/draft.json"
  ```
- [ ] **0c. Give them their own database** (recommended, ~10 min) so you don't share one mailbox:
  console.firebase.google.com → **Add project** → skip Analytics → **Build → Realtime Database →
  Create Database** → pick a region → **Start in test mode**, then immediately apply the permanent
  rules from 0a. Copy the URL shown at the top. Sharing yours means **if you both draft at the same
  time you see each other's picks**, since everything reads the same `/draft.json` path.

- [ ] **1. Install the Tampermonkey extension** from their browser's extension store
      (Chrome/Edge/Firefox/Safari).
- [ ] **2. Tampermonkey dashboard → the `+` tab** ("Create a new script").
- [ ] **3. Select the template and delete it**, then paste in the full contents of
      `browser-bridge/espn-draft-bridge.user.js`.
- [ ] **4. Set the mailbox — line 17.** This is the line that matters:
      ```js
      const BRIDGE_URL = 'https://THEIR-project-default-rtdb.firebaseio.com';
      ```
- [ ] **5. Optional — line 20**, their **exact** ESPN team name, so their own picks auto-fill their
      roster: `const MY_TEAM = 'Their Team Name';` (leave `''` and pick the team in the app instead).
- [ ] **6. Save** with Cmd-S / Ctrl-S, and confirm the script shows as **enabled** in the dashboard.
- [ ] **7. Point the app at the same mailbox** — add to their `.streamlit/secrets.toml`:
      ```
      [bridge]
      url = "https://THEIR-project-default-rtdb.firebaseio.com"
      ```
      Restart the app. The URL in the userscript and the URL in secrets must match exactly.

#### Test the pipe — do this BEFORE draft day, no draft required

- [ ] **8.** Open any ESPN fantasy page (`fantasy.espn.com`). The **"FA Bridge"** badge appears
      bottom-right and now **probes the mailbox on load** — it should read
      `idle — open your draft room · 🟢 mailbox OK (<project>)`. A red badge names the exact problem
      (`🔴 mailbox DENIED — Firebase rules expired…` / `🔴 mailbox not found (404) — BRIDGE_URL on
      line 17 is wrong`). No badge at all = the script didn't load; re-check step 6.
- [ ] **8b.** Re-probe any time with `FAB.check()` in the console.
- [ ] **9.** Press **F12 → Console**, type `FAB.test()` and hit Enter. It fires one fake pick.
- [ ] **10.** In the app's draft board: **"browser bridge · 1 pick received"**, and
      **Bijan Robinson** disappears from the board within ~4 seconds.
- [ ] **11.** Reset with `FAB.clear()`.
- [ ] **12. If nothing arrives,** check the mailbox directly — this tells you which half is broken:
      ```bash
      curl -s "https://THEIR-project-default-rtdb.firebaseio.com/draft.json"
      ```
      `Permission denied` = the rules (step 0). `null` = the script isn't sending. Real JSON with the
      pick in it = the script works and the app side is the problem.

#### Rehearse on a real ESPN mock draft

- [ ] **13.** The DOM parser is locked to ESPN's 2026 "Pick History" grid, and ESPN changes their UI
      between seasons. **Do one ESPN mock draft with the bridge running** — this is the only way to
      know it still parses. Console helpers: `FAB.dom()` (what the scraper sees), `FAB.ws()`
      (ESPN's websocket feed), `FAB.picks()` (what it's sending). Paste that output back to me if
      picks aren't landing and I'll fix the selectors.
- [ ] **14.** Set `DEBUG = false` (line 24) once it's working, to quiet the console.

### D4. ESPN sync
- [ ] Needs their league ID and browser cookies in `secrets.toml` (see the example file). Note this
      only reflects picks **after** a draft finalizes — it is not live.

---

## Part E — tell them this before they trust the numbers

Not bugs to fix today, but they'll get wrong answers without knowing:

- [ ] **The board is scored for *your* league.** Every number — value, VONA, floor, bust odds — comes
      from your ESPN custom scoring. If their league scores differently, the rankings are wrong for
      them. The AI reads their scoring as text and will *sound* like it adapted; the math underneath
      did not.
- [ ] **The roster shape is hardcoded** to 1QB/2RB/2WR/1TE/1FLEX/D-ST/K. Superflex, 2-QB, TE-premium
      or no-kicker leagues get wrong advice.
- [ ] **Player data is frozen at Aug 7, 2026.** Nothing refreshes on its own.
- [ ] Both of the first two are Phase 1 items in [TODO.md](TODO.md).

---

## Troubleshooting

| What they see | Cause | Fix |
|---|---|---|
| `No matching distribution found for streamlit==1.59.1` | Python 3.9 (macOS built-in) | Redo B3 with `python3.12 -m venv .venv` |
| `python3.12: command not found` | Homebrew/python.org install didn't finish | Redo A1, reopen the terminal |
| `ModuleNotFoundError: No module named 'streamlit'` | Ran `streamlit` outside the venv | Use the full path: `.venv/bin/streamlit run app.py` |
| `FileNotFoundError: value_board.csv` | Ran from the wrong folder | `cd` into `fantasy-analyzer` first |
| Advisor box shows "Add ANTHROPIC_API_KEY" | No key set | Expected — see C3. Do D1 to enable AI. |
| Port 8501 already in use | Another copy running | `.venv/bin/streamlit run app.py --server.port 8502` |
| App says "🟢 live · 0 picks received" forever | Mailbox 401, or the userscript isn't sending — **the green light lies** | Run the curl in D3 step 12 |
| No "FA Bridge" badge on ESPN | Script not enabled, or wrong site | Tampermonkey dashboard → check it's on; must be a `*.espn.com` page |
| `Permission denied` from curl | Firebase rules expired | D3 step 0 |
