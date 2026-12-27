"""Where the original files go: GitHub Release assets (default in Actions), a folder, or nowhere."""
from __future__ import annotations

import datetime as dt
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)


def asset_name(rec: dict) -> str:
    return f"{rec['sha256'][:20]}.{rec.get('file_kind') or 'bin'}"


class NoStore:
    def put(self, rec: dict, path: Path) -> str | None:
        return None

    def flush(self) -> None:
        pass


class DirStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def put(self, rec: dict, path: Path) -> str | None:
        dest = self.root / rec["commission"] / asset_name(rec)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            shutil.copyfile(path, dest)
        return str(dest)

    def flush(self) -> None:
        pass


class ReleaseStore:
    """One release per commission-month (GitHub caps a release at 1000 assets)."""

    def __init__(self, repo: str | None = None, batch: int = 10, budget_mb: float | None = None):
        # ARCHIVE_REPO: the public archive repo, when the job runs elsewhere (the India runner's private repo)
        self.repo = repo or os.environ.get("ARCHIVE_REPO") or os.environ["GITHUB_REPOSITORY"]
        self.batch = batch
        # Upload allowance for one run. The home connection behind the Mac runner uploads ~10 MB/min, far
        # slower than it downloads, so copies beyond this wait (record gets copy_pending) and the text archive
        # keeps moving. Env PDF_UPLOAD_MB_PER_RUN; 0 or unset = no limit.
        if budget_mb is None:
            budget_mb = float(os.environ.get("PDF_UPLOAD_MB_PER_RUN") or 0)
        self.budget = int(budget_mb * 2**20) if budget_mb else None
        # Upload count allowance for one run. All 12 hosted shards share one GITHUB_TOKEN quota of ~1,000
        # API calls an hour; on 27-Dec they spent it on uploads and the index job then failed on a 403.
        # Env PDF_UPLOAD_FILES_PER_RUN; 0 or unset = no limit.
        self.max_files = int(os.environ.get("PDF_UPLOAD_FILES_PER_RUN") or 0) or None
        self.files = 0
        self.rate_limited = False  # set on GitHub's rate-limit answer: no more uploads this run
        self.spent = 0
        self.skipped = 0
        self.stage = Path(tempfile.mkdtemp(prefix="pdfstage-"))
        self._lock = threading.Lock()
        self._queued: dict[str, list[Path]] = {}
        self._known_tags: set[str] = set()
        self.uploaded = 0
        self.retry_waits = (5, 20)  # seconds before retrying an upload whose release isn't visible yet
        self.failed: list[str] = []

    def _tag(self, rec: dict) -> str:
        ym = (rec.get("order_date") or "")[:7] or dt.date.today().strftime("%Y-%m")
        return f"pdf-{rec['commission']}-{ym}"

    def put(self, rec: dict, path: Path) -> str | None:
        """Queue the file for upload and return its future URL, or None when this run's upload allowance
        is used up (the caller marks the record copy_pending)."""
        size = path.stat().st_size
        with self._lock:
            if (self.rate_limited or (self.budget is not None and self.spent + size > self.budget)
                    or (self.max_files is not None and self.files >= self.max_files)):
                self.skipped += 1
                return None
            self.spent += size
            self.files += 1
        tag = self._tag(rec)
        name = asset_name(rec)
        staged = self.stage / tag / name
        staged.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, staged)
        with self._lock:
            q = self._queued.setdefault(tag, [])
            q.append(staged)
            ready = q if len(q) >= self.batch else None
            if ready:
                self._queued[tag] = []
        if ready:
            self._upload(tag, ready)
        return f"https://github.com/{self.repo}/releases/download/{tag}/{name}"

    def _gh(self, *args: str) -> subprocess.CompletedProcess:
        """Run the GitHub CLI. A missing or hung `gh` is reported as a failed call, never raised: losing an
        upload must not lose the slice's archive (20-Dec, first Mac slice: no `gh`, run aborted at flush)."""
        try:
            return subprocess.run(["gh", *args, "--repo", self.repo], capture_output=True, text=True, timeout=900)
        except (OSError, subprocess.TimeoutExpired) as e:
            return subprocess.CompletedProcess(["gh", *args], 127, "", f"gh unavailable: {e}")

    def _upload(self, tag: str, files: list[Path]) -> None:
        if self.rate_limited:
            self.failed += [str(f) for f in files]
            return
        if tag not in self._known_tags:
            if self._gh("release", "view", tag).returncode != 0:
                r = self._gh("release", "create", tag, "--title", tag, "--latest=false",
                             "--notes", "Original files of regulatory documents. Index: data/index/*.jsonl")
                if r.returncode != 0 and "already exists" not in r.stderr:
                    log.error("cannot create release %s: %s", tag, r.stderr.strip())
                    self.failed += [str(f) for f in files]
                    return
            self._known_tags.add(tag)
        r = self._gh("release", "upload", tag, *map(str, files), "--clobber")
        # a release created a moment ago can be invisible to the upload for a few seconds
        # (23-Dec: "upload to pdf-cerc-2016-06 failed: release not found" right after creating it)
        for wait in self.retry_waits:
            if r.returncode == 0 or "release not found" not in r.stderr:
                break
            time.sleep(wait)
            r = self._gh("release", "upload", tag, *map(str, files), "--clobber")
        if r.returncode != 0:
            if "rate limit" in r.stderr.lower():
                if not self.rate_limited:
                    log.warning("GitHub API rate limit reached: no more uploads this run, copies stay pending")
                self.rate_limited = True
            log.error("upload to %s failed: %s", tag, r.stderr.strip()[:500])
            self.failed += [str(f) for f in files]
        else:
            self.uploaded += len(files)
            for f in files:
                f.unlink(missing_ok=True)

    def flush(self) -> None:
        with self._lock:
            queued, self._queued = self._queued, {}
        for tag, files in queued.items():
            if files:
                self._upload(tag, files)


def replace_asset(repo: str, tag: str, path: Path, name: str | None = None, timeout: int = 3000) -> bool:
    """Swap a release asset without a window where it's missing on failure. `gh release upload --clobber`
    deletes the old asset first, so when the 281 MB search index upload died on the Mac's ~10 MB/min link
    (20-Dec 14:47) the release was left with no index at all. Upload under a temporary name, then delete
    the old asset and rename the new one. Returns True when the new asset is in place."""
    name = name or path.name
    part = path.with_name(name + ".part")
    path.replace(part)

    def gh(*args: str, t: int = 120) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=t)
        except (OSError, subprocess.TimeoutExpired) as e:
            return subprocess.CompletedProcess(["gh", *args], 124, "", str(e))

    try:
        r = gh("release", "upload", tag, str(part), "--clobber", "--repo", repo, t=timeout)
        if r.returncode != 0:
            log.error("upload of %s to %s failed; the previous asset stays: %s", name, tag, r.stderr.strip()[:300])
            return False
        r = gh("api", f"repos/{repo}/releases/tags/{tag}", "--jq", r'.assets[] | "\(.id) \(.name)"')
        ids = dict(line.split(" ", 1)[::-1] for line in r.stdout.split("\n") if " " in line)
        if name in ids:
            gh("api", "-X", "DELETE", f"repos/{repo}/releases/assets/{ids[name]}")
        if part.name not in ids:
            log.error("uploaded %s but can't find it on release %s", part.name, tag)
            return False
        ok = gh("api", "-X", "PATCH", f"repos/{repo}/releases/assets/{ids[part.name]}", "-f", f"name={name}").returncode == 0
        if not ok:
            log.error("could not rename %s to %s on release %s", part.name, name, tag)
        return ok
    finally:
        part.unlink(missing_ok=True)


def make(kind: str, path: str | None = None):
    if kind == "release":
        return ReleaseStore()
    if kind == "dir":
        return DirStore(path or "pdfs")
    return NoStore()
