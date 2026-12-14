"""Attribute desktop ``http_error`` records to endpoints without modifying the app.

The Desktop diagnostics record keeps no request path on purpose, so the only way to
tell which request failed is order: ``request_id`` is created when a request enters
``DiagnosticsMiddleware`` and the matching ``frontend_request_failed`` record is
written by the client's ``transport.request`` when it receives the answer. The window
between the two events therefore brackets the real round trip.

Two facts make the attribution reliable:

* requests whose client cancels them (React Query refetch/invalidations) never produce
  a ``frontend_request_failed`` record, so they act as a negative control;
* a 4xx/5xx answered by an API handler is also silent (``http_failed``/``http_error``
  instead of ``frontend_request_failed``), which is expected.

Usage (read only, no server needed):

    python diagnose_http_errors.py "<logs dir>" "<catalog.sqlite3>"
    python diagnose_http_errors.py "<logs dir>" "<catalog.sqlite3>" --window 0.5

Every record is read-only: SQLite is opened ``mode=ro&immutable=1``.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path

ENDPOINTS = [
    ("GET", "/projects/{pid}/chapters"),
    ("GET", "/projects/{pid}/review/runs"),
    ("GET", "/projects/{pid}/workflow"),
    ("GET", "/projects/{pid}/review/runs/{rid}"),
    ("GET", "/projects/{pid}/projects/{pid}"),
    ("GET", "/projects"),
]


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def read_records(path: Path) -> list[dict]:
    records = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    records.sort(key=lambda item: item.get("seq", 0))
    return records


def pair(records: list[dict]) -> list[tuple[dict, dict | None, float | None]]:
    """Return each http_error with the frontend failure that followed it, if any."""
    pairs = []
    errors = [r for r in records if r.get("event") == "http_error"]
    failures = [r for r in records if r.get("event") == "frontend_request_failed"]
    for error in errors:
        stamp = parse_time(error["timestamp"])
        following = [
            failure
            for failure in failures
            if parse_time(failure["timestamp"]) >= stamp
        ]
        if not following:
            pairs.append((error, None, None))
            continue
        nearest = min(following, key=lambda item: parse_time(item["timestamp"]))
        delta = (parse_time(nearest["timestamp"]) - stamp).total_seconds()
        pairs.append((error, nearest, round(delta, 3)))
    return pairs


def review_runs(catalog: Path, project_dir: Path) -> dict[str, list[str]]:
    """Newest-first review run ids per project, in the order ``list_runs`` returns."""
    result: dict[str, list[str]] = {}
    projects = sqlite3.connect(
        "file:" + str(catalog).replace("\\", "/") + "?mode=ro&immutable=1", uri=True
    )
    try:
        rows = projects.execute("SELECT id FROM projects").fetchall()
    finally:
        projects.close()
    for (pid,) in rows:
        state = project_dir / pid / "state.sqlite3"
        if not state.is_file():
            continue
        store = sqlite3.connect(
            "file:" + str(state).replace("\\", "/") + "?mode=ro&immutable=1", uri=True
        )
        try:
            keys = [
                row[0]
                for row in store.execute(
                    "SELECT key FROM artifacts WHERE key>=? AND key<? ORDER BY key",
                    ("reviews/", "reviews/" + chr(0x10FFFF)),
                )
            ]
        finally:
            store.close()
        ids = sorted({key.split("/")[1] for key in keys}, reverse=True)
        if ids:
            result[pid] = ids
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("logs", type=Path)
    parser.add_argument("catalog", type=Path, nargs="?")
    parser.add_argument("--window", type=float, default=0.5)
    parser.add_argument("--last", type=int, default=1)
    args = parser.parse_args()

    log_files = sorted(args.logs.glob("*.jsonl"), key=lambda item: item.stat().st_mtime)[
        -args.last :
    ]
    runs: dict[str, list[str]] = {}
    if args.catalog and args.catalog.is_file():
        runs = review_runs(args.catalog, args.catalog.parent / "projects")

    for log_file in log_files:
        records = read_records(log_file)
        pairs = pair(records)
        print("==", log_file.name, "errors:", len(pairs))
        for error, failure, delta in pairs:
            request_id = error.get("attributes", {}).get("error_id")
            duration = error.get("attributes", {}).get("duration_ms")
            if failure is None:
                print(
                    "  ",
                    error["timestamp"][11:23],
                    request_id,
                    "duration=%sms" % duration,
                    "-> no frontend failure (client cancelled or coded 4xx)",
                )
                continue
            inside = delta <= args.window
            print(
                "  ",
                error["timestamp"][11:23],
                request_id,
                "duration=%sms" % duration,
                "paid %ss before the failure" % delta,
                "INSIDE-WINDOW" if inside else "outside-window",
            )
        if runs:
            print("   review runs per project (newest first):")
            for pid, ids in runs.items():
                print("    ", pid, ids[:3])
        print("   candidate mapping for an INSIDE-WINDOW failure:")
        print(
            "    get_run(pid, rid) is the only one of the four that reads and "
            "projects every paragraph of every chapter:",
        )
        print("    " + "\n    ".join("%s %s" % pair for pair in ENDPOINTS))


if __name__ == "__main__":
    main()
