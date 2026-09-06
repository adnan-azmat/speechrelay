"""Guard the key-record contract shared with the control plane.

`speechrelay-control` (issue #68, SR-100) issues API keys over HTTP and writes
the record this worker later verifies.  It cannot import this package, so it
vendors `dicon_serve/service/keystore.py` byte-for-byte at
`interop/dicon_serve_keystore.py` and runs THAT code in its own test tier.

This test is the other half of that arrangement: it fails when `keystore.py`
changes, so a format drift here cannot silently invalidate the vendored copy
over there.  The fix for a failure is not to delete the pin — it is to
re-vendor (`scripts/revendor-keystore.sh` in `speechrelay-control`) and update
both hashes in the same change.

The format assertions below are the parts the control plane actually
reimplements in TypeScript.  They are pinned separately from the file hash so a
failure says whether the wire contract moved or only the source text did.
"""

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

from dicon_serve.service import keystore
from dicon_serve.service.keystore import (
    _ALPHABET,
    _KEY_ID_LENGTH,
    _PARTITION,
    _SECRET_LENGTH,
    _stamp,
    _unstamp,
)

# sha256 of dicon_serve/service/keystore.py as vendored into
# per-project attribution (#21/SR-021); speechrelay-control must
# re-vendor because its Replace writes must preserve the new fields.
PINNED_KEYSTORE_SHA256 = "7e653be23970f1c3f4c67947adf4cec5cf20b65645093a4f7f1f473bbf39bdfe"

_SOURCE = Path(keystore.__file__)


def test_vendored_keystore_source_is_unchanged():
    actual = hashlib.sha256(_SOURCE.read_bytes()).hexdigest()
    assert actual == PINNED_KEYSTORE_SHA256, (
        "dicon_serve/service/keystore.py changed. speechrelay-control vendors "
        "this file verbatim and runs it against records it writes, so re-vendor "
        "it there (scripts/revendor-keystore.sh) and update PINNED_KEYSTORE_SHA256 "
        f"here to {actual} in the same change."
    )


def test_token_shape_is_what_the_control_plane_generates():
    assert _ALPHABET == "abcdefghijklmnopqrstuvwxyz234567"
    assert len(_ALPHABET) == 32, "a non-32 alphabet makes byte & 31 selection biased"
    assert (_KEY_ID_LENGTH, _SECRET_LENGTH) == (16, 32)
    assert _PARTITION == "apikey"


def test_stamp_format_is_parseable_by_the_python_the_image_ships():
    """The image is python:3.10; `fromisoformat` there rejects a `Z` suffix.

    It also accepts only 0, 3 or 6 fractional digits, so the control plane
    always emits exactly 6.  Asserting the emitted shape rather than the
    rejection keeps this test independent of the interpreter it runs under.
    """
    stamped = _stamp(datetime(2026, 8, 25, 6, 26, 52, 225826, tzinfo=timezone.utc))
    assert stamped == "2026-08-25T06:26:52.225826+00:00"
    assert "Z" not in stamped
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}\+00:00", stamped)
    assert _unstamp(stamped) == datetime(2026, 8, 25, 6, 26, 52, 225826, tzinfo=timezone.utc)


def test_record_fields_are_the_twelve_the_control_plane_writes():
    stored = keystore._StoredKey(
        keystore.KeyRecord("a" * 16, "label", datetime.now(timezone.utc), None, None),
        b"\x00" * 16,
        b"\x11" * 32,
    )
    assert set(keystore._encode(stored)) == {
        "key_id",
        "label",
        "created_at",
        "revoked_at",
        "last_used_at",
        "quota_audio_seconds",
        "consumed_audio_seconds",
        "expires_at",
        "scopes",
        "project_id",
        "salt",
        "digest",
    }
    assert set(keystore._entity(stored)) == {
        "PartitionKey",
        "RowKey",
        "key_id",
        "label",
        "created_at",
        "revoked_at",
        "last_used_at",
        "quota_audio_seconds",
        "consumed_audio_seconds",
        "expires_at",
        "scopes",
        "project_id",
        "salt",
        "digest",
    }


def test_digest_hashes_raw_salt_bytes_not_their_hex():
    """The control plane must hex-decode the salt before hashing it."""
    salt, secret = bytes.fromhex("00112233445566778899aabbccddeeff"), "a" * 32
    expected = hashlib.sha256(salt + secret.encode("ascii")).hexdigest()
    assert (
        expected != hashlib.sha256(salt.hex().encode("ascii") + secret.encode("ascii")).hexdigest()
    )
    stored = keystore._decode(
        {
            "key_id": "b" * 16,
            "label": "l",
            "created_at": _stamp(datetime.now(timezone.utc)),
            "revoked_at": None,
            "last_used_at": None,
            "salt": salt.hex(),
            "digest": expected,
        }
    )
    assert stored.digest == bytes.fromhex(expected)
    assert stored.salt == salt


def test_unknown_fields_survive_decode_but_not_a_file_store_rewrite():
    """Records may carry extra fields; the FILE store drops them on mutation.

    Later tickets attach `plan_code` and quota fields to the key record.  The
    decoder ignores unknown keys, so the worker keeps verifying — but
    `FileKeyStore` rewrites the whole file through `_encode` on every mutation,
    which discards them.  `TableKeyStore` patches with MERGE and preserves
    them, and production uses Azure Table.  Pinned here so nobody assumes the
    file backend is a faithful stand-in for production.
    """
    stored = keystore._decode(
        {
            "key_id": "c" * 16,
            "label": "l",
            "created_at": _stamp(datetime.now(timezone.utc)),
            "revoked_at": None,
            "last_used_at": None,
            "salt": "00" * 16,
            "digest": "11" * 32,
            "plan_code": "starter",
            "org_id": "an-org",
        }
    )
    assert stored.record.key_id == "c" * 16
    assert "plan_code" not in keystore._encode(stored)
