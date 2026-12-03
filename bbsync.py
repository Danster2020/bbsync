# /// script
# requires-python = ">=3.10"
# dependencies = ["playwright>=1.45", "requests>=2.31"]
# ///
"""
bbsync — download every file from your Blackboard Learn courses.

You log in yourself in a real browser window (SSO / MFA all work); the script
then reuses that session to walk each course through Blackboard's REST API and
saves attachments (PDFs, slides, docs, ...) into a folder tree that mirrors the
course structure. Already-downloaded files are skipped, so it is safe to run
again and again (e.g. on a schedule).

Usage:
  uv run bbsync.py --url https://yourschool.blackboard.com --login   # first time
  uv run bbsync.py --url https://yourschool.blackboard.com           # sync
  uv run bbsync.py --url ... --list                                  # list courses
  uv run bbsync.py --url ... --course "Statistics" --ext pdf,pptx    # filter
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

import requests
from playwright.sync_api import APIRequestContext, BrowserContext, sync_playwright

HOME = Path.home() / ".bbsync"
PROFILE_DIR = HOME / "browser-profile"
COOKIES_PATH = HOME / "session-cookies.json"  # session cookies Chrome would otherwise drop on close
API = "/learn/api/public/v1"
FOLDER_HANDLERS = {"resource/x-bb-folder", "resource/x-bb-lesson", "resource/x-bb-module-page"}
LINK_RE = re.compile(r'(?:href|src|data-bbfile)\s*=\s*"([^"]*bbcswebdav[^"]*)"', re.I)


def log(msg: str) -> None:
    print(msg, flush=True)


WINDOWS = os.name == "nt"
# names Windows refuses as files/folders, whatever the extension
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_name(name: str, limit: int = 120) -> str:
    name = html.unescape(name or "untitled")
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(" .")
    name = (name or "untitled")[:limit].strip(" .") or "untitled"
    if name.split(".")[0].upper() in RESERVED:
        name = "_" + name
    return name


def fs(p: Path) -> Path:
    """On Windows, use the \\\\?\\ prefix so deep course folders can pass the 260-character limit."""
    if WINDOWS:
        s = str(p.resolve())
        if not s.startswith("\\\\?\\"):
            return Path("\\\\?\\UNC\\" + s[2:] if s.startswith("\\\\") else "\\\\?\\" + s)
    return p


class Blackboard:
    def __init__(self, base_url: str, req: APIRequestContext):
        self.base = base_url.rstrip("/")
        self.req = req

    def get(self, path: str, params: dict | None = None) -> dict:
        url = path if path.startswith("http") else self.base + path
        for attempt in range(4):
            r = self.req.get(url, params=params)
            if r.status == 429:
                time.sleep(2 ** attempt)
                continue
            if r.status in (401, 403):
                raise PermissionError(f"{r.status} for {path}")
            if not r.ok:
                raise RuntimeError(f"HTTP {r.status} for {path}: {r.text()[:200]}")
            return r.json()
        raise RuntimeError(f"Rate limited on {path}")

    def paged(self, path: str, params: dict | None = None):
        data = self.get(path, params)
        while True:
            yield from data.get("results", [])
            nxt = (data.get("paging") or {}).get("nextPage")
            if not nxt:
                return
            data = self.get(nxt)

    def me(self) -> dict:
        return self.get(f"{API}/users/me")

    def courses(self, user_id: str) -> list[dict]:
        out = []
        for m in self.paged(f"{API}/users/{user_id}/courses", {"expand": "course"}):
            c = m.get("course") or {}
            if c:
                out.append(c)
        return out

    def contents(self, course_id: str, parent_id: str | None = None):
        path = f"{API}/courses/{course_id}/contents"
        if parent_id:
            path += f"/{parent_id}/children"
        try:
            yield from self.paged(path)
        except PermissionError:
            return  # hidden / not yet released folder

    def attachments(self, course_id: str, content_id: str) -> list[dict]:
        try:
            return list(self.paged(f"{API}/courses/{course_id}/contents/{content_id}/attachments"))
        except (PermissionError, RuntimeError):
            return []


class Syncer:
    def __init__(self, bb: Blackboard, http: requests.Session, out: Path,
                 exts: set[str] | None, dry: bool, delay: float):
        self.bb, self.http, self.out, self.exts, self.dry, self.delay = bb, http, out, exts, dry, delay
        self.manifest_path = out / ".bbsync-manifest.json"
        self.manifest: dict = (
            json.loads(self.manifest_path.read_text()) if self.manifest_path.exists() else {}
        )
        self.new = self.skipped = self.failed = 0

    def save_manifest(self) -> None:
        if not self.dry:
            self.out.mkdir(parents=True, exist_ok=True)
            self.manifest_path.write_text(json.dumps(self.manifest, indent=1))

    def wanted(self, filename: str) -> bool:
        if not self.exts:
            return True
        return Path(filename).suffix.lower().lstrip(".") in self.exts

    def download(self, key: str, url: str, dest_dir: Path, filename: str) -> None:
        filename = safe_name(filename, 180)
        if not self.wanted(filename):
            return
        dest = dest_dir / filename
        if key in self.manifest and fs(Path(self.manifest[key])).exists():
            self.skipped += 1
            return
        if self.dry:
            log(f"  would download  {dest.relative_to(self.out)}")
            self.new += 1
            return
        try:
            fs(dest_dir).mkdir(parents=True, exist_ok=True)
            if fs(dest).exists() and str(dest) not in self.manifest.values():
                dest = dest.with_name(f"{dest.stem} ({key[-6:]}){dest.suffix}")
            self.fetch_to_file(url, dest)
            self.manifest[key] = str(dest)
            self.new += 1
            log(f"  ↓ {dest.relative_to(self.out)}")
            if self.new % 10 == 0:
                self.save_manifest()
        except Exception as e:  # noqa: BLE001
            self.failed += 1
            log(f"  ✗ {filename}: {e}")

    def fetch_to_file(self, url: str, dest: Path) -> None:
        """Stream to disk (big zips no longer sit in memory), with a polite pause and retries."""
        dest = fs(dest)
        part = dest.with_name(dest.name + ".part")
        last_err: Exception | None = None
        for attempt in range(4):
            time.sleep(self.delay * (1 if attempt == 0 else 2 ** attempt * 2))
            try:
                with self.http.get(url, stream=True, timeout=(20, 120)) as r:
                    if r.status_code in (429, 500, 502, 503, 504):
                        raise RuntimeError(f"HTTP {r.status_code}")
                    if r.status_code in (401, 403):
                        raise PermissionError(f"HTTP {r.status_code} (no access or session expired)")
                    r.raise_for_status()
                    with open(part, "wb") as f:
                        for chunk in r.iter_content(1024 * 256):
                            f.write(chunk)
                part.replace(dest)
                return
            except PermissionError:
                part.unlink(missing_ok=True)
                raise
            except Exception as e:  # noqa: BLE001  network hiccup / server busy → retry
                part.unlink(missing_ok=True)
                last_err = e
                log(f"    retrying ({attempt + 1}/3) after: {e}")
        raise RuntimeError(f"gave up after retries: {last_err}")

    def sync_course(self, course: dict) -> None:
        cid = course["id"]
        name = safe_name(course.get("name") or course.get("courseId") or cid)
        log(f"\n▶ {name}")
        self.walk(cid, None, self.out / name, depth=0)

    def walk(self, cid: str, parent: str | None, folder: Path, depth: int) -> None:
        if depth > 15:
            return
        for item in self.bb.contents(cid, parent):
            handler = (item.get("contentHandler") or {}).get("id", "")
            title = safe_name(item.get("title", "untitled"))
            if item.get("hasChildren") or handler in FOLDER_HANDLERS:
                self.walk(cid, item["id"], folder / title, depth + 1)
                # folders can also carry a body with links; fall through
            for att in self.bb.attachments(cid, item["id"]):
                url = f"{self.bb.base}{API}/courses/{cid}/contents/{item['id']}/attachments/{att['id']}/download"
                self.download(f"att:{att['id']}", url, folder, att.get("fileName") or title)
            # files linked/embedded inside the item's HTML body
            for href in set(LINK_RE.findall(item.get("body") or "")):
                href = html.unescape(href)
                url = urljoin(self.bb.base + "/", href)
                fname = unquote(Path(urlparse(url).path).name) or title
                self.download(f"link:{urlparse(url).path}", url, folder, fname)


def open_context(p, headless: bool) -> BrowserContext:
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    kw = dict(user_data_dir=str(PROFILE_DIR), headless=headless, accept_downloads=True)
    try:
        ctx = p.chromium.launch_persistent_context(channel="chrome", **kw)
    except Exception:  # Google Chrome not installed → bundled Chromium
        ctx = p.chromium.launch_persistent_context(**kw)
    if COOKIES_PATH.exists():
        try:
            ctx.add_cookies(json.loads(COOKIES_PATH.read_text()))
        except Exception:  # noqa: BLE001
            pass
    return ctx


def save_cookies(ctx: BrowserContext) -> None:
    COOKIES_PATH.write_text(json.dumps(ctx.cookies()))
    COOKIES_PATH.chmod(0o600)


def http_session(ctx: BrowserContext) -> requests.Session:
    """A plain HTTP session carrying the browser's Blackboard cookies."""
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0 (Macintosh) bbsync"
    for c in ctx.cookies():
        s.cookies.set(c["name"], c["value"], domain=c["domain"], path=c.get("path", "/"))
    return s


def logged_in(bb: Blackboard) -> dict | None:
    try:
        return bb.me()
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    # Windows consoles/pipes default to a legacy code page that can't print ↓ ✗ ▶ or å ä ö
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Download files from your Blackboard courses.")
    ap.add_argument("--url", required=True, help="Your Blackboard base URL, e.g. https://school.blackboard.com")
    ap.add_argument("--out", default=str(Path.home() / "Blackboard"), help="Download folder (default ~/Blackboard)")
    ap.add_argument("--login", action="store_true", help="Open a browser window so you can log in")
    ap.add_argument("--list", action="store_true", help="Only list your courses")
    ap.add_argument("--course", action="append", help="Only courses whose name/ID contains this (repeatable)")
    ap.add_argument("--ext", help="Only these file types, e.g. pdf,pptx,docx")
    ap.add_argument("--delay", type=float, default=1.0, help="Seconds to wait between downloads (default 1)")
    ap.add_argument("--dry-run", action="store_true", help="Show what would be downloaded")
    ap.add_argument("--json", action="store_true", help=argparse.SUPPRESS)  # machine-readable course list for the web UI
    args = ap.parse_args()

    base = args.url.rstrip("/")
    if not base.startswith("http"):
        base = "https://" + base

    with sync_playwright() as p:
        ctx = open_context(p, headless=not args.login)
        bb = Blackboard(base, ctx.request)

        user = logged_in(bb)
        if args.login or not user:
            if not args.login:
                log("Not logged in (or session expired). Re-run with --login.")
                ctx.close()
                return 2
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(base)
            log("A browser window opened. Log in to Blackboard there (SSO/MFA is fine).")
            log("Waiting for login to finish…")
            deadline = time.time() + 600
            while time.time() < deadline and not (user := logged_in(bb)):
                page.wait_for_timeout(2000)
            if not user:
                log("Timed out waiting for login.")
                ctx.close()
                return 2
            save_cookies(ctx)
            log("Logged in ✓  — the session is saved, future runs can be headless.")

        save_cookies(ctx)  # keep refreshed session cookies for the next run
        log(f"Hi {user.get('name', {}).get('given', user.get('userName', ''))}!")
        courses = bb.courses(user["id"])
        if args.course:
            needles = [c.lower() for c in args.course]
            courses = [
                c for c in courses
                if any(n in f"{c.get('name','')} {c.get('courseId','')}".lower() for n in needles)
            ]

        if args.list or (args.login and not args.course):
            for c in courses:
                log(f"  {c.get('courseId',''):<30} {c.get('name','')}")
            if args.json:
                slim = [{"id": c.get("id"), "courseId": c.get("courseId", ""), "name": c.get("name", "")} for c in courses]
                log("@@COURSES " + json.dumps(slim))
            if args.list:
                ctx.close()
                return 0

        exts = {e.strip().lower().lstrip(".") for e in args.ext.split(",")} if args.ext else None
        syncer = Syncer(bb, http_session(ctx), Path(args.out).expanduser(), exts, args.dry_run, args.delay)
        try:
            for c in courses:
                try:
                    syncer.sync_course(c)
                except Exception as e:  # noqa: BLE001
                    log(f"  ✗ course failed: {e}")
        finally:
            syncer.save_manifest()
            ctx.close()

        log(f"\nDone: {syncer.new} new, {syncer.skipped} already had, {syncer.failed} failed → {syncer.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
