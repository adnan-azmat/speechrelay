#!/usr/bin/env python
"""Credential-free readiness probe for the public SpeechRelay surfaces (#41).

Reads only public URLs and needs no Azure, Vercel or database credential, so
it can run from any machine and can never start compute. The owner declares
whether an operating window is open (#92); the probe cannot tell intended
downtime from failure by itself:

- ``--window closed``: the four sites and control's health must answer, and
  the fleet is expected down (``api`` /ready 530, control reports "down").
- ``--window open``: additionally the worker path must be ready and control
  must see it.

With ``--state FILE`` it counts consecutive failing runs and exits 2 once the
count reaches ``--alert-after`` (default 3), so a scheduler can alert on
repeated failures rather than on one blip. The interval and threshold are
chosen policy values, not measured SLOs.

    python scripts/readiness_probe.py --window open --state /tmp/probe.json

Exit status: 0 all checks passed, 1 a check failed, 2 the alert threshold is
reached. Prints one JSON object; it never prints a response body.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SITES = {
    "www": "https://www.speechrelay.online/",
    "docs": "https://docs.speechrelay.online/",
    "play": "https://play.speechrelay.online/",
    "app": "https://app.speechrelay.online/",
}
CONTROL_HEALTH = "https://app.speechrelay.online/api/health"
FLEET_STATUS = "https://app.speechrelay.online/api/playground/status"
WORKER_READY = "https://api.speechrelay.online/ready"
# Cloudflare's "origin unreachable" status: the tunnel has no connector, which
# is what a closed window looks like from outside.
TUNNEL_DOWN = 530


def fetch(url: str, timeout: float) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers={"User-Agent": "speechrelay-readiness-probe"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(4096)
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, b""


def json_field(body: bytes, *path: str) -> object:
    try:
        value: object = json.loads(body)
    except ValueError:
        return None
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def evaluate(window: str, fetcher=fetch, timeout: float = 10.0) -> list[dict]:
    """One result per check: name, ok, and what was observed."""
    results = []
    for name, url in SITES.items():
        status, _ = fetcher(url, timeout)
        results.append({"check": f"site:{name}", "ok": status == 200, "status": status})

    status, body = fetcher(CONTROL_HEALTH, timeout)
    schema = json_field(body, "schema", "state")
    # "ahead" is the brief, expected state between a migration and the deploy
    # that expects it; "behind" is the #198 outage.
    results.append(
        {
            "check": "control:health",
            "ok": status == 200 and schema in ("level", "ahead"),
            "status": status,
            "schema": schema,
        }
    )

    want_up = window == "open"
    status, body = fetcher(FLEET_STATUS, timeout)
    fleet = json_field(body, "fleet")
    results.append(
        {
            "check": "control:fleet",
            "ok": status == 200 and fleet == ("up" if want_up else "down"),
            "status": status,
            "fleet": fleet,
        }
    )

    status, _ = fetcher(WORKER_READY, timeout)
    results.append(
        {
            "check": "worker:ready",
            "ok": status == 200 if want_up else status == TUNNEL_DOWN,
            "status": status,
        }
    )
    return results


def record(state_path: Path | None, failed: bool) -> int:
    """Consecutive failing runs, persisted between invocations."""
    if state_path is None:
        return int(failed)
    try:
        previous = int(json.loads(state_path.read_text()).get("consecutive_failures", 0))
    except (OSError, ValueError, AttributeError):
        previous = 0
    count = previous + 1 if failed else 0
    state_path.write_text(json.dumps({"consecutive_failures": count, "at": time.time()}))
    return count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--window", choices=("open", "closed"), required=True)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--alert-after", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args(argv)

    results = evaluate(args.window, timeout=args.timeout)
    failed = [r["check"] for r in results if not r["ok"]]
    consecutive = record(args.state, bool(failed))
    alert = bool(failed) and consecutive >= args.alert_after
    print(
        json.dumps(
            {
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "window": args.window,
                "ok": not failed,
                "failed": failed,
                "consecutive_failures": consecutive,
                "alert": alert,
                "checks": results,
            }
        )
    )
    return 2 if alert else 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
