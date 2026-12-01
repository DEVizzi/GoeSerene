"""Stdlib-only IST scheduling, strict 6:30 PM IST window gating, and GitHub pre-release staging for GeoSerene.

Used by:
- `.github/workflows/prerender_daily.yml` (off-peak pre-render + upload of `prerender-YYYY-MM-DD`).
- `.github/workflows/post.yml` (fast ~3s pre-check before installing Python/ffmpeg, hold window, download).
- `natGeo_bot.py` (`--prerender-only`, `--from-staged`, `--target-ist 18:30 --enforce-window`, YouTube `publishAt`).

Security:
- Strict allow-list regex on release tags (`^prerender-[0-9]{4}-[0-9]{2}-[0-9]{2}$`) and repo slug.
- `subprocess.run` argv list only (never `shell=True`); download destination checked against path traversal.
- Redacts credential-like tokens from any stderr/error output before printing.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DEFAULT_PUBLISH_IST = "18:30"       # 6:30 PM IST == 13:00 UTC
DEFAULT_EARLY_WINDOW_MIN = 255      # 4h 15m before 18:30 IST (14:15 IST / 08:45 UTC)
DEFAULT_LATE_WINDOW_MIN = 60        # 60m after 18:30 IST (19:30 IST / 14:00 UTC)
YT_MIN_SCHEDULE_LEAD_S = 900        # 15m buffer for native YouTube `publishAt`
MAX_BYTES = 256 * 1024 * 1024
REQUIRED_ASSETS = ("reel.mp4", "reel.json")

_SAFE_HHMM = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")
_SAFE_RFC3339 = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})$")
_SAFE_TAG = re.compile(r"^prerender-[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_SAFE_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_TOKEN_RE = re.compile(r"(?:AIza[0-9A-Za-z_\-]{12,}|EAA[0-9A-Za-z_\-]{16,}|IGAA[0-9A-Za-z_\-]{16,}|gh[pousr]_[0-9A-Za-z_]{16,})")


def _redact(text: Any) -> str:
    return _TOKEN_RE.sub("[REDACTED]", str(text or ""))[:400]


def parse_hhmm(value: str) -> tuple[int, int]:
    raw = str(value or "").strip()
    m = _SAFE_HHMM.match(raw)
    if not m:
        raise ValueError(f"invalid HH:MM time: {raw!r}")
    return int(m.group(1)), int(m.group(2))


def validate_rfc3339(value: str) -> str:
    raw = str(value or "").strip()
    if not _SAFE_RFC3339.match(raw):
        raise ValueError("publish_at must be an RFC3339 timestamp like YYYY-MM-DDTHH:MM:SSZ")
    dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return raw


def format_utc_rfc3339(ts: dt.datetime) -> str:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_today_str(now: dt.datetime | None = None) -> str:
    cur = now or dt.datetime.now(dt.timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=dt.timezone.utc)
    return cur.astimezone(dt.timezone.utc).strftime("%Y-%m-%d")


def ist_today_str(now: dt.datetime | None = None) -> str:
    cur = now or dt.datetime.now(dt.timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=dt.timezone.utc)
    return cur.astimezone(IST).strftime("%Y-%m-%d")


def target_datetime_ist(hhmm: str = DEFAULT_PUBLISH_IST, now: dt.datetime | None = None) -> dt.datetime:
    hour, minute = parse_hhmm(hhmm)
    cur = now or dt.datetime.now(dt.timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=dt.timezone.utc)
    return cur.astimezone(IST).replace(hour=hour, minute=minute, second=0, microsecond=0)


def evaluate_publish_window(
    hhmm: str = DEFAULT_PUBLISH_IST,
    early_min: int = DEFAULT_EARLY_WINDOW_MIN,
    late_min: int = DEFAULT_LATE_WINDOW_MIN,
    now: dt.datetime | None = None,
) -> tuple[str, dt.datetime, float]:
    """Returns `(status, target_ist, delta_s)` where `status` is `too_early | wait | now | too_late`."""
    cur = now or dt.datetime.now(dt.timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=dt.timezone.utc)
    cur_ist = cur.astimezone(IST)
    target_ist = target_datetime_ist(hhmm, now=cur_ist)
    delta_s = (target_ist - cur_ist).total_seconds()
    if delta_s > max(0, int(early_min)) * 60:
        return "too_early", target_ist, delta_s
    if delta_s > 0:
        return "wait", target_ist, delta_s
    if delta_s >= -max(0, int(late_min)) * 60:
        return "now", target_ist, delta_s
    return "too_late", target_ist, delta_s


def next_youtube_publish_at(
    hhmm: str = DEFAULT_PUBLISH_IST,
    min_lead_s: int = YT_MIN_SCHEDULE_LEAD_S,
    late_min: int = DEFAULT_LATE_WINDOW_MIN,
    now: dt.datetime | None = None,
) -> str | None:
    """Returns RFC3339 UTC timestamp for YouTube native `publishAt` targeting `hhmm` IST, or `None` if live now."""
    cur = now or dt.datetime.now(dt.timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=dt.timezone.utc)
    cur_ist = cur.astimezone(IST)
    today_target = target_datetime_ist(hhmm, now=cur_ist)
    delta_s = (today_target - cur_ist).total_seconds()
    if delta_s >= max(0, int(min_lead_s)):
        return format_utc_rfc3339(today_target)
    if delta_s >= -max(0, int(late_min)) * 60:
        return None
    return format_utc_rfc3339(today_target + dt.timedelta(days=1))


def next_prerender_date_ist(
    hhmm: str = DEFAULT_PUBLISH_IST,
    late_min: int = DEFAULT_LATE_WINDOW_MIN,
    now: dt.datetime | None = None,
) -> str:
    """Target IST date (`YYYY-MM-DD`) for the next upcoming 6:30 PM IST drop.

    - Before `19:30 IST` (`target + late_min`): returns **today's** IST date.
    - After `19:30 IST` (e.g. evening pre-render right after today's drop): returns **tomorrow's** IST date.
    """
    cur = now or dt.datetime.now(dt.timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=dt.timezone.utc)
    cur_ist = cur.astimezone(IST)
    today_target = target_datetime_ist(hhmm, now=cur_ist)
    cutoff = today_target + dt.timedelta(minutes=max(0, int(late_min)))
    if cur_ist > cutoff:
        return (cur_ist.date() + dt.timedelta(days=1)).isoformat()
    return cur_ist.date().isoformat()


def prerender_tag_for_date(ist_date: str) -> str:
    tag = f"prerender-{str(ist_date or '').strip()}"
    return validate_tag(tag)


def validate_tag(tag: str) -> str:
    clean = str(tag or "").strip()
    if not _SAFE_TAG.match(clean):
        raise ValueError(f"invalid prerender tag: {clean!r}")
    return clean


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sleep_until(
    target: dt.datetime,
    max_sleep_s: float | None = None,
    heartbeat_s: float = 900.0,
    label: str = "SCHEDULE",
    log: Callable[[str], Any] = print,
    sleep_fn: Callable[[float], Any] = time.sleep,
    now_fn: Callable[[], dt.datetime] | None = None,
) -> float:
    if target.tzinfo is None:
        target = target.replace(tzinfo=dt.timezone.utc)
    get_now = now_fn or (lambda: dt.datetime.now(dt.timezone.utc))
    remaining = (target - get_now()).total_seconds()
    if remaining <= 0:
        return 0.0
    if max_sleep_s is not None and remaining > max_sleep_s:
        raise ValueError(f"wait {remaining:.0f}s exceeds max_sleep_s {max_sleep_s:.0f}s")
    slept = 0.0
    step_cap = max(1.0, float(heartbeat_s))
    target_ist_s = target.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S IST")
    target_utc_s = format_utc_rfc3339(target)
    while remaining > 0:
        chunk = min(remaining, step_cap)
        mins, secs = divmod(int(remaining), 60)
        log(f"[{label}] Holding {mins}m {secs:02d}s until {target_ist_s} ({target_utc_s})...")
        sleep_fn(chunk)
        slept += chunk
        remaining = (target - get_now()).total_seconds()
    return slept


def _counts_for_day(state_path: Path, day_utc: str, day_ist: str) -> tuple[int, int]:
    """Counts `(ig_posts, yt_posts)` for `day_utc` / `day_ist` in `publish_state.json` (stdlib-only)."""
    if not state_path.is_file():
        return 0, 0
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0, 0
    if not isinstance(state, dict):
        return 0, 0

    def _matches_day(rec: dict[str, Any]) -> bool:
        d_utc = str(rec.get("date") or str(rec.get("ts") or "")[:10])
        d_ist = str(rec.get("ist_date") or "")
        return d_utc == day_utc or (bool(d_ist) and d_ist == day_ist)

    ig = sum(
        1 for r in (state.get("recent_reels") or [])
        if isinstance(r, dict) and r.get("instagram_url") and _matches_day(r)
    )
    yt_short = sum(
        1 for r in (state.get("recent_reels") or [])
        if isinstance(r, dict) and r.get("youtube_short_url") and _matches_day(r)
    )
    yt_long = sum(
        1 for v in (state.get("long_videos") or [])
        if isinstance(v, dict) and (v.get("youtube_url") or v.get("url")) and _matches_day(v)
    )
    yt_backfill = sum(
        1 for b in (state.get("backfilled_youtube") or [])
        if isinstance(b, dict) and _matches_day(b)
    )
    return ig, yt_short + yt_long + yt_backfill


def _gh_context() -> tuple[str, str, dict[str, str]] | None:
    gh = shutil.which("gh")
    repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
    pat = (os.environ.get("GH_TOKEN") or os.environ.get("GH_PAT") or "").strip()
    if not gh or not repo or not pat or not _SAFE_REPO.match(repo):
        return None
    return gh, repo, {**os.environ, "GH_TOKEN": pat}


def has_prerender_release(tag: str) -> bool:
    try:
        clean = validate_tag(tag)
    except ValueError:
        return False
    ctx = _gh_context()
    if ctx is None:
        return False
    gh, repo, env = ctx
    try:
        res = subprocess.run(
            [gh, "release", "view", clean, "--repo", repo, "--json", "assets"],
            env=env, capture_output=True, text=True, timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if res.returncode != 0:
        return False
    try:
        data = json.loads(res.stdout or "{}")
    except ValueError:
        return False
    names = {str(a.get("name") or "") for a in (data.get("assets") or []) if isinstance(a, dict)}
    return all(req in names for req in REQUIRED_ASSETS)


def delete_prerender_release(tag: str) -> bool:
    try:
        clean = validate_tag(tag)
    except ValueError:
        return False
    ctx = _gh_context()
    if ctx is None:
        return False
    gh, repo, env = ctx
    try:
        res = subprocess.run(
            [gh, "release", "delete", clean, "--repo", repo, "--yes", "--cleanup-tag"],
            env=env, capture_output=True, text=True, timeout=45, check=False,
        )
        return res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def upload_prerender_release(tag: str, mp4: Path, meta_json: Path, force: bool = False) -> str:
    clean = validate_tag(tag)
    ctx = _gh_context()
    if ctx is None:
        raise RuntimeError("gh CLI, GH_TOKEN, and valid GITHUB_REPOSITORY are required for pre-render upload")
    mp4_p = mp4.resolve()
    json_p = meta_json.resolve()
    if not mp4_p.is_file() or not (0 < mp4_p.stat().st_size <= MAX_BYTES):
        raise RuntimeError("pre-rendered reel.mp4 missing or size out of bounds")
    if not json_p.is_file() or json_p.stat().st_size <= 0:
        raise RuntimeError("pre-rendered reel.json missing or empty")
    if mp4_p.name != "reel.mp4" or json_p.name != "reel.json":
        raise RuntimeError("pre-render assets must be named reel.mp4 and reel.json")

    if force:
        delete_prerender_release(clean)

    gh, repo, env = ctx
    notes = f"Off-peak pre-rendered & QA-verified GeoSerene Reel (`{clean}`). Auto-deleted once published at 6:30 PM IST."
    res = subprocess.run(
        [
            gh, "release", "create", clean, str(mp4_p), str(json_p),
            "--repo", repo, "--prerelease", "--title", clean, "--notes", notes,
        ],
        env=env, capture_output=True, text=True, timeout=180, check=False,
    )
    if res.returncode != 0:
        detail = _redact(" ".join((res.stderr or res.stdout or "").split()))[:180]
        raise RuntimeError(f"pre-render release upload failed (exit {res.returncode}: {detail})")
    return clean


def download_prerender_release(tag: str, dest_dir: Path) -> tuple[Path, Path] | None:
    clean = validate_tag(tag)
    if not has_prerender_release(clean):
        return None
    ctx = _gh_context()
    if ctx is None:
        return None
    gh, repo, env = ctx
    dest = dest_dir.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    try:
        res = subprocess.run(
            [
                gh, "release", "download", clean,
                "--repo", repo,
                "--dir", str(dest),
                "--pattern", "reel.mp4",
                "--pattern", "reel.json",
                "--clobber",
            ],
            env=env, capture_output=True, text=True, timeout=180, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    mp4 = (dest / "reel.mp4").resolve()
    meta = (dest / "reel.json").resolve()
    if mp4.parent != dest or meta.parent != dest:
        return None
    if not mp4.is_file() or not meta.is_file() or mp4.stat().st_size <= 0 or meta.stat().st_size <= 0:
        return None
    return mp4, meta


def verify_staged_reel_bundle(mp4: Path, meta_json: Path | None = None) -> tuple[bool, str, dict[str, Any] | None]:
    """Verifies a pre-rendered `(reel.mp4, reel.json)` bundle and checks its SHA-256 integrity."""
    mp4_p = Path(mp4)
    meta_p = Path(meta_json) if meta_json is not None else mp4_p.with_suffix(".json")
    if not mp4_p.is_file():
        return False, "staged reel.mp4 not found", None
    size = mp4_p.stat().st_size
    if not (0 < size <= MAX_BYTES):
        return False, f"staged reel.mp4 size out of bounds ({size} bytes)", None
    if not meta_p.is_file():
        return False, "staged reel.json not found", None
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"staged reel.json unreadable ({type(exc).__name__})", None
    if not isinstance(meta, dict):
        return False, "staged reel.json is not an object", None
    for req_k in ("topic", "title", "narration", "ig_caption", "yt_description", "mp4_sha256"):
        if not meta.get(req_k):
            return False, f"staged reel.json missing required field '{req_k}'", None
    actual_sha = file_sha256(mp4_p)
    if actual_sha != str(meta.get("mp4_sha256") or "").strip():
        return False, "staged reel.mp4 SHA-256 checksum mismatch", None
    return True, f"verified '{meta['topic']}' ({size / (1024 * 1024):.1f} MB, sha256 ok)", meta


def _emit_github_outputs(kv: dict[str, str]) -> None:
    for k, v in kv.items():
        print(f"{k}={v}", flush=True)
    gh_out = (os.environ.get("GITHUB_OUTPUT") or "").strip()
    if gh_out:
        with Path(gh_out).open("a", encoding="utf-8") as fh:
            for k, v in kv.items():
                fh.write(f"{k}={v}\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="GeoSerene IST schedule & pre-render CLI (stdlib-only)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_gate = sub.add_parser("check-daily", help="fast duplicate guard + strict 6:30 PM IST window check")
    p_gate.add_argument("--state-file", default="publish_state.json")
    p_gate.add_argument("--target-ist", default=DEFAULT_PUBLISH_IST)
    p_gate.add_argument("--early-window-min", type=int, default=DEFAULT_EARLY_WINDOW_MIN)
    p_gate.add_argument("--late-window-min", type=int, default=DEFAULT_LATE_WINDOW_MIN)
    p_gate.add_argument("--bypass-window", action="store_true")
    p_gate.add_argument("--force", action="store_true")

    p_wait = sub.add_parser("wait-daily", help="sleep cleanly until target_ist - lead_seconds")
    p_wait.add_argument("--target-ist", default=DEFAULT_PUBLISH_IST)
    p_wait.add_argument("--early-window-min", type=int, default=DEFAULT_EARLY_WINDOW_MIN)
    p_wait.add_argument("--late-window-min", type=int, default=DEFAULT_LATE_WINDOW_MIN)
    p_wait.add_argument("--lead-seconds", type=int, default=180)

    p_chk = sub.add_parser("check-prerender", help="check if next IST target date already has a pre-render release")
    p_chk.add_argument("--state-file", default="publish_state.json")
    p_chk.add_argument("--target-ist", default=DEFAULT_PUBLISH_IST)
    p_chk.add_argument("--date", default="", help="optional explicit YYYY-MM-DD IST date")

    p_up = sub.add_parser("upload-prerender", help="upload verified reel.mp4 + reel.json to prerender-YYYY-MM-DD")
    p_up.add_argument("--mp4", required=True)
    p_up.add_argument("--tag", required=True)
    p_up.add_argument("--force", action="store_true")

    p_dl = sub.add_parser("download-prerender", help="download & verify prerender-YYYY-MM-DD into --dest-dir")
    p_dl.add_argument("--dest-dir", required=True)
    p_dl.add_argument("--tag", default="")
    p_dl.add_argument("--target-ist", default=DEFAULT_PUBLISH_IST)

    p_del = sub.add_parser("delete-prerender", help="delete prerender-YYYY-MM-DD release and tag")
    p_del.add_argument("--tag", required=True)

    a = ap.parse_args(argv)
    now = dt.datetime.now(dt.timezone.utc)

    if a.cmd == "check-daily":
        t_utc = utc_today_str(now)
        t_ist = ist_today_str(now)
        ig_cnt, yt_cnt = _counts_for_day(Path(a.state_file), t_utc, t_ist)
        status, target_ist, delta_s = evaluate_publish_window(
            a.target_ist, a.early_window_min, a.late_window_min, now=now,
        )
        should_run = True
        reason = f"window_{status}"
        if not a.force and ig_cnt >= 1 and yt_cnt >= 1:
            should_run = False
            reason = "already_published_both_today"
        elif not a.bypass_window and status in ("too_early", "too_late"):
            should_run = False
            reason = f"outside_ist_window_{status}"
        tag = prerender_tag_for_date(t_ist)
        has_pre = has_prerender_release(tag) if should_run else False
        _emit_github_outputs({
            "should_run": "true" if should_run else "false",
            "reason": reason,
            "window_status": status,
            "now_ist": now.astimezone(IST).strftime("%Y-%m-%dT%H:%M:%S+05:30"),
            "target_ist": target_ist.strftime("%Y-%m-%dT%H:%M:%S+05:30"),
            "target_utc": format_utc_rfc3339(target_ist),
            "delta_s": str(int(round(delta_s))),
            "ig_today": str(ig_cnt),
            "yt_today": str(yt_cnt),
            "prerender_tag": tag,
            "has_prerender": "true" if has_pre else "false",
            "is_sunday_utc": "true" if now.weekday() == 6 else "false",
        })
        return 0

    if a.cmd == "wait-daily":
        status, target_ist, delta_s = evaluate_publish_window(
            a.target_ist, a.early_window_min, a.late_window_min, now=now,
        )
        if status == "too_early":
            print(f"[SCHEDULE] Too early ({delta_s / 60:.1f}m before {a.target_ist} IST); refusing long wait.", flush=True)
            return 2
        if status == "too_late":
            print(f"[SCHEDULE] Too late ({-delta_s / 60:.1f}m past {a.target_ist} IST); skipping.", flush=True)
            return 0
        wake_at = target_ist.astimezone(dt.timezone.utc) - dt.timedelta(seconds=max(0, int(a.lead_seconds)))
        max_wait = (max(0, int(a.early_window_min)) + 5) * 60
        sleep_until(wake_at, max_sleep_s=max_wait, label="DAILY HOLD")
        return 0

    if a.cmd == "check-prerender":
        if a.date.strip():
            target_date = a.date.strip()
        else:
            target_date = next_prerender_date_ist(a.target_ist, now=now)
            ig_cnt, yt_cnt = _counts_for_day(Path(a.state_file), target_date, target_date)
            if ig_cnt >= 1 and yt_cnt >= 1:
                target_date = (dt.date.fromisoformat(target_date) + dt.timedelta(days=1)).isoformat()
        tag = prerender_tag_for_date(target_date)
        exists = has_prerender_release(tag)
        _emit_github_outputs({
            "target_date_ist": target_date,
            "prerender_tag": tag,
            "exists": "true" if exists else "false",
        })
        return 0

    if a.cmd == "upload-prerender":
        mp4 = Path(a.mp4).resolve()
        ok, reason, _ = verify_staged_reel_bundle(mp4)
        if not ok:
            print(f"[PRERENDER FAIL] refusing to upload invalid bundle: {reason}", file=sys.stderr, flush=True)
            return 2
        tag = upload_prerender_release(a.tag, mp4, mp4.with_suffix(".json"), force=bool(a.force))
        print(f"[PRERENDER UPLOADED] release tag `{tag}` ({reason})", flush=True)
        return 0

    if a.cmd == "download-prerender":
        tag = a.tag.strip() or prerender_tag_for_date(ist_today_str(now))
        found = "false"
        mp4_out = ""
        res = download_prerender_release(tag, Path(a.dest_dir))
        if res is not None:
            mp4_p, _ = res
            ok, reason, _ = verify_staged_reel_bundle(mp4_p)
            if ok:
                found = "true"
                mp4_out = str(mp4_p)
                print(f"[PRERENDER READY] `{tag}` -> {mp4_p} ({reason})", flush=True)
            else:
                print(f"[PRERENDER INVALID] `{tag}` discarded: {reason} (will render fresh)", flush=True)
        else:
            print(f"[PRERENDER MISS] no release `{tag}` found (will render fresh)", flush=True)
        _emit_github_outputs({
            "has_staged": found,
            "staged_mp4": mp4_out,
            "prerender_tag": tag,
        })
        return 0

    if a.cmd == "delete-prerender":
        deleted = delete_prerender_release(a.tag)
        print(f"[PRERENDER DELETE] `{a.tag}`: {deleted}", flush=True)
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
