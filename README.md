# bbsync — auto-download your Blackboard course files

Downloads every PDF, slide deck, doc etc. from your Blackboard Learn courses into
`~/Blackboard/<Course>/<Folder>/…`, mirroring the course structure. Re-running only
fetches new files.

> 🤖 This entire repository — code, web UI and docs — was made with [Claude](https://claude.ai) (Claude Code).

## How it works
1. `--login` opens a real browser window; **you** log in (school SSO / MFA work as usual).
2. The session is saved in `~/.bbsync/browser-profile`, so later runs are headless.
3. It walks each course via Blackboard's REST API and downloads attachments plus any
   files linked inside items. A manifest (`.bbsync-manifest.json`) remembers what's done.

Your password is never stored or seen by the script — only the browser's session cookie.

## Web UI
```bash
uv run bbsync_web.py
```
Opens http://127.0.0.1:8765 (only reachable from this Mac). Enter your Blackboard URL,
click **Log in**, tick the courses you want (none ticked = all), then **Sync now**.
Auto-sync (hourly / 6h / daily) runs while the UI is open. Settings live in
`~/.bbsync/config.json`.

## Command line
Needs [uv](https://docs.astral.sh/uv/) (installs Playwright automatically). Uses Google
Chrome if installed; otherwise run once: `uv run --with playwright playwright install chromium`.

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
- `--out ~/Documents/School` — download folder (default `~/Blackboard`)
- `--dry-run` — show what would be downloaded

When the session expires, it tells you to run `--login` again.
