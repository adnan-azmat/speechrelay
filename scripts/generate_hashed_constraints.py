#!/usr/bin/env python3
"""Regenerate constraints-linux-py310.txt with a --hash=sha256:... per pin.

Item A of GitHub issue #12 (SR-004): the constraints file at the repo root
carries 188 `name==version` pins and zero hashes. A `==` pin constrains which
*version* a resolver picks, not which *file* that version resolves to, and
`docker/Dockerfile` resolves across two indexes (the PyTorch CPU wheel index
and PyPI). Without hashes, the same `name==version` served by either host
would be silently accepted.

This script does NOT change any pinned version. It reads the existing
constraints file, and for every `name==version` line, downloads the file pip
would actually install and records its sha256. Output preserves line order
and comments exactly, so a diff against the previous file shows only the
appended hashes (plus the regenerated provenance line).

Mechanism, per package:
    1. `pip download --no-deps` into a scratch directory, using the SAME
       two-index configuration `docker/Dockerfile`'s torch install layer uses
       (--index-url https://download.pytorch.org/whl/cpu --extra-index-url
       https://pypi.org/simple). Using a single, PyPI-only index here would
       silently hash the CUDA build of torch instead of the pinned `+cpu`
       build, since plain PyPI does not publish the `+cpu` local version at
       all — pip would instead resolve the nearest plausible match or fail,
       neither of which is what we want recorded.
    2. `pip hash` the downloaded file to get its sha256.
    3. Append `--hash=sha256:<digest>` to that pin's line.

Usage:
    python scripts/generate_hashed_constraints.py
    python scripts/generate_hashed_constraints.py --check   # verify, no write
    python scripts/generate_hashed_constraints.py \
        --constraints constraints-linux-py310.txt \
        --index-url https://download.pytorch.org/whl/cpu \
        --extra-index-url https://pypi.org/simple

Only ever run this on a login node (network access, no model, no audio) or
equivalent — never inside a Slurm compute job, which usually has no outbound
network. It is safe to run repeatedly; the previous file's hashes are always
recomputed from scratch rather than trusted, so a supply-chain substitution
between runs would show up as a changed hash rather than being silently kept.
"""

from __future__ import annotations

import argparse
import datetime
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

PIN_RE = re.compile(r"^([A-Za-z0-9._-]+)==([A-Za-z0-9.+!_-]+)(\s.*)?$")

DEFAULT_INDEX_URL = "https://download.pytorch.org/whl/cpu"
DEFAULT_EXTRA_INDEX_URL = "https://pypi.org/simple"

# nemo-toolkit==2.8.0rc0 was never published to any index (docker/Dockerfile's
# own comment says so, and `pip download` confirms it: PyPI lists every other
# 2.x release but not this rc). docker/Dockerfile installs it from a direct
# GitHub source-archive URL for the pinned commit, not from an index, so its
# hash has to come from a `#sha256=...` fragment on THAT url
# (scripts/generate_hashed_constraints.py cannot produce it, and neither can
# pip download/pip hash against an index). The name==version pin stays in the
# constraints file unhashed; it only disambiguates the version pip's resolver
# sees once the sdist is unpacked, and does no downloading of its own.
SKIP_NAMES = {"nemo-toolkit"}


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--constraints",
        default="constraints-linux-py310.txt",
        help="constraints file to read and (unless --check) rewrite in place",
    )
    p.add_argument("--index-url", default=DEFAULT_INDEX_URL)
    p.add_argument("--extra-index-url", default=DEFAULT_EXTRA_INDEX_URL)
    p.add_argument(
        "--python-executable",
        default=sys.executable,
        help="interpreter whose pip does the downloading and hashing "
        "(must be pip 26.1.2 on CPython 3.10/linux-x86_64 to match the "
        "target the constraints file is generated for)",
    )
    p.add_argument(
        "--check",
        action="store_true",
        help="recompute hashes and print a diff-style report; do not write",
    )
    p.add_argument(
        "--slurm-job",
        default=None,
        help="Slurm job id to record in the provenance header, if run under one",
    )
    return p.parse_args(argv)


def strip_existing_hash(rest: str | None) -> str:
    """Drop any pre-existing --hash=... trailer so re-runs are idempotent."""
    if not rest:
        return ""
    rest = re.sub(r"\s*--hash=sha256:[0-9a-f]{64}", "", rest)
    return rest


def download_and_hash(
    name: str,
    version: str,
    python_executable: str,
    index_url: str,
    extra_index_url: str,
    work_dir: pathlib.Path,
) -> str:
    dest = work_dir / name
    dest.mkdir(parents=True, exist_ok=True)
    spec = f"{name}=={version}"
    cmd = [
        python_executable,
        "-m",
        "pip",
        "download",
        "--no-deps",
        "--no-cache-dir",
        "--dest",
        str(dest),
        "--index-url",
        index_url,
        "--extra-index-url",
        extra_index_url,
        spec,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"pip download failed for {spec}:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
    files = [f for f in dest.iterdir() if f.is_file()]
    if len(files) != 1:
        raise RuntimeError(f"expected exactly one downloaded file for {spec}, got {files}")
    hash_cmd = [python_executable, "-m", "pip", "hash", str(files[0])]
    hash_result = subprocess.run(hash_cmd, capture_output=True, text=True)
    if hash_result.returncode != 0:
        raise RuntimeError(f"pip hash failed for {files[0]}:\n{hash_result.stderr}")
    # `pip hash` prints "<path>:\n--hash=sha256:<digest>"
    match = re.search(r"--hash=sha256:([0-9a-f]{64})", hash_result.stdout)
    if not match:
        raise RuntimeError(f"could not parse pip hash output for {spec}: {hash_result.stdout!r}")
    return match.group(1)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    constraints_path = pathlib.Path(args.constraints)
    lines = constraints_path.read_text().splitlines()

    pins_seen = 0
    new_lines: list[str] = []
    work_dir = pathlib.Path(tempfile.mkdtemp(prefix="dicon-hash-gen-"))
    try:
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("# Generated by"):
                stamp = datetime.date.today().isoformat()
                job = (
                    f"Slurm job {args.slurm_job}"
                    if args.slurm_job
                    else "generate_hashed_constraints.py"
                )
                new_lines.append(
                    f"# Generated by {job} on {stamp}, hashes added by "
                    f"scripts/generate_hashed_constraints.py."
                )
                continue
            if not stripped or stripped.startswith("#"):
                new_lines.append(line)
                continue
            match = PIN_RE.match(stripped)
            if not match:
                raise RuntimeError(f"line does not look like a name==version pin: {line!r}")
            name, version, _rest = match.groups()
            pins_seen += 1
            if name.lower() in SKIP_NAMES:
                print(
                    f"[{pins_seen}] skipping {name}=={version} "
                    "(not on any index; hashed via its own direct-URL fragment instead)",
                    file=sys.stderr,
                )
                new_lines.append(f"{name}=={version}")
                continue
            print(f"[{pins_seen}] hashing {name}=={version} ...", file=sys.stderr)
            digest = download_and_hash(
                name,
                version,
                args.python_executable,
                args.index_url,
                args.extra_index_url,
                work_dir,
            )
            new_lines.append(f"{name}=={version} --hash=sha256:{digest}")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    new_text = "\n".join(new_lines) + "\n"

    if args.check:
        old_text = constraints_path.read_text()
        if old_text == new_text:
            print("no changes")
            return 0
        print("constraints file would change (hashes recomputed differ)")
        return 1

    constraints_path.write_text(new_text)
    print(f"wrote {pins_seen} hashed pins to {constraints_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
