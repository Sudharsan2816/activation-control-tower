# Demo guide: run Activation Control Tower on a laptop

This is a checklist for running the demo on a fresh laptop: set it up the day before, then start it on demo day.

## 0. What the laptop needs

| Laptop | What to use |
|---|---|
| **Windows 10/11** | Runs **natively** with the PowerShell scripts: see [Windows (native)](#windows-native) right below |
| **Linux** (Ubuntu/Debian/Fedora) | Works as is with the bash scripts (sections 1-3) |
| **macOS** | Mostly works. The `--watch` mode uses GNU `sed -i` and fails on macOS, so use the hidden-browser mode there |

## Windows (native)

The app itself (FastAPI, Playwright, SQLite) is plain Python and runs on Windows. `scripts\setup.ps1` and
`scripts\present.ps1` do the same as the bash scripts.

**Once:** install Python 3.10 or newer from https://www.python.org/downloads/ and tick **"Add python.exe to PATH"**.
Install Git from https://git-scm.com/download/win, or download the repository as a ZIP from GitHub.

Open **PowerShell** (not as admin) and run:
```powershell
git clone https://github.com/sudharsan2816/activation-control-tower.git
```
```powershell
cd activation-control-tower
```
```powershell
git checkout claude/amazing-gates-ndauaa
```
```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```
To start the demo (the robot's browser is hidden; three members are set up in about 10 s):
```powershell
powershell -ExecutionPolicy Bypass -File scripts\present.ps1
```
To start the demo and let the audience watch the robot click, slowed down:
```powershell
powershell -ExecutionPolicy Bypass -File scripts\present.ps1 watch
```
To stop it:
```powershell
powershell -ExecutionPolicy Bypass -File scripts\present.ps1 stop
```
### Clean run or fault-injected run, and the robot's typing speed

| Command | What you get |
|---|---|
| `scripts\present.ps1 watch` | **Clean run**: every provider behaves (no CAPTCHA, buttons as scripted, cards accepted) |
| `scripts\present.ps1 watch -Run faults` | **Fault-injected run**: after start-up every fault is injected, and the window prints what the robot detects, as it detects it |
| `scripts\inject.ps1 payment` | Inject **one** fault into a running demo, and watch it being detected. Also `decline`, `captcha`, `rename`, `unused`, `all`, and `clean` to undo them all |

**Easiest while presenting: the Admin page, http://127.0.0.1:8100/admin.** No commands needed:
- **Inject a fault now**: tick the faults you want (a failed charge, refused cards, CAPTCHA at login, renamed buttons,
  an unused service), choose the provider for each, press **Inject selected**.
- **How the providers behave**: tick or untick CAPTCHA at signup/login, renamed buttons and refused cards for each
  provider, press **Apply**. They stay that way until you change them. **Clean run** turns everything off.
- **Terminal**: updates every second with what the robot detects and does about each fault, with the seconds since you
  injected it. A CAPTCHA and a renamed button then wait for you in Hand-offs; a refused card in Problems.
`inject.ps1` does the same from the command line, and its lines appear in the page's terminal too.

Prefix each with `powershell -ExecutionPolicy Bypass -File`. The pace is set in the command:

| Option | Meaning | Default |
|---|---|---|
| `-TypeDelayMs 250` | the robot types every field key by key, 250 ms per key, so people can read it being filled in | 120 in `watch`, else 0 |
| `-SlowMoMs 600` | a pause before every click and key | 350 in `watch`, else 0 |
| `-CheckEveryS 30` | how often the robot checks each live account (how soon a failed charge is found) | 20; `watch`: 120, or 30 with `-Run faults` |

For example, a slow, visible, fault-injected run:
```powershell
powershell -ExecutionPolicy Bypass -File scripts\present.ps1 watch -Run faults -TypeDelayMs 250 -SlowMoMs 500
```
A good live talk: start the **clean** run, order a bundle and let people watch the fields fill in, then inject faults one by one
with `inject.ps1` and show each detection on the Ops pages. A CAPTCHA and a renamed button wait for **you** in Ops → Hand-offs.
On Linux the same options are `bash scripts/present.sh --watch --faults --type-delay 250 --slow-mo 500 --check-every 30`
and `bash scripts/inject.sh payment`.

To run the tests (should end with `72 passed`):
```powershell
.venv\Scripts\python -m pytest -q
```
The pages are the same as on Linux: http://127.0.0.1:8100/, `/ops` and `/sandbox`. Then follow
[section 4](#4-suggested-demo-flow-about-10-minutes). Logs are in `demo-data\logs\`; each program has a `.log` and an `.err.log`.

Windows notes:
- `-ExecutionPolicy Bypass` applies to that one command only. Windows blocks unsigned scripts by default; this changes no settings.
- The first time, Windows Firewall may ask about Python. Everything listens on 127.0.0.1 only, so **Cancel** is fine.
- To use Claude for AI decisions, add a line `ANTHROPIC_API_KEY=...` to `dev.env` in Notepad.
- `scripts\measure.sh` and `scripts\start.sh` are bash only. On Windows, use WSL2 for them.

The rest of this guide shows the Linux/WSL commands.

On Linux, macOS or WSL you also need:
- **Python 3.10 or newer** (tested on 3.13), plus `git` and `curl`
- Free ports **8100-8104**
- Internet the first time only (for packages and the Chromium download)

Windows with WSL2 instead of the native scripts (optional), in an **admin PowerShell**, then reboot:
```powershell
wsl --install -d Ubuntu
```
Then open the "Ubuntu" app and run everything below inside it.

Ubuntu/Debian/WSL only, to get the prerequisites:
```bash
sudo apt update && sudo apt install -y python3 python3-venv python3-pip git curl iproute2
```

## 1. One-time setup (do it TODAY, not on demo day)

```bash
git clone https://github.com/sudharsan2816/activation-control-tower.git
```
```bash
cd activation-control-tower
```
If this guide is not on `main` yet, switch to the branch that has it:
```bash
git checkout claude/amazing-gates-ndauaa
```
```bash
bash scripts/setup.sh
```
`setup.sh` creates `.venv`, installs the packages, downloads Chromium and writes `dev.env` with fresh random secrets. It takes a few minutes.

**If the robot's browser fails to start** with errors about missing libraries (`libnss3`, `libatk`...), install Chromium's system libraries once:
```bash
sudo .venv/bin/playwright install-deps chromium
```

Check that everything works (should end with `72 passed`):
```bash
source scripts/env.sh && pytest -q
```

### Optional: let a real AI model make the decisions
Without a key, offline rules pick renamed buttons and sort member messages, and the pages say so. To use Claude, add one line to `dev.env`:
```bash
echo "ANTHROPIC_API_KEY=your-key-here" >> dev.env
```
Or Groq: `GROQ_API_KEY=...`. Leave it out if you're not sure the venue's Wi-Fi is reliable: the offline rules need no network.

## 2. Dress rehearsal (today)

```bash
bash scripts/present.sh
```
It should finish with:
```
3 members, 7 of 7 services set up at 4 providers
Member side:  http://127.0.0.1:8100/
Operations:   http://127.0.0.1:8100/ops
Sandbox:      http://127.0.0.1:8100/sandbox
```
Open the three URLs in a browser, walk through section 4 once, then stop it:
```bash
bash scripts/present.sh stop
```

## 3. Demo day

```bash
cd activation-control-tower
```
Start fresh. Each start wipes the demo data and sets up three members (Daniel, Meera, ...) with the real robot, in about 10 seconds:
```bash
bash scripts/present.sh
```
Or, to let the audience **watch the robot click** in a visible, slowed-down browser (Linux, or Windows 11 with WSLg):
```bash
bash scripts/present.sh --watch
```
Open these three browser tabs:
- http://127.0.0.1:8100/ — **Member site**
- http://127.0.0.1:8100/ops — **Operations console**
- http://127.0.0.1:8100/sandbox — **Sandbox** (you play the providers)
- http://127.0.0.1:8100/admin — **Admin** (tick faults and CAPTCHAs, watch the robot detect them in a terminal)

When you're done:
```bash
bash scripts/present.sh stop
```

## 4. Suggested demo flow (about 10 minutes)

In this demo the robot checks every account every **20 s**, and the automatic-cancel notice is **60 s**. In production these are once a day and 7 days.

1. **Order a bundle** (Member site): pick services and order. Watch each setup step appear live. Then show the sign-in details.
2. **See the run** (Ops → Runs): open the run you just made and show its step-by-step screenshots. Card and password fields are blacked out.
3. **A monthly charge fails** (Sandbox → *Make a monthly charge fail* → *Fail the charge*). The robot is **not** told. Within about 20 s its scheduled check finds the failure, saves one new virtual card, and a *separate* check confirms the account is active again. Show it under Ops → Problems: *found → verified*.
4. **Provider refuses every card** (Sandbox → *Refuses every card* = On for Cinebox, then fail a Cinebox charge). The robot tries one new card, then **hands off to a person** instead of looping. Show *Needs a person* on the Ops overview. Turn the toggle off and press *Try another new card*.
5. **CAPTCHA** (Streamly has CAPTCHA on by default). Cancel a Streamly service from a member's page. If the robot meets a CAPTCHA, it pauses, and a hand-off appears in Ops → Hand-offs with a live view where **a person** solves it. Talking point: the project never solves or bypasses CAPTCHAs itself.
6. **Provider renames its buttons** (Sandbox → *Cancel buttons renamed* = On, then cancel a service). The AI (or offline rules) proposes which button replaced the old one, a person approves it in Hand-offs, and later cancels reuse it with no hand-off.
7. **Automatic cancellation** (Sandbox → *Make a service look unused*). The member gets a notice with a **Keep active** button. Press it on one service, and let the 60 s run out on another. Show it cancelled and confirmed by a separate check of the provider's page.
8. **Close with the numbers**: Ops overview, plus the *Results* section of `README.md`, which `scripts/measure.sh` measured.

## 5. If something goes wrong

| Symptom | Fix |
|---|---|
| `run first: bash scripts/setup.sh` | Setup wasn't run in this folder. Run it |
| `ports 8100-8104 are in use` | A previous demo is still running: `bash scripts/present.sh stop`. Otherwise find the process with `ss -ltnp \| grep 810` |
| A page doesn't load | Look at the logs: `tail -50 demo-data/logs/control_tower.log` (also `runner.log` and the provider logs in the same folder) |
| Robot runs fail with browser errors | `sudo .venv/bin/playwright install-deps chromium`, then start again |
| `ss: command not found` printed | Harmless warning (the port check is skipped). `sudo apt install iproute2` silences it |
| Windows: `port 810x is in use` | Run `present.ps1 stop` first. Otherwise `netstat -ano \| findstr :810` shows the PID; end it in Task Manager |
| Windows: nothing in the browser after start | Read `demo-data\logs\control_tower.err.log` and `runner.err.log` |
| Anything odd mid-demo | `bash scripts/present.sh` again: every start is a clean start |

## 6. Optional extras

```bash
bash scripts/measure.sh            # re-measure every scenario and rewrite README Results (about 3 min)
```
```bash
source scripts/env.sh && python -m evals.run           # score the offline AI rules
```
```bash
source scripts/env.sh && python -m evals.run --model   # same cases with Claude/Groq (needs a key)
```
