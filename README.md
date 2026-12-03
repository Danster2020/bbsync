# bbsync — auto-download your Blackboard course files

Downloads every PDF, slide deck, doc etc. from your Blackboard Learn courses into
`~/Blackboard/<Course>/<Folder>/…`, mirroring the course structure. Re-running only
fetches new files.

> 🤖 This entire repository — code, web UI and docs — was made with [Claude](https://claude.ai) (Claude Code).

## How it works
1. `--login` opens a real browser window; **you** log in (school SSO / MFA work as usual).
2. The session is saved in `~/.bbsync/` (`%USERPROFILE%\.bbsync\` on Windows), so later runs are headless.
3. It walks each course via Blackboard's REST API and downloads attachments plus any
   files linked inside items. A manifest (`.bbsync-manifest.json`) remembers what's done.

Your password is never stored or seen by the script — only the browser's session cookie.

Works on **macOS, Windows and Linux**.

## Install
1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) — it fetches Python and the
   dependencies (Playwright, requests) automatically on first run.
   - macOS / Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`
   - Windows (PowerShell): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
2. A browser for logging in: **Google Chrome** is used if installed. Otherwise install Playwright's Chromium once:
   - macOS / Windows: `uv run --with playwright playwright install chromium`
   - Linux: `uv run --with playwright playwright install --with-deps chromium`

On Linux the login step needs a desktop session (a display) to show the browser window;
after that, syncing runs headless and works over SSH or from cron.

## Web UI
```bash
uv run bbsync_web.py
```
Opens http://127.0.0.1:8765 (only reachable from this computer). Enter your Blackboard URL,
click **Log in**, tick the courses you want (none ticked = all), then **Sync now**.
Auto-sync (hourly / 6h / daily) runs while the UI is open. Settings live in
`~/.bbsync/config.json`.

## Command line
```bash
uv run bbsync.py --url https://YOURSCHOOL.blackboard.com --login
```
```bash
uv run bbsync.py --url https://YOURSCHOOL.blackboard.com
```

Options:
- `--list` — just list your courses
- `--course "Calculus"` — only matching courses (repeatable)
- `--ext pdf,pptx` — only these file types
- `--out ~/Documents/School` — download folder (default `~/Blackboard`, i.e. `C:\Users\<you>\Blackboard` on Windows)
- `--delay 2` — seconds to wait between downloads (default 1)
- `--dry-run` — show what would be downloaded

When the session expires, it tells you to run `--login` again.
