#!/usr/bin/env python3
"""
Collect a BFS snowball sample of Bluesky users and export analysis datasets.

Example (from this script's folder)
    python sample_bluesky_follow_network.py \
        --seed-users 25 --snowball-depth 2 \
        --max-discovery-follows-per-user 25 --max-posts-per-user 100

Rerunning against the same output directory resumes its saved seed date. Use a
new --output-dir for a new sample.

What this script does
1. Pick seed users.
   - Default seed frame is the previous complete UTC day from Jetstream.
   - Read events in that 24-hour window, extract top-level DIDs, deduplicate.
   - Randomly sample seed users from that fixed active-user set.
   - Optional --seed-actors can be used directly for testing/manual runs.
   - If Jetstream cannot replay from UTC 00:00, shift the 24-hour window to
     the first returned event time.
   - Cache parsed Jetstream DID events so an interrupted seed replay can resume.

2. Snowball from those seeds using textbook BFS.
   - Directed edge: source_did -> followed_user_did.
   - Seeds have bfs_depth = 0.
   - A FIFO frontier is expanded until --snowball-depth is reached.
   - Optional --max-discovery-follows-per-user caps follows explored per expanded user.

3. Fetch data for every collected BFS user that passes profile-count filters.
   - Profiles are fetched first for BFS candidates.
   - Users must have followersCount > --min-followers and postsCount > --min-posts.
   - Users failing those filters are kept in raw profile/status logs, but are
     excluded from final outputs and skip post/follow fetching.
   - Passing users get authored post text and outgoing follows fetched.
   - Final follow_edges.csv keeps only internal edges between passing users.
   - Final profile/post parquet files include only passing users.

Output files
The default --output-dir is data/bluesky_bfs_snowball_sample/ beside this script.
CSV files have headers; JSONL files contain one JSON object per line; DID text
files contain one DID per line.

Final analysis files (written after fetching or by --export-only):
  follow_edges.csv [CSV] - unique directed internal follows; columns
      source_did,target_did. Both users pass the profile-count filters.
  bluesky_profiles_descriptions.parquet [Parquet] - one row per selected user;
      columns did,description, using the latest collected profile.
  bluesky_posts.parquet [Parquet] - authored text posts by selected users;
      columns seq,createdAt,author,text,action,cid. seq is null and action is
      "create" because posts come from AppView rather than the firehose;
      author is a DID.
      Repeated fetches of the same post are deduplicated by URI or CID.

Discovery and resume files:
  jetstream_did_events_<seed-date>.jsonl [JSONL] - cached time_us,time,did
      events from the seed window; reconnects may repeat events.
  jetstream_window_<seed-date>.json [JSON] - requested/effective UTC windows,
      replay inputs, and completion/truncation flags.
  active_dids_<seed-date>.txt [text] - sorted unique active-user DIDs.
  seed_dids.txt [text] - selected seed DIDs.
  candidate_dids.txt [text] - unique BFS-discovered DIDs in discovery order.
  discovery_settings.json [JSON] - seed/BFS inputs used to validate reuse.
  snowball_nodes.csv [CSV] - did,bfs_depth,is_seed,discovered_from_did,
      discovery_order for each candidate.
  snowball_edges.csv [CSV] - captured_at,source_did,target_did,source_depth,
      target_depth for follows observed during BFS expansion.

Fetch and run records:
  profiles_raw.jsonl [JSONL] - append-only profile snapshots with counts,
      description, handle, timestamps, and the original AppView profile. Older
      interrupted runs may contain repeated DIDs; the final Parquet keeps one.
  posts_text.jsonl [JSONL] - captured_at,did,handle,uri,cid,created_at,
      indexed_at,text for fetched authored posts.
  outgoing_follows_edges.csv [CSV] - captured_at,source_did,source_handle,
      target_did,target_handle,target_display_name; targets may be external.
  collection_status.jsonl [JSONL] - append-only per-DID outcomes (complete,
      filtered_profile_counts, profile_missing, or fetch failures). The latest
      status and its recorded limits control resume.
  selected_dids.txt [text] - candidate DIDs passing current profile filters.
  manifest.json [JSON] - resolved inputs, output names, and stage summaries;
      written after --discover-only or after final exports.
  collection.log [text] - appended timestamped inputs and progress messages.

Final exports can be partial while fetching is incomplete. A selected user can
have a profile but no posts or outgoing edges if its fetch failed; check
collection_status.jsonl and, when present, manifest.json's fetch_summary before
analysis.

Important limitation
- The seed sample is random over active users observed in one UTC-day firehose
  window. The BFS-expanded sample is intentionally link-traced and hub-enriched;
  it is not representative of the full Bluesky account population.

Run tracking
- Fully resolved CLI inputs, including default values, are written to the log at
  startup and to manifest.json at completion.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlencode

import requests


PUBLIC_APPVIEW = "https://public.api.bsky.app"
DEFAULT_JETSTREAM_URLS = (
    "wss://jetstream2.us-east.bsky.network/subscribe",
    "wss://jetstream1.us-east.bsky.network/subscribe",
    "wss://jetstream2.us-west.bsky.network/subscribe",
    "wss://jetstream1.us-west.bsky.network/subscribe",
)

PROFILE_BATCH_SIZE = 25
API_PAGE_LIMIT = 100
FOLLOW_PROGRESS_STEP = 10_000
PROGRESS_STEP_PCT = 5.0
LOG_FILE_PATH: Path | None = None
JETSTREAM_CACHE_FLUSH_ROWS = 1_000
SEED_CACHE_INPUTS = ("seed", "seed_date", "seed_users", "seed_actors", "jetstream_url", "max_seed_events")
DISCOVERY_CACHE_INPUTS = SEED_CACHE_INPUTS + (
    "snowball_depth",
    "max_discovery_follows_per_user",
    "appview_url",
)

DETAILED_FOLLOW_EDGE_FIELDS = [
    "captured_at",
    "source_did",
    "source_handle",
    "target_did",
    "target_handle",
    "target_display_name",
]
FINAL_FOLLOW_EDGE_FIELDS = ["source_did", "target_did"]
SNOWBALL_EDGE_FIELDS = [
    "captured_at",
    "source_did",
    "target_did",
    "source_depth",
    "target_depth",
]
SNOWBALL_NODE_FIELDS = [
    "did",
    "bfs_depth",
    "is_seed",
    "discovered_from_did",
    "discovery_order",
]


# ---------- small utilities ----------


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(message: str) -> None:
    line = f"[{utc_now()}] {message}"
    if LOG_FILE_PATH is None:
        print(line, flush=True)
        return
    LOG_FILE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_FILE_PATH.open("a", encoding="utf-8") as handle:
        handle.write(f"{line}\n")


def setup_file_logging(output_dir: Path) -> Path:
    global LOG_FILE_PATH
    LOG_FILE_PATH = output_dir / "collection.log"
    LOG_FILE_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_FILE_PATH.touch(exist_ok=True)
    return LOG_FILE_PATH


def display_path(path: Path) -> str:
    try:
        return os.path.relpath(path, Path.cwd())
    except ValueError:
        return str(path)


def percent_done(done: int | float, total: int | float) -> float:
    if total <= 0:
        return 100.0
    return round(max(0.0, min(100.0, (done / total) * 100.0)), 2)


def five_percent_step(total: int) -> int:
    if total <= 0:
        return 1
    return max(1, (total + 19) // 20)


def progress_log(stage: str, **fields: Any) -> None:
    log(f"PROGRESS - {stage} {json.dumps(fields, ensure_ascii=False)}")


class ScanProgress:
    """Log row-based export progress at roughly five percent intervals."""

    def __init__(self, stage: str, total: int, item_name: str) -> None:
        self.stage = stage
        self.total = total
        self.scanned_field = f"{item_name}_scanned"
        self.total_field = f"{item_name}_total"
        self.next_log = five_percent_step(total)
        self.log(0, 0)

    def log(self, scanned: int, written: int, *, done: bool = False) -> None:
        fields = {
            f"{self.scanned_field}_pct": 100.0 if done else percent_done(scanned, self.total),
            self.scanned_field: scanned,
            self.total_field: self.total,
            "rows_written": written,
        }
        if done:
            fields["done"] = True
        progress_log(self.stage, **fields)

    def advance(self, scanned: int, written: int) -> None:
        if scanned >= self.next_log:
            self.log(scanned, written)
            step = five_percent_step(self.total)
            while self.next_log <= scanned:
                self.next_log += step

    def finish(self, scanned: int, written: int) -> None:
        self.log(scanned, written, done=True)


def clean_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()


def iter_chunks(values: list[str], size: int) -> Iterable[list[str]]:
    for index in range(0, len(values), size):
        yield values[index : index + size]


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def append_jsonl_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def read_jsonl(path: Path) -> Iterable[dict[str, Any]]:
    if not path.exists():
        return
    with path.open("r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                log(f"Skipping malformed JSONL row in {display_path(path)}:{line_no}: {exc}")
                continue
            if isinstance(row, dict):
                yield row


def count_jsonl_rows(path: Path) -> int:
    if not path.exists():
        return 0
    rows = 0
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                rows += 1
    return rows


def count_csv_data_rows(path: Path) -> int:
    if not path.exists() or path.stat().st_size == 0:
        return 0
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        next(reader, None)
        return sum(1 for _row in reader)


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n")


def json_safe_value(value: Any) -> Any:
    if isinstance(value, Path):
        return display_path(value)
    if isinstance(value, tuple):
        return [json_safe_value(item) for item in value]
    if isinstance(value, list):
        return [json_safe_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): json_safe_value(item) for key, item in value.items()}
    return value


def resolved_inputs(args: argparse.Namespace) -> dict[str, Any]:
    return {key: json_safe_value(value) for key, value in sorted(vars(args).items())}


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        log(f"Skipping malformed JSON file {display_path(path)}: {exc}")
        return {}
    return payload if isinstance(payload, dict) else {}


def read_did_file(path: Path) -> list[str]:
    if not path.exists():
        return []

    dids: list[str] = []
    seen: set[str] = set()
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            did = line.strip()
            if did and did not in seen:
                dids.append(did)
                seen.add(did)
    return dids


def write_did_file(path: Path, dids: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        for did in dids:
            handle.write(f"{did}\n")
    tmp_path.replace(path)


def ensure_csv(path: Path, fieldnames: list[str], overwrite: bool = False) -> None:
    if path.exists() and path.stat().st_size > 0 and not overwrite:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.DictWriter(handle, fieldnames=fieldnames).writeheader()


def append_csv_rows(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    ensure_csv(path, fieldnames)
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fieldnames})


def previous_complete_utc_date() -> str:
    return (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()


def parse_utc_date(value: str) -> date:
    return date.fromisoformat(value.strip())


def utc_day_window(seed_date: str) -> tuple[datetime, datetime]:
    parsed_date = parse_utc_date(seed_date)
    start = datetime(parsed_date.year, parsed_date.month, parsed_date.day, tzinfo=timezone.utc)
    return start, start + timedelta(days=1)


def datetime_to_unix_micros(value: datetime) -> int:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp() * 1_000_000)


def unix_micros_to_iso(value: int | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value / 1_000_000, timezone.utc).isoformat()


def jetstream_url(host: str, cursor: int | None) -> str:
    if cursor is None:
        return host
    separator = "&" if "?" in host else "?"
    return f"{host}{separator}{urlencode({'cursor': cursor})}"


def output_paths(output_dir: Path, seed_date: str) -> dict[str, Path]:
    return {
        "jetstream_did_events": output_dir / f"jetstream_did_events_{seed_date}.jsonl",
        "jetstream_window": output_dir / f"jetstream_window_{seed_date}.json",
        "active_dids": output_dir / f"active_dids_{seed_date}.txt",
        "seed_dids": output_dir / "seed_dids.txt",
        "candidate_dids": output_dir / "candidate_dids.txt",
        "discovery_settings": output_dir / "discovery_settings.json",
        "selected_dids": output_dir / "selected_dids.txt",
        "snowball_nodes": output_dir / "snowball_nodes.csv",
        "snowball_edges": output_dir / "snowball_edges.csv",
        "profiles_raw": output_dir / "profiles_raw.jsonl",
        "posts_text": output_dir / "posts_text.jsonl",
        "outgoing_follows_edges": output_dir / "outgoing_follows_edges.csv",
        "follow_edges": output_dir / "follow_edges.csv",
        "profiles_parquet": output_dir / "bluesky_profiles_descriptions.parquet",
        "posts_parquet": output_dir / "bluesky_posts.parquet",
        "status": output_dir / "collection_status.jsonl",
        "manifest": output_dir / "manifest.json",
    }


def cache_inputs(args: argparse.Namespace, names: tuple[str, ...]) -> dict[str, Any]:
    return {name: json_safe_value(getattr(args, name)) for name in names}


def discovery_cache_matches(args: argparse.Namespace, paths: dict[str, Path], names: tuple[str, ...]) -> bool:
    stored = read_json(paths["discovery_settings"]).get("inputs")
    return isinstance(stored, dict) and all(
        name in stored and stored[name] == value for name, value in cache_inputs(args, names).items()
    )


# ---------- CLI ----------


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Sample Bluesky seed users from one UTC-day firehose window, run "
            "BFS snowball sampling over outgoing follows, and export profiles, "
            "posts, and internal follow edges."
        )
    )

    default_output_dir = Path(__file__).resolve().parent / "data" / "bluesky_bfs_snowball_sample"
    parser.add_argument("--output-dir", type=Path, default=default_output_dir)

    parser.add_argument("--seed", type=int, default=20260814)
    parser.add_argument(
        "--seed-date",
        default=None,
        help=(
            "UTC date anchor: YYYY-MM-DD. Reuses the saved sample date when resuming; "
            "otherwise defaults to the previous complete UTC day."
        ),
    )
    parser.add_argument("--seed-users", type=int, default=1_000)
    parser.add_argument(
        "--seed-actors",
        nargs="*",
        default=[],
        help="Optional seed handles or DIDs for testing/manual runs.",
    )

    parser.add_argument("--snowball-depth", type=int, default=1)
    parser.add_argument(
        "--max-discovery-follows-per-user",
        "--max-friends-per-user",
        dest="max_discovery_follows_per_user",
        type=int,
        default=0,
        help=(
            "Maximum follows to explore from each expanded user during BFS. "
            "0 means no cap."
        ),
    )
    parser.add_argument(
        "--max-fetch-users", type=int, default=0, help="Testing safety cap. 0 means fetch all BFS users."
    )
    parser.add_argument(
        "--min-followers",
        type=int,
        default=100,
        help="Keep users with followersCount > N before fetching posts/follows. Use -1 to disable.",
    )
    parser.add_argument(
        "--min-posts",
        type=int,
        default=10,
        help="Keep users with postsCount > N before fetching posts/follows. Use -1 to disable.",
    )

    parser.add_argument(
        "--jetstream-url",
        action="append",
        default=None,
        help="Jetstream WebSocket URL. May be passed multiple times.",
    )
    parser.add_argument(
        "--max-seed-events", type=int, default=0, help="Testing cap for firehose events. 0 means no cap."
    )

    parser.add_argument(
        "--force-rediscover",
        action="store_true",
        help=(
            "Rebuild seed users and BFS candidates instead of using discovery caches. "
            "Previously fetched user data in --output-dir is retained."
        ),
    )
    parser.add_argument(
        "--discover-only",
        action="store_true",
        help=(
            "Stop after BFS discovery and write candidate files and manifest; "
            "skip per-candidate data collection and final exports."
        ),
    )
    parser.add_argument(
        "--fetch-only",
        action="store_true",
        help="Use an existing discovery cache with the same discovery options.",
    )
    parser.add_argument(
        "--export-only",
        action="store_true",
        help="Skip all API requests and build final outputs from existing local collection files.",
    )

    parser.add_argument("--appview-url", default=PUBLIC_APPVIEW)
    parser.add_argument(
        "--max-posts-per-user",
        type=int,
        default=50,
        help="Most recent authored text posts to collect per user. 0 paginates all available author-feed posts.",
    )
    parser.add_argument("--max-follows-per-user", type=int, default=0, help="0 paginates all follows.")

    parser.add_argument("--request-sleep", type=float, default=0.15)
    parser.add_argument("--http-timeout", type=float, default=30.0)
    parser.add_argument("--max-http-retries", type=int, default=5)
    parser.add_argument("--socket-timeout", type=float, default=60.0)
    parser.add_argument("--max-reconnects", type=int, default=0, help="0 means retry forever.")
    parser.add_argument("--reconnect-cursor-rewind-seconds", type=float, default=5.0)
    parser.add_argument("--reconnect-sleep-base", type=float, default=2.0)
    parser.add_argument("--reconnect-sleep-max", type=float, default=60.0)
    parser.add_argument("--user-agent", default="simsom-ngen-bluesky-follow-network-sampler")
    args = parser.parse_args()
    if args.seed_date is None:
        settings_path = args.output_dir / "discovery_settings.json"
        candidate_path = args.output_dir / "candidate_dids.txt"
        cached_inputs = read_json(settings_path).get("inputs") if candidate_path.exists() else None
        cached_date = cached_inputs.get("seed_date") if isinstance(cached_inputs, dict) else None
        args.seed_date = (
            cached_date
            if not args.force_rediscover and isinstance(cached_date, str)
            else previous_complete_utc_date()
        )
    return args


def validate_args(args: argparse.Namespace) -> None:
    parse_utc_date(args.seed_date)
    if args.seed_users <= 0 and not args.seed_actors:
        raise ValueError("--seed-users must be positive when --seed-actors is omitted")
    if args.snowball_depth < 0:
        raise ValueError("--snowball-depth must be >= 0")
    if args.max_discovery_follows_per_user < 0:
        raise ValueError("--max-discovery-follows-per-user must be >= 0")
    if args.max_fetch_users < 0:
        raise ValueError("--max-fetch-users must be >= 0")
    if args.min_followers < -1:
        raise ValueError("--min-followers must be >= -1")
    if args.min_posts < -1:
        raise ValueError("--min-posts must be >= -1")
    if args.max_seed_events < 0:
        raise ValueError("--max-seed-events must be >= 0")
    if args.max_posts_per_user < 0:
        raise ValueError("--max-posts-per-user must be >= 0")
    if args.max_follows_per_user < 0:
        raise ValueError("--max-follows-per-user must be >= 0")
    if args.reconnect_cursor_rewind_seconds < 0:
        raise ValueError("--reconnect-cursor-rewind-seconds must be >= 0")
    selected_modes = [args.discover_only, args.fetch_only, args.export_only]
    if sum(bool(mode) for mode in selected_modes) > 1:
        raise ValueError("--discover-only, --fetch-only, and --export-only are mutually exclusive")


# ---------- API clients ----------


def load_websocket_module():
    try:
        import websocket
    except ImportError as exc:
        raise SystemExit(
            "Missing dependency: websocket-client. Run this with ./venv/bin/python "
            "or install project requirements first."
        ) from exc
    return websocket


class BskyClient:
    def __init__(
        self,
        base_url: str,
        request_sleep: float,
        timeout: float,
        max_retries: int,
        user_agent: str,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.request_sleep = max(0.0, request_sleep)
        self.timeout = timeout
        self.max_retries = max_retries
        self.request_count = 0
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json", "User-Agent": user_agent})

    def get(self, nsid: str, params: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}/xrpc/{nsid}"
        params = {key: value for key, value in params.items() if value is not None}

        for attempt in range(self.max_retries + 1):
            if self.request_sleep and self.request_count:
                time.sleep(self.request_sleep)
            self.request_count += 1

            try:
                response = self.session.get(url, params=params, timeout=self.timeout)
            except requests.RequestException as exc:
                if attempt >= self.max_retries:
                    raise RuntimeError(f"{nsid} request failed: {exc}") from exc
                self._sleep_before_retry(attempt, None)
                continue

            if response.status_code == 200:
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise RuntimeError(f"{nsid} returned non-JSON response") from exc
                if not isinstance(payload, dict):
                    raise RuntimeError(f"{nsid} returned unexpected payload type")
                return payload

            retryable = response.status_code in {429, 500, 502, 503, 504}
            if retryable and attempt < self.max_retries:
                self._sleep_before_retry(attempt, response)
                continue

            body = response.text[:500].replace("\n", " ")
            raise RuntimeError(f"{nsid} returned HTTP {response.status_code}: {body}")

        raise RuntimeError(f"{nsid} request exhausted retries")

    def _sleep_before_retry(self, attempt: int, response: requests.Response | None) -> None:
        retry_after = None
        if response is not None and response.headers.get("Retry-After"):
            try:
                retry_after = float(response.headers["Retry-After"])
            except ValueError:
                retry_after = None

        delay = retry_after if retry_after is not None else min(60.0, 2.0**attempt)
        delay += random.random()
        log(f"Retrying after {delay:.1f}s")
        time.sleep(delay)


def make_appview_client(args: argparse.Namespace) -> BskyClient:
    return BskyClient(
        base_url=args.appview_url,
        request_sleep=args.request_sleep,
        timeout=args.http_timeout,
        max_retries=args.max_http_retries,
        user_agent=args.user_agent,
    )


# ---------- AppView helpers ----------


def fetch_profiles(client: BskyClient, actors: list[str]) -> dict[str, dict[str, Any]]:
    profiles: dict[str, dict[str, Any]] = {}
    for actor_batch in iter_chunks(actors, PROFILE_BATCH_SIZE):
        payload = client.get("app.bsky.actor.getProfiles", {"actors": actor_batch})
        for profile in payload.get("profiles", []):
            if not isinstance(profile, dict):
                continue
            did = profile.get("did")
            if isinstance(did, str):
                profiles[did] = profile
    return profiles


def normalize_profile(profile: dict[str, Any]) -> dict[str, Any]:
    return {
        "captured_at": utc_now(),
        "did": profile.get("did"),
        "handle": profile.get("handle"),
        "display_name": profile.get("displayName"),
        "description": profile.get("description") or "",
        "followers_count": profile.get("followersCount"),
        "follows_count": profile.get("followsCount"),
        "posts_count": profile.get("postsCount"),
        "indexed_at": profile.get("indexedAt"),
        "profile": profile,
    }


def profile_count(row: dict[str, Any], key: str) -> int:
    value = row.get(key)
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


def profile_passes_count_filters(profile_row: dict[str, Any], min_followers: int, min_posts: int) -> bool:
    followers_count = profile_count(profile_row, "followers_count")
    posts_count = profile_count(profile_row, "posts_count")
    if min_followers >= 0 and followers_count <= min_followers:
        return False
    if min_posts >= 0 and posts_count <= min_posts:
        return False
    return True


def fetch_follows(
    client: BskyClient,
    actor_did: str,
    actor_handle: str | None,
    max_follows: int,
) -> list[dict[str, Any]]:
    follow_rows: list[dict[str, Any]] = []
    seen_targets: set[str] = set()
    seen_cursors: set[str] = set()
    next_progress_log = FOLLOW_PROGRESS_STEP
    cursor = None

    while max_follows == 0 or len(follow_rows) < max_follows:
        limit = API_PAGE_LIMIT if max_follows == 0 else min(API_PAGE_LIMIT, max_follows - len(follow_rows))
        payload = client.get(
            "app.bsky.graph.getFollows",
            {
                "actor": actor_did,
                "limit": limit,
                "cursor": cursor,
            },
        )

        follows = payload.get("follows") or []
        if not follows:
            break

        for followed_actor in follows:
            if not isinstance(followed_actor, dict):
                continue
            target_did = followed_actor.get("did")
            if not isinstance(target_did, str) or target_did in seen_targets:
                continue
            seen_targets.add(target_did)
            follow_rows.append(
                {
                    "captured_at": utc_now(),
                    "source_did": actor_did,
                    "source_handle": actor_handle,
                    "target_did": target_did,
                    "target_handle": followed_actor.get("handle"),
                    "target_display_name": followed_actor.get("displayName"),
                }
            )
            if max_follows and len(follow_rows) >= max_follows:
                break

        if len(follow_rows) >= next_progress_log:
            log(f"Fetched {len(follow_rows):,} outgoing follows for {actor_did}")
            while next_progress_log <= len(follow_rows):
                next_progress_log += FOLLOW_PROGRESS_STEP

        next_cursor = payload.get("cursor")
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    return follow_rows


def is_repost_feed_item(item: dict[str, Any], actor_did: str) -> bool:
    reason = item.get("reason")
    if not isinstance(reason, dict):
        return False
    reason_type = reason.get("$type") or reason.get("type")
    if reason_type != "app.bsky.feed.defs#reasonRepost":
        return False
    by = reason.get("by")
    return not isinstance(by, dict) or by.get("did") == actor_did


def fetch_author_post_texts(
    client: BskyClient,
    actor_did: str,
    actor_handle: str | None,
    max_posts: int,
) -> list[dict[str, Any]]:
    post_rows: list[dict[str, Any]] = []
    seen_cursors: set[str] = set()
    seen_uris: set[str] = set()
    cursor = None

    while max_posts == 0 or len(post_rows) < max_posts:
        limit = API_PAGE_LIMIT if max_posts == 0 else min(API_PAGE_LIMIT, max_posts - len(post_rows))
        payload = client.get(
            "app.bsky.feed.getAuthorFeed",
            {
                # Author-feed params/defaults:
                # https://bsky.network/docs/bluesky-api/viewing-feeds/#author-feeds
                "actor": actor_did,
                "limit": limit,
                "cursor": cursor,
            },
        )

        feed = payload.get("feed") or []
        if not feed:
            break

        for item in feed:
            if not isinstance(item, dict) or is_repost_feed_item(item, actor_did):
                continue

            post = item.get("post")
            if not isinstance(post, dict):
                continue

            author = post.get("author")
            if not isinstance(author, dict) or author.get("did") != actor_did:
                continue

            record = post.get("record")
            if not isinstance(record, dict):
                continue

            text = clean_text(record.get("text"))
            if not text:
                continue

            uri = post.get("uri")
            if isinstance(uri, str) and uri in seen_uris:
                continue
            if isinstance(uri, str):
                seen_uris.add(uri)

            post_rows.append(
                {
                    "captured_at": utc_now(),
                    "did": actor_did,
                    "handle": actor_handle,
                    "uri": uri,
                    "cid": post.get("cid"),
                    "created_at": record.get("createdAt"),
                    "indexed_at": post.get("indexedAt"),
                    "text": text,
                }
            )
            if max_posts and len(post_rows) >= max_posts:
                break

        next_cursor = payload.get("cursor")
        if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    return post_rows


# ---------- Stage 1: seed users ----------


def load_cached_jetstream_did_events(
    did_events_path: Path,
    effective_start_us: int,
    effective_end_us: int,
) -> tuple[set[str], int, int | None, int | None]:
    active_dids: set[str] = set()
    did_events_seen = 0
    first_cached_event_time_us = None
    last_cached_event_time_us = None

    for row in read_jsonl(did_events_path) or []:
        did = row.get("did")
        time_us = row.get("time_us")
        if not isinstance(did, str) or not isinstance(time_us, int):
            continue
        if time_us < effective_start_us or time_us >= effective_end_us:
            continue

        active_dids.add(did)
        did_events_seen += 1
        if first_cached_event_time_us is None or time_us < first_cached_event_time_us:
            first_cached_event_time_us = time_us
        if last_cached_event_time_us is None or time_us > last_cached_event_time_us:
            last_cached_event_time_us = time_us

    return active_dids, did_events_seen, first_cached_event_time_us, last_cached_event_time_us


@dataclass
class JetstreamReplayState:
    """Values that must survive reconnects during one seed-window replay."""

    requested_start_time: datetime
    requested_end_time: datetime
    requested_start_us: int
    requested_end_us: int
    active_dids: set[str] = field(default_factory=set)
    did_event_buffer: list[dict[str, Any]] = field(default_factory=list)
    events_seen: int = 0
    did_events_seen: int = 0
    reconnects: int = 0
    cursor: int = 0
    first_event_time_us: int | None = None
    last_event_time_us: int | None = None
    effective_start_us: int | None = None
    effective_end_us: int | None = None
    replay_window_shifted: bool = False
    next_replay_log_pct: float = PROGRESS_STEP_PCT
    seed_target_reported: bool = False

    @classmethod
    def for_seed_date(cls, seed_date: str) -> JetstreamReplayState:
        start, end = utc_day_window(seed_date)
        start_us = datetime_to_unix_micros(start)
        return cls(start, end, start_us, datetime_to_unix_micros(end), cursor=start_us)

    def replay_pct(self) -> float | None:
        if self.effective_start_us is None or self.effective_end_us is None:
            return None
        if self.last_event_time_us is None:
            return 0.0
        return percent_done(
            self.last_event_time_us - self.effective_start_us,
            self.effective_end_us - self.effective_start_us,
        )

    def flush_events(self, path: Path) -> None:
        if self.did_event_buffer:
            append_jsonl_rows(path, self.did_event_buffer)
            self.did_event_buffer.clear()

    def window_metadata(self, args: argparse.Namespace, *, complete: bool, truncated: bool) -> dict[str, Any]:
        start_us = self.effective_start_us if self.effective_start_us is not None else self.requested_start_us
        end_us = self.effective_end_us if self.effective_end_us is not None else self.requested_end_us
        return {
            "seed_date": args.seed_date,
            "replay_inputs": jetstream_replay_inputs(args),
            "requested_window_start": self.requested_start_time.isoformat(),
            "requested_window_end": self.requested_end_time.isoformat(),
            "requested_start_us": self.requested_start_us,
            "requested_end_us": self.requested_end_us,
            "effective_window_start": unix_micros_to_iso(start_us),
            "effective_window_end": unix_micros_to_iso(end_us),
            "effective_start_us": start_us,
            "effective_end_us": end_us,
            "replay_window_shifted": self.replay_window_shifted,
            "first_event_time": unix_micros_to_iso(self.first_event_time_us),
            "first_event_time_us": self.first_event_time_us,
            "last_event_time": unix_micros_to_iso(self.last_event_time_us),
            "last_event_time_us": self.last_event_time_us,
            "complete": complete,
            "truncated": truncated,
            "updated_at": utc_now(),
        }


def jetstream_replay_inputs(args: argparse.Namespace) -> dict[str, Any]:
    """Inputs that change which events belong in the cached seed frame."""
    return {
        "jetstream_urls": list(args.jetstream_url or DEFAULT_JETSTREAM_URLS),
        "max_seed_events": args.max_seed_events,
    }


def jetstream_cache_matches(args: argparse.Namespace, metadata: dict[str, Any]) -> bool:
    return (
        metadata.get("seed_date") == args.seed_date
        and metadata.get("replay_inputs") == jetstream_replay_inputs(args)
    )


def log_jetstream_progress(
    args: argparse.Namespace,
    state: JetstreamReplayState,
    *,
    replay_pct: float | None,
    latest_time_us: int | None = None,
    **extra: Any,
) -> None:
    progress_log(
        "seed_active_dids",
        replay_pct=replay_pct,
        events_seen=state.events_seen,
        did_events_seen=state.did_events_seen,
        active_users=len(state.active_dids),
        seed_target_met=len(state.active_dids) >= args.seed_users,
        latest_timestamp_parsed=unix_micros_to_iso(
            state.last_event_time_us if latest_time_us is None else latest_time_us
        ),
        **extra,
    )


def finish_jetstream_replay(
    args: argparse.Namespace,
    paths: dict[str, Path],
    state: JetstreamReplayState,
    *,
    truncated: bool,
    reused_cache: bool = False,
    latest_time_us: int | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Persist the finished replay and return its users and run summary."""
    state.flush_events(paths["jetstream_did_events"])
    active_dids = sorted(state.active_dids)
    write_did_file(paths["active_dids"], active_dids)
    if not reused_cache:
        write_json(paths["jetstream_window"], state.window_metadata(args, complete=True, truncated=truncated))

    effective_start = unix_micros_to_iso(state.effective_start_us)
    effective_end = unix_micros_to_iso(state.effective_end_us)
    progress_fields: dict[str, Any] = {
        "effective_window_start": effective_start,
        "effective_window_end": effective_end,
        "replay_window_shifted": state.replay_window_shifted,
        "done": True,
    }
    if reused_cache:
        progress_fields["reused_cache"] = True
    else:
        progress_fields.update(
            requested_window_start=state.requested_start_time.isoformat(),
            requested_window_end=state.requested_end_time.isoformat(),
            first_event_time=unix_micros_to_iso(state.first_event_time_us),
            last_event_time=unix_micros_to_iso(state.last_event_time_us),
            truncated=truncated,
        )
    log_jetstream_progress(
        args,
        state,
        replay_pct=100.0 if reused_cache or not truncated else state.replay_pct() or 0.0,
        latest_time_us=latest_time_us,
        **progress_fields,
    )

    summary: dict[str, Any] = {
        "source": "jetstream_did_event_cache" if reused_cache else "jetstream_24h_window",
        "seed_date": args.seed_date,
        "effective_window_start": effective_start,
        "effective_window_end": effective_end,
        "replay_window_shifted": state.replay_window_shifted,
        "events_seen": state.events_seen,
        "did_events_seen": state.did_events_seen,
        "active_users": len(active_dids),
        "first_event_time": unix_micros_to_iso(state.first_event_time_us),
        "last_event_time": unix_micros_to_iso(state.last_event_time_us),
        "truncated": truncated,
    }
    if reused_cache:
        summary["reused_cache"] = True
    else:
        summary["requested_window_start"] = state.requested_start_time.isoformat()
        summary["requested_window_end"] = state.requested_end_time.isoformat()
    return active_dids, summary


def restore_jetstream_replay(
    args: argparse.Namespace,
    paths: dict[str, Path],
    state: JetstreamReplayState,
    rewind_micros: int,
) -> dict[str, Any] | None:
    """Restore a cached window and return its metadata when valid."""
    cached = read_json(paths["jetstream_window"])
    start_us = cached.get("effective_start_us")
    end_us = cached.get("effective_end_us")
    if not isinstance(start_us, int) or not isinstance(end_us, int):
        return None

    state.effective_start_us = start_us
    state.effective_end_us = end_us
    state.replay_window_shifted = bool(cached.get("replay_window_shifted"))
    active_dids, cached_events, first_cached_us, last_cached_us = load_cached_jetstream_did_events(
        paths["jetstream_did_events"], start_us, end_us
    )
    state.active_dids = active_dids
    state.did_events_seen = cached_events
    state.events_seen = cached_events
    first_us = cached.get("first_event_time_us")
    state.first_event_time_us = first_us if isinstance(first_us, int) else first_cached_us or start_us
    state.last_event_time_us = last_cached_us
    if state.last_event_time_us is None and isinstance(cached.get("last_event_time_us"), int):
        state.last_event_time_us = cached["last_event_time_us"]
    if state.last_event_time_us is not None:
        state.cursor = max(start_us, state.last_event_time_us - rewind_micros)

    replay_pct = state.replay_pct() or 0.0
    while state.next_replay_log_pct <= replay_pct and state.next_replay_log_pct < 100.0:
        state.next_replay_log_pct += PROGRESS_STEP_PCT
    log(
        "Resuming Jetstream DID cache: "
        f"cached_did_events={state.did_events_seen:,}, "
        f"active_users={len(state.active_dids):,}, "
        f"latest_timestamp_parsed={unix_micros_to_iso(state.last_event_time_us)}"
    )
    log_jetstream_progress(
        args,
        state,
        replay_pct=replay_pct,
        effective_window_start=unix_micros_to_iso(start_us),
        effective_window_end=unix_micros_to_iso(end_us),
        replay_window_shifted=state.replay_window_shifted,
        reused_cache=True,
    )
    return cached


def start_jetstream_window(
    args: argparse.Namespace,
    paths: dict[str, Path],
    state: JetstreamReplayState,
    time_us: int,
) -> None:
    """Anchor a 24-hour window at the first replayed event."""
    state.first_event_time_us = time_us
    state.effective_start_us = time_us
    state.effective_end_us = time_us + (state.requested_end_us - state.requested_start_us)
    state.replay_window_shifted = time_us > state.requested_start_us
    if state.replay_window_shifted:
        log(
            "Shifted Jetstream seed window to the first returned event: "
            f"requested_start={state.requested_start_time.isoformat()}, "
            f"effective_start={unix_micros_to_iso(state.effective_start_us)}, "
            f"effective_end={unix_micros_to_iso(state.effective_end_us)}"
        )
    write_json(paths["jetstream_window"], state.window_metadata(args, complete=False, truncated=False))
    log_jetstream_progress(
        args,
        state,
        replay_pct=0.0,
        latest_time_us=time_us,
        requested_window_start=state.requested_start_time.isoformat(),
        requested_window_end=state.requested_end_time.isoformat(),
        effective_window_start=unix_micros_to_iso(state.effective_start_us),
        effective_window_end=unix_micros_to_iso(state.effective_end_us),
        replay_window_shifted=state.replay_window_shifted,
        first_event_time=unix_micros_to_iso(time_us),
    )


def retry_jetstream_connection(
    args: argparse.Namespace,
    state: JetstreamReplayState,
    error: Exception,
    *,
    during_connect: bool,
) -> None:
    state.reconnects += 1
    if args.max_reconnects and state.reconnects > args.max_reconnects:
        raise RuntimeError(f"Reconnect limit reached during active DID collection: {error}") from error
    delay = min(args.reconnect_sleep_max, args.reconnect_sleep_base * state.reconnects)
    if during_connect:
        log(f"Connection failed: {error}; retrying in {delay:.1f}s")
    else:
        log(f"Stream interrupted: {error}; reconnecting in {delay:.1f}s")
    time.sleep(delay)


def collect_active_dids_from_jetstream(
    args: argparse.Namespace, paths: dict[str, Path]
) -> tuple[list[str], dict[str, Any]]:
    cached_window = read_json(paths["jetstream_window"])
    cache_valid = jetstream_cache_matches(args, cached_window)
    if args.force_rediscover or not cache_valid:
        if not args.force_rediscover and any(
            paths[name].exists() for name in ("active_dids", "jetstream_did_events", "jetstream_window")
        ):
            log("Jetstream replay inputs changed; rebuilding the active-user cache")
        for name in ("active_dids", "jetstream_did_events", "jetstream_window"):
            paths[name].unlink(missing_ok=True)
    elif not cached_window.get("complete"):
        # An interrupted replay must not reuse a final DID list from an older run.
        paths["active_dids"].unlink(missing_ok=True)

    if paths["active_dids"].exists() and cached_window.get("complete") and cache_valid:
        active_dids = read_did_file(paths["active_dids"])
        log(f"Reusing {len(active_dids):,} active DIDs from {display_path(paths['active_dids'])}")
        progress_log(
            "seed_active_dids",
            replay_pct=None,
            events_seen=None,
            did_events_seen=None,
            active_users=len(active_dids),
            seed_target_met=len(active_dids) >= args.seed_users,
            latest_timestamp_parsed=None,
            reused=True,
        )
        return active_dids, {"source": "active_dids_file", "active_users": len(active_dids)}

    websocket = load_websocket_module()
    hosts = args.jetstream_url or list(DEFAULT_JETSTREAM_URLS)
    rewind_micros = int(args.reconnect_cursor_rewind_seconds * 1_000_000)
    state = JetstreamReplayState.for_seed_date(args.seed_date)

    cached = restore_jetstream_replay(args, paths, state, rewind_micros)
    if cached and cached.get("complete"):
        return finish_jetstream_replay(
            args, paths, state, truncated=bool(cached.get("truncated")), reused_cache=True
        )
    if cached is None:
        log_jetstream_progress(
            args,
            state,
            replay_pct=None,
            seed_date=args.seed_date,
            requested_window_start=state.requested_start_time.isoformat(),
            requested_window_end=state.requested_end_time.isoformat(),
            effective_window_start=None,
            effective_window_end=None,
        )

    while True:
        host = hosts[state.reconnects % len(hosts)]
        url = jetstream_url(host, state.cursor)
        log(f"Collecting active DIDs from Jetstream: {url}")
        try:
            ws = websocket.create_connection(
                url,
                timeout=args.socket_timeout,
                header=[f"User-Agent: {args.user_agent}"],
            )
        except Exception as exc:
            retry_jetstream_connection(args, state, exc, during_connect=True)
            continue

        try:
            while True:
                raw_message = ws.recv()
                state.events_seen += 1
                try:
                    event = json.loads(raw_message)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                time_us = event.get("time_us")
                if not isinstance(time_us, int):
                    continue
                if time_us < state.requested_start_us:
                    state.cursor = max(state.requested_start_us, time_us)
                    continue

                if state.effective_start_us is None:
                    start_jetstream_window(args, paths, state, time_us)
                if time_us < state.effective_start_us:
                    state.cursor = max(state.effective_start_us, time_us)
                    continue
                if time_us >= state.effective_end_us:
                    return finish_jetstream_replay(args, paths, state, truncated=False, latest_time_us=time_us)

                state.cursor = max(state.effective_start_us, time_us - rewind_micros)
                state.last_event_time_us = time_us
                did = event.get("did")
                if isinstance(did, str) and did:
                    state.active_dids.add(did)
                    state.did_events_seen += 1
                    state.did_event_buffer.append(
                        {"time_us": time_us, "time": unix_micros_to_iso(time_us), "did": did}
                    )
                    if len(state.did_event_buffer) >= JETSTREAM_CACHE_FLUSH_ROWS:
                        state.flush_events(paths["jetstream_did_events"])

                replay_pct = state.replay_pct()
                seed_target_met = len(state.active_dids) >= args.seed_users
                should_log_target = seed_target_met and not state.seed_target_reported
                should_log_replay = replay_pct is not None and replay_pct >= state.next_replay_log_pct
                if should_log_target or should_log_replay:
                    log_jetstream_progress(args, state, replay_pct=replay_pct)
                    if should_log_target:
                        state.seed_target_reported = True
                    if replay_pct is not None:
                        while state.next_replay_log_pct <= replay_pct and state.next_replay_log_pct < 100.0:
                            state.next_replay_log_pct += PROGRESS_STEP_PCT

                if args.max_seed_events and state.events_seen >= args.max_seed_events:
                    return finish_jetstream_replay(args, paths, state, truncated=True, latest_time_us=time_us)

        except KeyboardInterrupt:
            state.flush_events(paths["jetstream_did_events"])
            raise
        except Exception as exc:
            state.flush_events(paths["jetstream_did_events"])
            retry_jetstream_connection(args, state, exc, during_connect=False)
        finally:
            try:
                ws.close()
            except Exception:
                pass


def resolve_seed_actors(client: BskyClient, seed_actors: list[str]) -> tuple[list[str], dict[str, Any]]:
    profiles = fetch_profiles(client, seed_actors)
    seed_dids = sorted(profiles)
    return seed_dids, {"source": "seed_actors", "seed_users": len(seed_dids)}


def choose_seed_dids(args: argparse.Namespace, paths: dict[str, Path]) -> tuple[list[str], dict[str, Any]]:
    if (
        paths["seed_dids"].exists()
        and not args.force_rediscover
        and discovery_cache_matches(args, paths, SEED_CACHE_INPUTS)
    ):
        seed_dids = read_did_file(paths["seed_dids"])
        if seed_dids:
            log(f"Reusing {len(seed_dids):,} seed DIDs from {display_path(paths['seed_dids'])}")
            progress_log("seed_selection", seed_selection_pct=100.0, seed_users=len(seed_dids), reused=True)
            return seed_dids, {"source": "seed_dids_file", "seed_users": len(seed_dids)}

    if args.seed_actors:
        client = make_appview_client(args)
        seed_dids, seed_summary = resolve_seed_actors(client, args.seed_actors)
    else:
        active_dids, active_summary = collect_active_dids_from_jetstream(args, paths)
        if len(active_dids) < args.seed_users:
            raise RuntimeError(
                f"Only found {len(active_dids):,} active DIDs in {args.seed_date}; "
                f"need {args.seed_users:,} seeds"
            )
        rng = random.Random(args.seed)
        seed_dids = rng.sample(sorted(active_dids), args.seed_users)
        seed_summary = {
            "source": "random_sample_from_fixed_active_dids",
            "seed_users": len(seed_dids),
            "random_seed": args.seed,
            "active_summary": active_summary,
        }

    if not seed_dids:
        raise RuntimeError("No seed DIDs available for BFS snowball sampling")
    write_did_file(paths["seed_dids"], seed_dids)
    progress_log("seed_selection", seed_selection_pct=100.0, seed_users=len(seed_dids), source=seed_summary["source"])
    return seed_dids, seed_summary


# ---------- Stage 2: BFS snowball discovery ----------


def write_snowball_nodes(
    path: Path,
    candidate_dids: list[str],
    seed_dids: list[str],
    bfs_depth: dict[str, int],
    discovered_from: dict[str, str | None],
) -> None:
    seed_set = set(seed_dids)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=SNOWBALL_NODE_FIELDS)
        writer.writeheader()
        for order, did in enumerate(candidate_dids):
            writer.writerow(
                {
                    "did": did,
                    "bfs_depth": bfs_depth[did],
                    "is_seed": did in seed_set,
                    "discovered_from_did": discovered_from.get(did) or "",
                    "discovery_order": order,
                }
            )


def discover_candidates_by_bfs(args: argparse.Namespace, paths: dict[str, Path]) -> tuple[list[str], dict[str, Any]]:
    if (
        paths["candidate_dids"].exists()
        and not args.force_rediscover
        and discovery_cache_matches(args, paths, DISCOVERY_CACHE_INPUTS)
    ):
        existing_dids = read_did_file(paths["candidate_dids"])
        if existing_dids:
            log(f"Reusing {len(existing_dids):,} BFS candidate DIDs from {display_path(paths['candidate_dids'])}")
            progress_log(
                "bfs_snowball",
                seed_processed_pct=100.0,
                seed_users_processed=None,
                seed_users_total=None,
                expanded_users=None,
                frontier_users=0,
                discovered_users=len(existing_dids),
                reused=True,
            )
            return existing_dids, {"method": "bfs_snowball", "reused": True, "candidate_users": len(existing_dids)}

    seed_dids, seed_summary = choose_seed_dids(args, paths)
    # Existing candidates are invalid until this traversal finishes successfully.
    paths["discovery_settings"].unlink(missing_ok=True)
    paths["candidate_dids"].unlink(missing_ok=True)
    client = make_appview_client(args)
    seed_set = set(seed_dids)

    candidate_set: set[str] = set()
    candidate_dids: list[str] = []
    bfs_depth: dict[str, int] = {}
    discovered_from: dict[str, str | None] = {}
    frontier: deque[str] = deque()
    expanded: set[str] = set()
    depth_users_total: dict[int, int] = {}
    depth_users_processed: dict[int, int] = {}
    depth_started: set[int] = {0}
    observed_edges = 0
    seed_users_processed = 0
    next_depth_processed_log: dict[int, int] = {}
    last_processed_depth = 0

    for seed_did in seed_dids:
        if seed_did in candidate_set:
            continue
        candidate_set.add(seed_did)
        candidate_dids.append(seed_did)
        bfs_depth[seed_did] = 0
        discovered_from[seed_did] = None
        frontier.append(seed_did)
        depth_users_total[0] = depth_users_total.get(0, 0) + 1

    ensure_csv(paths["snowball_edges"], SNOWBALL_EDGE_FIELDS, overwrite=True)
    progress_log(
        "bfs_snowball",
        depth_processed_pct=100.0 if args.snowball_depth == 0 else 0.0,
        current_depth=0,
        depth_users_processed=0,
        depth_users_total=depth_users_total.get(0, 0),
        seed_processed_pct=100.0 if args.snowball_depth == 0 else 0.0,
        seed_users_processed=0,
        seed_users_total=len(seed_set),
        expanded_users=0,
        frontier_users=len(frontier),
        discovered_users=len(candidate_dids),
        observed_edges=0,
    )

    def emit_bfs_progress(current_depth: int) -> None:
        current_depth_processed = depth_users_processed.get(current_depth, 0)
        current_depth_total = depth_users_total.get(current_depth, 0)
        progress_log(
            "bfs_snowball",
            depth_processed_pct=percent_done(current_depth_processed, current_depth_total),
            current_depth=current_depth,
            depth_users_processed=current_depth_processed,
            depth_users_total=current_depth_total,
            seed_processed_pct=percent_done(seed_users_processed, len(seed_set)),
            seed_users_processed=seed_users_processed,
            seed_users_total=len(seed_set),
            expanded_users=len(expanded),
            frontier_users=len(frontier),
            discovered_users=len(candidate_dids),
            observed_edges=observed_edges,
            api_requests=client.request_count,
        )

    def maybe_emit_bfs_progress(current_depth: int) -> None:
        current_depth_processed = depth_users_processed.get(current_depth, 0)
        current_depth_total = depth_users_total.get(current_depth, 0)
        next_log = next_depth_processed_log.setdefault(current_depth, five_percent_step(current_depth_total))
        if current_depth_processed < next_log:
            return
        emit_bfs_progress(current_depth)
        step = five_percent_step(current_depth_total)
        while next_depth_processed_log[current_depth] <= current_depth_processed:
            next_depth_processed_log[current_depth] += step

    while frontier:
        source_did = frontier.popleft()
        source_depth = bfs_depth[source_did]
        if source_depth >= args.snowball_depth:
            continue
        if source_did in expanded:
            continue
        if source_depth not in depth_started:
            depth_started.add(source_depth)
            emit_bfs_progress(source_depth)
        depth_users_processed[source_depth] = depth_users_processed.get(source_depth, 0) + 1
        last_processed_depth = source_depth
        if source_did in seed_set:
            seed_users_processed += 1
        target_depth = source_depth + 1

        try:
            follow_rows = fetch_follows(client, source_did, None, args.max_discovery_follows_per_user)
        except Exception as exc:
            log(f"BFS follow fetch failed for {source_did}: {exc}")
            raise RuntimeError(f"BFS discovery incomplete: could not fetch follows for {source_did}") from exc
        expanded.add(source_did)

        snowball_edge_rows: list[dict[str, Any]] = []
        for row in follow_rows:
            target_did = row["target_did"]
            if target_did not in candidate_set:
                candidate_set.add(target_did)
                candidate_dids.append(target_did)
                bfs_depth[target_did] = target_depth
                discovered_from[target_did] = source_did
                frontier.append(target_did)
                depth_users_total[target_depth] = depth_users_total.get(target_depth, 0) + 1

            observed_edges += 1
            snowball_edge_rows.append(
                {
                    "captured_at": row["captured_at"],
                    "source_did": source_did,
                    "target_did": target_did,
                    "source_depth": source_depth,
                    "target_depth": bfs_depth[target_did],
                }
            )
        append_csv_rows(paths["snowball_edges"], SNOWBALL_EDGE_FIELDS, snowball_edge_rows)

        maybe_emit_bfs_progress(source_depth)

    write_did_file(paths["candidate_dids"], candidate_dids)
    write_snowball_nodes(paths["snowball_nodes"], candidate_dids, seed_dids, bfs_depth, discovered_from)
    write_json(paths["discovery_settings"], {"inputs": cache_inputs(args, DISCOVERY_CACHE_INPUTS)})
    final_depth_processed = depth_users_processed.get(last_processed_depth, 0)
    final_depth_total = depth_users_total.get(last_processed_depth, 0)
    progress_log(
        "bfs_snowball",
        depth_processed_pct=percent_done(final_depth_processed, final_depth_total),
        current_depth=last_processed_depth,
        depth_users_processed=final_depth_processed,
        depth_users_total=final_depth_total,
        seed_processed_pct=100.0 if args.snowball_depth == 0 else percent_done(seed_users_processed, len(seed_set)),
        seed_users_processed=seed_users_processed,
        seed_users_total=len(seed_set),
        expanded_users=len(expanded),
        frontier_users=0,
        discovered_users=len(candidate_dids),
        observed_edges=observed_edges,
        api_requests=client.request_count,
        done=True,
    )

    return candidate_dids, {
        "method": "bfs_snowball",
        "seed_summary": seed_summary,
        "seed_users": len(seed_dids),
        "snowball_depth": args.snowball_depth,
        "max_discovery_follows_per_user": args.max_discovery_follows_per_user,
        "seed_users_processed": seed_users_processed,
        "depth_users_processed": depth_users_processed,
        "depth_users_total": depth_users_total,
        "expanded_users": len(expanded),
        "candidate_users": len(candidate_dids),
        "observed_follow_edges": observed_edges,
        "api_requests": client.request_count,
    }


# ---------- Stage 3: fetch data for BFS candidates ----------


def latest_status_by_did(status_path: Path) -> dict[str, dict[str, Any]]:
    """Keep the most recent outcome for each user in the append-only status log."""
    latest: dict[str, dict[str, Any]] = {}
    for row in read_jsonl(status_path) or []:
        did = row.get("did")
        if isinstance(did, str):
            latest[did] = row
    return latest


def dids_with_statuses(status_path: Path, statuses: set[str]) -> set[str]:
    return {
        did
        for did, row in latest_status_by_did(status_path).items()
        if row.get("status") in statuses
    }


def fetch_done_dids_for_filters(status_path: Path, args: argparse.Namespace) -> set[str]:
    return {
        did
        for did, row in latest_status_by_did(status_path).items()
        if status_is_done_for_filters(row, args)
    }


def status_is_done_for_filters(row: dict[str, Any], args: argparse.Namespace) -> bool:
    status = row.get("status")
    if status == "complete":
        return (
            row.get("max_posts_per_user") == args.max_posts_per_user
            and row.get("max_follows_per_user") == args.max_follows_per_user
        )
    if status == "profile_missing":
        return True
    return (
        status == "filtered_profile_counts"
        and row.get("min_followers") == args.min_followers
        and row.get("min_posts") == args.min_posts
    )


def validate_completed_fetch_limits(statuses: Iterable[dict[str, Any]], args: argparse.Namespace) -> None:
    mismatch = any(
        row.get("status") == "complete" and not status_is_done_for_filters(row, args)
        for row in statuses
    )
    if mismatch:
        raise RuntimeError(
            "Completed users in this output directory used different or unknown post/follow limits. "
            "Use a new --output-dir to change --max-posts-per-user or --max-follows-per-user."
        )


def fetch_data_for_candidates(
    args: argparse.Namespace,
    paths: dict[str, Path],
    candidate_dids: list[str],
) -> dict[str, Any]:
    ensure_csv(paths["outgoing_follows_edges"], DETAILED_FOLLOW_EDGE_FIELDS)

    client = make_appview_client(args)
    candidate_set = set(candidate_dids)
    existing_statuses = {
        did: row
        for did, row in latest_status_by_did(paths["status"]).items()
        if did in candidate_set
    }
    validate_completed_fetch_limits(existing_statuses.values(), args)
    initial_complete_users = sum(
        row.get("status") == "complete" and status_is_done_for_filters(row, args)
        for row in existing_statuses.values()
    )
    fetch_done = {did for did, row in existing_statuses.items() if status_is_done_for_filters(row, args)}
    initial_fetch_done = len(fetch_done)
    pending_dids = [did for did in candidate_dids if did not in fetch_done]
    if args.max_fetch_users:
        pending_dids = pending_dids[: args.max_fetch_users]
    total_users = len(candidate_dids)

    users_completed_this_run = 0
    users_filtered_this_run = 0
    users_failed_or_missing_this_run = 0
    retryable_failures_this_run = 0
    post_texts_written = 0
    follow_edges_written = 0
    fetch_log_step = five_percent_step(total_users)
    next_fetch_progress_log = ((initial_fetch_done // fetch_log_step) + 1) * fetch_log_step

    def save_status(did: str, status: str, **fields: Any) -> None:
        row = {"captured_at": utc_now(), "did": did, "status": status, **fields}
        append_jsonl(paths["status"], row)
        existing_statuses[did] = row

    def current_status_counts() -> Counter[str]:
        return Counter(
            row["status"] for row in existing_statuses.values() if isinstance(row.get("status"), str)
        )

    def emit_fetch_progress(done: bool = False) -> None:
        done_users = min(total_users, len(fetch_done) + retryable_failures_this_run)
        counts = current_status_counts()
        fields = {
            "complete_pct": percent_done(done_users, total_users),
            "done_users": done_users,
            "complete_users": sum(
                row.get("status") == "complete" and status_is_done_for_filters(row, args)
                for row in existing_statuses.values()
            ),
            "filtered_users": sum(
                row.get("status") == "filtered_profile_counts" and status_is_done_for_filters(row, args)
                for row in existing_statuses.values()
            ),
            "total_users": total_users,
            "failed_or_missing": sum(
                count for status, count in counts.items() if status not in {"complete", "filtered_profile_counts"}
            ),
            "api_requests": client.request_count,
        }
        if done:
            fields["done"] = True
        progress_log("fetch", **fields)

    def maybe_emit_fetch_progress() -> None:
        nonlocal next_fetch_progress_log
        progress_count = len(fetch_done) + retryable_failures_this_run
        if progress_count < next_fetch_progress_log:
            return
        emit_fetch_progress()
        while next_fetch_progress_log <= progress_count:
            next_fetch_progress_log += fetch_log_step

    emit_fetch_progress()

    for did_batch in iter_chunks(pending_dids, PROFILE_BATCH_SIZE):
        try:
            profiles = fetch_profiles(client, did_batch)
        except Exception as exc:
            log(f"Profile batch failed: {exc}")
            for did in did_batch:
                users_failed_or_missing_this_run += 1
                retryable_failures_this_run += 1
                save_status(did, "failed_profile_batch", error=str(exc))
            maybe_emit_fetch_progress()
            continue

        for did in did_batch:
            profile = profiles.get(did)
            if profile is None:
                users_failed_or_missing_this_run += 1
                fetch_done.add(did)
                save_status(did, "profile_missing")
                maybe_emit_fetch_progress()
                continue

            normalized_profile = normalize_profile(profile)
            handle = normalized_profile["handle"] if isinstance(normalized_profile["handle"], str) else None

            if not profile_passes_count_filters(normalized_profile, args.min_followers, args.min_posts):
                append_jsonl(paths["profiles_raw"], normalized_profile)
                save_status(
                    did,
                    "filtered_profile_counts",
                    handle=handle,
                    followers_count=normalized_profile["followers_count"],
                    posts_count=normalized_profile["posts_count"],
                    min_followers=args.min_followers,
                    min_posts=args.min_posts,
                )
                fetch_done.add(did)
                users_filtered_this_run += 1
                maybe_emit_fetch_progress()
                continue

            try:
                # getAuthorFeed is returned newest-first, so max_posts_per_user keeps the most recent texts.
                post_rows = fetch_author_post_texts(client, did, handle, args.max_posts_per_user)
                follow_rows = fetch_follows(client, did, handle, args.max_follows_per_user)
            except Exception as exc:
                log(f"Failed fetching {did}: {exc}")
                users_failed_or_missing_this_run += 1
                retryable_failures_this_run += 1
                save_status(did, "failed_fetch", handle=handle, error=str(exc))
                maybe_emit_fetch_progress()
                continue

            append_jsonl_rows(paths["posts_text"], post_rows)
            append_csv_rows(paths["outgoing_follows_edges"], DETAILED_FOLLOW_EDGE_FIELDS, follow_rows)
            append_jsonl(paths["profiles_raw"], normalized_profile)

            save_status(
                did,
                "complete",
                handle=handle,
                post_text_count=len(post_rows),
                outgoing_follow_edge_count=len(follow_rows),
                max_posts_per_user=args.max_posts_per_user,
                max_follows_per_user=args.max_follows_per_user,
                request_count_total=client.request_count,
            )

            fetch_done.add(did)
            users_completed_this_run += 1
            post_texts_written += len(post_rows)
            follow_edges_written += len(follow_rows)
            maybe_emit_fetch_progress()

    emit_fetch_progress(done=True)

    return {
        "already_done_users": initial_fetch_done,
        "fetch_done_users_total": len(fetch_done),
        "already_complete_users": initial_complete_users,
        "complete_users_total": sum(
            row.get("status") == "complete" and status_is_done_for_filters(row, args)
            for row in existing_statuses.values()
        ),
        "users_completed_this_run": users_completed_this_run,
        "filtered_users_total": sum(
            row.get("status") == "filtered_profile_counts" and status_is_done_for_filters(row, args)
            for row in existing_statuses.values()
        ),
        "users_filtered_this_run": users_filtered_this_run,
        "users_failed_or_missing_this_run": users_failed_or_missing_this_run,
        "post_texts_written_this_run": post_texts_written,
        "outgoing_follow_edges_written_this_run": follow_edges_written,
        "api_requests": client.request_count,
        "max_fetch_users": args.max_fetch_users,
    }


# ---------- Stage 4: final exports ----------


def require_pyarrow():
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise SystemExit(
            "Missing dependency: pyarrow. Run this with ./venv/bin/python "
            "or install project requirements first."
        ) from exc
    return pa, pq


def collect_selected_profile_dids(
    profiles_jsonl_path: Path,
    candidate_dids: list[str],
    min_followers: int,
    min_posts: int,
) -> tuple[list[str], dict[str, Any]]:
    latest_passes_filter: dict[str, bool] = {}
    candidate_set = set(candidate_dids)

    for row in read_jsonl(profiles_jsonl_path) or []:
        did = row.get("did")
        if isinstance(did, str) and did in candidate_set:
            latest_passes_filter[did] = profile_passes_count_filters(row, min_followers, min_posts)

    selected_dids = [did for did in candidate_dids if latest_passes_filter.get(did, False)]
    return selected_dids, {
        "profile_rows_considered": len(latest_passes_filter),
        "selected_users": len(selected_dids),
        "min_followers": min_followers,
        "min_posts": min_posts,
    }


def write_profile_descriptions_parquet(
    profiles_jsonl_path: Path,
    parquet_path: Path,
    allowed_dids: set[str],
) -> dict[str, Any]:
    pa, pq = require_pyarrow()
    schema = pa.schema([("did", pa.string()), ("description", pa.string())])
    parquet_path.parent.mkdir(parents=True, exist_ok=True)
    progress = ScanProgress("export_profiles", count_jsonl_rows(profiles_jsonl_path), "source_rows")
    latest_descriptions: dict[str, str] = {}
    scanned = 0
    for row in read_jsonl(profiles_jsonl_path) or []:
        scanned += 1
        did = row.get("did")
        if isinstance(did, str) and did in allowed_dids:
            latest_descriptions[did] = row.get("description") or ""
        progress.advance(scanned, 0)

    rows_written = 0
    with pq.ParquetWriter(parquet_path, schema) as writer:
        buffer: list[dict[str, str]] = []
        for did, description in latest_descriptions.items():
            buffer.append({"did": did, "description": description})
            if len(buffer) >= 50_000:
                writer.write_table(pa.Table.from_pylist(buffer, schema=schema))
                rows_written += len(buffer)
                buffer.clear()
        if buffer or rows_written == 0:
            writer.write_table(pa.Table.from_pylist(buffer, schema=schema))
            rows_written += len(buffer)

    progress.finish(scanned, rows_written)
    return {"profiles_parquet": parquet_path.name, "profiles_parquet_rows": rows_written}


def final_post_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        # AppView post fetching does not expose the original firehose sequence.
        "seq": None,
        "createdAt": row.get("created_at"),
        "author": row.get("did"),
        "text": row.get("text"),
        "action": "create",
        "cid": row.get("cid"),
    }


def post_identity(row: dict[str, Any]) -> str | None:
    """Identify a post across repeated fetches of the same user."""
    uri = row.get("uri")
    if isinstance(uri, str) and uri:
        return uri
    did, cid = row.get("did"), row.get("cid")
    if isinstance(did, str) and isinstance(cid, str) and cid:
        return f"{did}\0{cid}"
    return None


def write_posts_parquet(
    posts_jsonl_path: Path,
    parquet_path: Path,
    allowed_dids: set[str],
    batch_size: int = 50_000,
) -> dict[str, Any]:
    pa, pq = require_pyarrow()
    schema = pa.schema(
        [
            ("seq", pa.int64()),
            ("createdAt", pa.string()),
            ("author", pa.string()),
            ("text", pa.string()),
            ("action", pa.string()),
            ("cid", pa.string()),
        ]
    )

    parquet_path.parent.mkdir(parents=True, exist_ok=True)
    progress = ScanProgress("export_posts", count_jsonl_rows(posts_jsonl_path), "source_rows")
    rows_written = 0
    scanned = 0
    seen_posts: set[str] = set()
    with pq.ParquetWriter(parquet_path, schema) as writer:
        buffer: list[dict[str, Any]] = []
        for row in read_jsonl(posts_jsonl_path) or []:
            scanned += 1
            if row.get("did") in allowed_dids:
                identity = post_identity(row)
                if identity is None or identity not in seen_posts:
                    if identity is not None:
                        seen_posts.add(identity)
                    buffer.append(final_post_row(row))
                    if len(buffer) >= batch_size:
                        writer.write_table(pa.Table.from_pylist(buffer, schema=schema))
                        rows_written += len(buffer)
                        buffer.clear()
            progress.advance(scanned, rows_written)

        if buffer or rows_written == 0:
            writer.write_table(pa.Table.from_pylist(buffer, schema=schema))
            rows_written += len(buffer)

    progress.finish(scanned, rows_written)
    return {"posts_parquet": parquet_path.name, "posts_parquet_rows": rows_written}


def write_internal_follow_edges(
    outgoing_edges_path: Path,
    final_edges_path: Path,
    group_dids: set[str],
) -> dict[str, Any]:
    final_edges_path.parent.mkdir(parents=True, exist_ok=True)
    seen_edges: set[tuple[str, str]] = set()
    rows_written = 0
    progress = ScanProgress("export_follow_edges", count_csv_data_rows(outgoing_edges_path), "source_edges")
    scanned = 0

    with final_edges_path.open("w", encoding="utf-8", newline="") as output_handle:
        writer = csv.DictWriter(output_handle, fieldnames=FINAL_FOLLOW_EDGE_FIELDS)
        writer.writeheader()

        if not outgoing_edges_path.exists():
            progress.finish(0, 0)
            return {"follow_edges": final_edges_path.name, "internal_follow_edges_rows": 0}

        with outgoing_edges_path.open("r", encoding="utf-8", newline="") as input_handle:
            reader = csv.DictReader(input_handle)
            for row in reader:
                scanned += 1
                source_did = row.get("source_did")
                target_did = row.get("target_did")
                if source_did in group_dids and target_did in group_dids:
                    edge = (source_did, target_did)
                    if edge not in seen_edges:
                        seen_edges.add(edge)
                        writer.writerow({"source_did": source_did, "target_did": target_did})
                        rows_written += 1
                progress.advance(scanned, rows_written)

    progress.finish(scanned, rows_written)
    return {"follow_edges": final_edges_path.name, "internal_follow_edges_rows": rows_written}


def summarize_local_fetch_outputs(
    args: argparse.Namespace, paths: dict[str, Path], candidate_dids: list[str]
) -> dict[str, Any]:
    all_statuses = latest_status_by_did(paths["status"])
    statuses = [all_statuses[did] for did in candidate_dids if did in all_statuses]
    validate_completed_fetch_limits(statuses, args)
    status_counts = Counter(
        row["status"] for row in statuses if isinstance(row.get("status"), str)
    )
    fetch_done_users = sum(status_is_done_for_filters(row, args) for row in statuses)
    filtered_users = sum(
        row.get("status") == "filtered_profile_counts" and status_is_done_for_filters(row, args)
        for row in statuses
    )

    return {
        "source": "existing_local_files",
        "fetch_done_users_total": fetch_done_users,
        "complete_users_total": sum(
            row.get("status") == "complete" and status_is_done_for_filters(row, args)
            for row in statuses
        ),
        "filtered_users_total": filtered_users,
        "candidate_users": len(candidate_dids),
        "status_counts": dict(status_counts),
        "profiles_raw_rows": count_jsonl_rows(paths["profiles_raw"]),
        "posts_text_rows": count_jsonl_rows(paths["posts_text"]),
        "api_requests": 0,
    }


# ---------- Final metadata ----------


def write_manifest(
    args: argparse.Namespace,
    paths: dict[str, Path],
    candidate_count: int,
    discovery_summary: dict[str, Any],
    fetch_summary: dict[str, Any],
    export_summary: dict[str, Any],
) -> None:
    write_json(
        paths["manifest"],
        {
            "updated_at": utc_now(),
            "inputs": resolved_inputs(args),
            "sampling_frame": "BFS snowball over outgoing Bluesky follows",
            "seed_date": args.seed_date,
            "seed_users": args.seed_users,
            "snowball_depth": args.snowball_depth,
            "max_discovery_follows_per_user": args.max_discovery_follows_per_user,
            "candidate_count": candidate_count,
            "max_fetch_users": args.max_fetch_users,
            "min_followers": args.min_followers,
            "min_posts": args.min_posts,
            "max_posts_per_user": args.max_posts_per_user,
            "max_follows_per_user": args.max_follows_per_user,
            "progress_step_pct": PROGRESS_STEP_PCT,
            "log_file": display_path(LOG_FILE_PATH) if LOG_FILE_PATH is not None else None,
            "final_outputs": {
                "follow_edges": paths["follow_edges"].name,
                "profiles": paths["profiles_parquet"].name,
                "posts": paths["posts_parquet"].name,
            },
            "intermediate_outputs": {
                name: path.name
                for name, path in paths.items()
                if name
                not in {
                    "manifest",
                    "follow_edges",
                    "profiles_parquet",
                    "posts_parquet",
                }
            },
            "discovery_summary": discovery_summary,
            "fetch_summary": fetch_summary,
            "export_summary": export_summary,
        },
    )


# ---------- Main: readable stage listing ----------


def main() -> int:
    args = parse_args()
    validate_args(args)
    paths = output_paths(args.output_dir, args.seed_date)
    if (
        paths["candidate_dids"].exists()
        and not args.force_rediscover
        and not discovery_cache_matches(args, paths, DISCOVERY_CACHE_INPUTS)
    ):
        raise RuntimeError(
            "This output directory already contains a candidate sample with different or unknown "
            "seed/BFS settings. Use the saved settings to resume or choose a new --output-dir."
        )
    args.output_dir.mkdir(parents=True, exist_ok=True)
    log_file_path = setup_file_logging(args.output_dir)
    log(f"Logging to {display_path(log_file_path)}")
    log(f"RUN_INPUTS {json.dumps(resolved_inputs(args), ensure_ascii=False)}")

    # 1. Discover or load all BFS-collected DIDs.
    if args.fetch_only or args.export_only:
        if not discovery_cache_matches(args, paths, DISCOVERY_CACHE_INPUTS):
            raise RuntimeError(
                "Candidate discovery settings do not match this run. "
                "Pass the original seed and BFS options or run discovery again."
            )
        candidate_dids = read_did_file(paths["candidate_dids"])
        discovery_summary = {"method": "bfs_snowball", "reused": True, "candidate_users": len(candidate_dids)}
        if not candidate_dids:
            raise RuntimeError(f"No candidate DIDs found at {display_path(paths['candidate_dids'])}")
    else:
        candidate_dids, discovery_summary = discover_candidates_by_bfs(args, paths)

    # 2. Stop here when only the BFS user group is needed.
    if args.discover_only:
        write_manifest(args, paths, len(candidate_dids), discovery_summary, {"skipped": "discover-only"}, {})
        log(f"Wrote {len(candidate_dids):,} BFS candidate DIDs to {display_path(paths['candidate_dids'])}")
        return 0

    # 3. Fetch profile, authored post text, and outgoing follows for every BFS user.
    if args.export_only:
        fetch_summary = summarize_local_fetch_outputs(args, paths, candidate_dids)
        done_users = fetch_summary.get("fetch_done_users_total", fetch_summary["complete_users_total"])
        progress_log(
            "fetch",
            complete_pct=percent_done(done_users, len(candidate_dids)),
            done_users=done_users,
            complete_users=fetch_summary["complete_users_total"],
            filtered_users=fetch_summary.get("filtered_users_total", 0),
            total_users=len(candidate_dids),
            failed_or_missing=sum(
                count
                for status, count in fetch_summary["status_counts"].items()
                if status not in {"complete", "filtered_profile_counts"}
            ),
            api_requests=0,
            reused=True,
            done=True,
        )
    else:
        fetch_summary = fetch_data_for_candidates(args, paths, candidate_dids)

    # 4. Write final analysis outputs.
    selected_dids, selection_summary = collect_selected_profile_dids(
        paths["profiles_raw"],
        candidate_dids,
        args.min_followers,
        args.min_posts,
    )
    write_did_file(paths["selected_dids"], selected_dids)
    group_dids = set(selected_dids)
    progress_log(
        "export_user_selection",
        selection_pct=100.0,
        candidate_users=len(candidate_dids),
        selected_users=len(selected_dids),
        min_followers=args.min_followers,
        min_posts=args.min_posts,
        done=True,
    )
    export_summary: dict[str, Any] = {"selected_user_summary": selection_summary}
    export_summary.update(
        write_internal_follow_edges(
            paths["outgoing_follows_edges"],
            paths["follow_edges"],
            group_dids,
        )
    )
    export_summary.update(
        write_profile_descriptions_parquet(paths["profiles_raw"], paths["profiles_parquet"], group_dids)
    )
    export_summary.update(write_posts_parquet(paths["posts_text"], paths["posts_parquet"], group_dids))

    # 5. Write run metadata.
    write_manifest(args, paths, len(candidate_dids), discovery_summary, fetch_summary, export_summary)
    log(
        "Done. Final outputs: "
        f"{display_path(paths['follow_edges'])}, "
        f"{display_path(paths['profiles_parquet'])}, "
        f"{display_path(paths['posts_parquet'])}"
    )

    if args.max_fetch_users or args.export_only:
        return 0
    return 0 if fetch_summary.get("fetch_done_users_total", 0) >= len(candidate_dids) else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        log("Interrupted")
        raise SystemExit(130)
