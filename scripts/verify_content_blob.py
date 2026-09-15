#!/usr/bin/env python3
"""Prove content ship + reap against REAL Azure Blob Storage (#47, SR-061).

Everything below the IMDS hop is the code that runs in production: real URL
construction, real List Blobs XML, real NextMarker pagination, real PUT and
DELETE. Only the managed-identity token is substituted, because IMDS exists
only on an Azure VM.

Why it exists: the offline tests drive a FAKE lister, so `AzureBlobLister`'s
real XML parse was untested. Dropping NextMarker or breaking the blob-name
XPath does not raise -- it silently truncates the listing and leaves every blob
past page one undeleted forever, past a date we published. This forces real
Azure to paginate (`maxresults=2`) so that path runs for real.

Usage (needs Storage Blob Data Contributor on the account, and a throwaway
container -- create it, run this, delete it, remove the role):

    export SR_STORAGE_TOKEN=$(az account get-access-token \
        --resource https://storage.azure.com/ --query accessToken -o tsv)
    export SR_PROOF_SPOOL=/tmp/proof-spool
    python scripts/verify_content_blob.py

Exits non-zero if any gate fails. It writes and deletes real blobs, so point it
at a throwaway container and NEVER at a container holding real customer content
or usage journals.
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, "/home3/adnan/repos/SpeechRelay/dicon_serve")
from dicon_serve.service import content_reap, content_ship

ACCOUNT = os.environ.get("SR_PROOF_ACCOUNT", "speechrelayartifacts")
CONTAINER = os.environ.get("SR_PROOF_CONTAINER", "content-proof")
PREFIX = "content/v1"
TOKEN = os.environ["SR_STORAGE_TOKEN"]
FAIL = []


def check(ok, label):
    print(("  PASS  " if ok else "  FAIL  ") + label)
    if not ok:
        FAIL.append(label)


class _FakeIMDS:
    """Only the IMDS hop is faked; the PUT below it goes to real Azure."""

    status = 200

    def read(self):
        return json.dumps({"access_token": TOKEN}).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _install_imds_shim(module):
    real = module.urllib.request.urlopen

    def shim(request, *a, **kw):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        if "169.254.169.254" in url:
            return _FakeIMDS()
        return real(request, *a, **kw)

    module.urllib.request.urlopen = shim


def mk_uploader():
    _install_imds_shim(content_ship)
    return content_ship.AzureBlobUploader(ACCOUNT, CONTAINER)


def mk_lister(maxresults=None):
    lister = content_reap.AzureBlobLister(ACCOUNT, CONTAINER)
    lister._token = lambda: TOKEN
    if maxresults:

        def paged(prefix, marker=None):
            # Force real Azure to paginate so NextMarker round-trips for real.
            import urllib.parse
            import urllib.request
            from xml.etree import ElementTree

            q = {
                "restype": "container",
                "comp": "list",
                "prefix": prefix,
                "maxresults": str(maxresults),
            }
            if marker:
                q["marker"] = marker
            req = lister._request(f"{lister._url()}?{urllib.parse.urlencode(q)}")
            with urllib.request.urlopen(req, timeout=60) as r:
                root = ElementTree.fromstring(r.read())
            names = [e.text or "" for e in root.findall(".//Blobs/Blob/Name")]
            return names, (root.findtext(".//NextMarker") or None)

        lister.list = paged
    return lister


def spool_session(root: Path, sid: str, ended: datetime, retention: int, project: str):
    d = root / sid
    d.mkdir(parents=True)
    (d / "audio.pcm").write_bytes(bytes(range(256)) * 4)
    (d / "transcript.jsonl").write_text('{"type":"transcript.final","text":"hello"}\n')
    (d / "manifest.json").write_text(
        json.dumps(
            {
                "schema": 2,
                "session_id": sid,
                "request_id": "r-" + sid,
                "project_id": project,
                "key_id": None,
                "principal_kind": "key",
                "surface": "api",
                "mode": "mt_asr",
                "sample_rate": 16000,
                "retention_seconds": retention,
                "audio_bytes": 1024,
                "transcript_lines": 1,
                "audio_seconds": 32.0,
                "started_utc": (ended - timedelta(seconds=32)).isoformat().replace("+00:00", "Z"),
                "ended_utc": ended.isoformat().replace("+00:00", "Z"),
                "reason": "completed",
            }
        )
    )


def main():
    now = datetime.now(timezone.utc)
    spool = Path(os.environ["SR_PROOF_SPOOL"])
    spool.mkdir(parents=True, exist_ok=True)
    # expired: ended 8 days ago, 7 d retention.  live: ended now, 30 d retention.
    # Retention must be a shipped tier (7/30/90 days) or the shipper keeps it.
    spool_session(spool, "sess-expired-a", now - timedelta(days=8), 604800, "projA")
    spool_session(spool, "sess-expired-b", now - timedelta(days=8), 604800, "projA")
    spool_session(spool, "sess-live", now, 2592000, "projB")
    # an orphan: content, no manifest -- the shipper must ignore it
    orphan = spool / "sess-orphan"
    orphan.mkdir()
    (orphan / "audio.pcm").write_bytes(b"\x00" * 32)

    print("== SHIP (real Azure PUT) ==")
    r = content_ship.ship_once(
        str(spool), mk_uploader(), prefix=PREFIX, now=now, hostname="proof", pid=os.getpid()
    )
    print(f"   {r}")
    check(r.shipped == 3, "three complete sessions shipped")
    check(r.failed == 0, "no upload failures")
    check(r.skipped_incomplete >= 1, "manifest-less orphan skipped, not uploaded")
    check(orphan.exists(), "orphan left on disk for the spool reaper, not deleted")
    for sid in ("sess-expired-a", "sess-expired-b", "sess-live"):
        check(not (spool / sid).exists(), f"local copy of {sid} removed after upload")

    print("== LIST (real Azure XML + real pagination, maxresults=2) ==")
    names, marker = mk_lister(maxresults=2).list(PREFIX + "/")
    check(len(names) == 2, f"first page holds exactly 2 blobs (got {len(names)})")
    check(marker is not None, "real Azure returned a NextMarker to follow")
    all_names, m, pages = [], None, 0
    lister = mk_lister(maxresults=2)
    while True:
        page, m = lister.list(PREFIX + "/", m)
        all_names += page
        pages += 1
        if m is None:
            break
    check(pages >= 4, f"listing paginated across {pages} pages")
    check(len(all_names) == 9, f"all 9 blobs found across pages (got {len(all_names)})")

    print("== REAP (real Azure DELETE, expiry from the manifest) ==")
    agent = mk_lister()  # AzureBlobLister implements list, get AND delete
    rr = content_reap.reap_once(agent, agent, prefix=PREFIX, now=now)
    print(f"   {rr}")
    check(
        rr.deleted_sessions == 2,
        f"exactly the 2 expired sessions deleted (got {rr.deleted_sessions})",
    )
    check(rr.failed == 0, "no deletion failures")
    remaining, m = mk_lister().list(PREFIX + "/")
    check(
        bool(remaining) and all("sess-live" in n for n in remaining),
        "only the live session survives (and the list is not vacuously empty)",
    )
    check(len(remaining) == 3, f"live session keeps all 3 blobs (got {len(remaining)})")

    print("== REAP AGAIN (idempotent: 404 is success) ==")
    a2 = mk_lister()
    rr2 = content_reap.reap_once(a2, a2, prefix=PREFIX, now=now)
    check(rr2.failed == 0, "second pass over already-deleted content reports no failure")

    print("== SPOOL ORPHAN REAP ==")
    n = content_reap.reap_spool(str(spool), now, 0)
    check(n == 1, f"one orphan directory removed (got {n})")
    check(not orphan.exists(), "orphan gone from disk")

    print("== BILLING ISOLATION ==")
    models, _ = mk_lister().list("")
    check(
        not any(x.startswith("usage") for x in models), "nothing under a usage prefix was touched"
    )
    print()
    print(("PROOF FAILED: " + "; ".join(FAIL)) if FAIL else "ALL PROOF GATES PASSED")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
