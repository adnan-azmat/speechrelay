"""Command-line transcription for SE-DiCoN-en on CPU.

    python -m dicon_serve --wav meeting.wav --nemo-path se_dicon.nemo --quantize

Prints one transcript per detected speaker plus a speed and memory report. With
`--enroll name=clean.wav` enables target-speaker mode and returns only that
enrolled speaker.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np


def _keystore_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dicon_serve key")
    commands = parser.add_subparsers(dest="command", required=True)
    issue = commands.add_parser("issue", help="issue a token (printed once)")
    issue.add_argument("label")
    issue.add_argument("--ttl-seconds", type=float)
    issue.add_argument("--scope", action="append", default=[])
    issue.add_argument("--project-id")
    revoke = commands.add_parser("revoke", help="revoke a key id")
    revoke.add_argument("key_id")
    commands.add_parser("list", help="list issued keys")
    return parser


async def _key_command(argv: list[str]) -> int:
    from dicon_serve.service.server import build_key_store_from_env

    args = _keystore_parser().parse_args(argv)
    store = build_key_store_from_env(os.environ)
    if store is None:
        raise SystemExit("DICON_KEYSTORE must be configured for key administration")
    if args.command == "issue":
        issued = await store.issue(
            label=args.label,
            ttl_seconds=args.ttl_seconds,
            scopes=tuple(args.scope),
            project_id=args.project_id,
        )
        print(issued.token)
        print("This token cannot be recovered; save it now.")
    elif args.command == "revoke":
        if not await store.revoke(args.key_id):
            raise SystemExit(f"unknown or already revoked key id: {args.key_id}")
        print(f"revoked {args.key_id}")
    else:
        for record in await store.list_keys():
            print(
                "\t".join(
                    (
                        record.key_id,
                        record.label,
                        record.created_at.isoformat(),
                        "" if record.revoked_at is None else record.revoked_at.isoformat(),
                        "" if record.last_used_at is None else record.last_used_at.isoformat(),
                        "" if record.expires_at is None else record.expires_at.isoformat(),
                        ",".join(record.scopes),
                        "" if record.project_id is None else record.project_id,
                        "expired"
                        if (
                            record.expires_at is not None
                            and record.expires_at <= datetime.now(timezone.utc)
                        )
                        else "",
                    )
                )
            )
    return 0


def _usage_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dicon_serve usage")
    commands = parser.add_subparsers(dest="command", required=True)
    ship = commands.add_parser("ship", help="rotate and upload usage journal batches")
    ship.add_argument("--dry-run", action="store_true")
    ship.add_argument("--wait", action="store_true", help="wait for a running ship to finish")
    lago = commands.add_parser("lago-push", help="post aggregated usage events to Lago")
    lago.add_argument("input_dir")
    lago.add_argument("--dry-run", action="store_true")
    return parser


def _usage_command(argv: list[str]) -> int:
    args = _usage_parser().parse_args(argv)
    if args.command == "lago-push":
        from dicon_serve.service.usage_lago import lago_push

        try:
            result, events = lago_push(
                args.input_dir,
                endpoint=os.environ.get("DICON_LAGO_ENDPOINT"),
                api_key_file=os.environ.get("DICON_LAGO_API_KEY_FILE"),
                event_code=os.environ.get("DICON_LAGO_EVENT_CODE", "audio_seconds"),
                dry_run=args.dry_run,
            )
        except (RuntimeError, ValueError) as exc:
            print(f"usage lago-push: {exc}", file=sys.stderr)
            return 1
        if args.dry_run:
            for event in events:
                print(json.dumps(event, sort_keys=True, separators=(",", ":")))
        print(
            f"usage lago-push: events posted={result.posted} "
            f"duplicates={result.duplicates} failures={result.failed}"
        )
        return 1 if result.failed else 0

    from dicon_serve.service.usage_ship import (
        AzureBlobUploader,
        default_identity,
        pending_files,
        ship_once,
    )

    journal = os.environ.get("DICON_USAGE_JOURNAL")
    account = os.environ.get("DICON_USAGE_BLOB_ACCOUNT")
    if not journal or not account:
        raise SystemExit("DICON_USAGE_JOURNAL and DICON_USAGE_BLOB_ACCOUNT must be configured")
    prefix = os.environ.get("DICON_USAGE_BLOB_PREFIX", "usage/v1")
    container = os.environ.get("DICON_USAGE_BLOB_CONTAINER", "usage")
    now, hostname, pid = default_identity()
    if args.dry_run:
        from pathlib import Path

        journal_path = Path(journal)
        batches = pending_files(journal)
        if journal_path.exists() and journal_path.stat().st_size:
            from dicon_serve.service.usage_ship import _pending_name

            batches.append(journal_path.with_name(_pending_name(journal_path, now, hostname, pid)))
        for batch in sorted(batches, key=lambda path: path.name):
            size = batch.stat().st_size if batch.exists() else journal_path.stat().st_size
            print(f"{batch.name}\t{size}")
        return 0
    result = ship_once(
        journal,
        AzureBlobUploader(account, container),
        prefix=prefix,
        now=now,
        hostname=hostname,
        pid=pid,
        wait=args.wait,
    )
    if result.failed:
        print(f"usage ship failed for {result.failed} batch(es)", file=sys.stderr)
        return 1
    return 0


def _content_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dicon_serve content")
    commands = parser.add_subparsers(dest="command", required=True)
    ship = commands.add_parser("ship", help="upload completed session recordings")
    ship.add_argument("--dry-run", action="store_true")
    ship.add_argument("--wait", action="store_true", help="wait for a running ship to finish")
    reap = commands.add_parser("reap", help="delete expired uploaded session recordings")
    reap.add_argument("--dry-run", action="store_true")
    delete = commands.add_parser(
        "delete", help="delete a project's or session's uploaded recordings"
    )
    delete.add_argument("--project-id")
    delete.add_argument("--session-id")
    delete.add_argument("--dry-run", action="store_true")
    return parser


def _content_command(argv: list[str]) -> int:
    args = _content_parser().parse_args(argv)
    spool = os.environ.get("DICON_CONTENT_SPOOL")
    account = os.environ.get("DICON_CONTENT_BLOB_ACCOUNT")
    if not spool or not account:
        raise SystemExit("DICON_CONTENT_SPOOL and DICON_CONTENT_BLOB_ACCOUNT must be configured")
    prefix = os.environ.get("DICON_CONTENT_BLOB_PREFIX", "content/v1")
    container = os.environ.get("DICON_CONTENT_BLOB_CONTAINER", "content")
    usage_container = os.environ.get("DICON_USAGE_BLOB_CONTAINER", "usage")
    if args.command != "ship" and container == usage_container:
        raise SystemExit("content and usage blob containers match; refusing to reap content")
    if args.command == "ship":
        from dicon_serve.service.content_ship import (
            AzureBlobUploader,
            complete_sessions,
            default_identity,
            ship_once,
        )

        now, hostname, pid = default_identity()
        if args.dry_run:
            for session in complete_sessions(spool):
                total = sum(
                    (session / name).stat().st_size
                    for name in ("audio.pcm", "transcript.jsonl", "manifest.json")
                    if (session / name).exists()
                )
                print(f"{session.name}\t{total}")
            return 0
        result = ship_once(
            spool,
            AzureBlobUploader(account, container),
            prefix=prefix,
            now=now,
            hostname=hostname,
            pid=pid,
            wait=args.wait,
        )
        if result.failed:
            print(f"content ship failed for {result.failed} session(s)", file=sys.stderr)
            return 1
        return 0

    if args.command == "delete" and not (args.project_id or args.session_id):
        raise SystemExit("content delete requires --project-id or --session-id")
    from dicon_serve.service.content_reap import (
        AzureBlobLister,
        reap_once,
        reap_spool,
        single_reaper,
    )

    now = datetime.now(timezone.utc)
    lister = AzureBlobLister(account, container)
    if args.dry_run:

        class _PreviewDeleter:
            def delete(self, name: str) -> None:
                print(name)

        result = reap_once(
            lister,
            _PreviewDeleter(),
            prefix=prefix,
            now=now,
            project_id=getattr(args, "project_id", None),
            session_id=getattr(args, "session_id", None),
        )
        if args.command == "reap":
            from pathlib import Path

            cutoff = now.timestamp() - int(
                os.environ.get("DICON_CONTENT_SPOOL_ORPHAN_SECONDS", "86400")
            )
            for path in Path(spool).glob("*"):
                if (
                    path.is_dir()
                    and not (path / "manifest.json").exists()
                    and path.stat().st_mtime < cutoff
                ):
                    print(path)
        return 1 if result.failed else 0
    with single_reaper(spool) as acquired:
        if not acquired:
            return 0
        if args.command == "reap":
            # Local first: it needs no network, so a storage outage that stops the
            # blob listing must not also keep expired recordings on this disk (#282).
            reap_spool(
                spool, now, int(os.environ.get("DICON_CONTENT_SPOOL_ORPHAN_SECONDS", "86400"))
            )
        result = reap_once(
            lister,
            lister,
            prefix=prefix,
            now=now,
            project_id=getattr(args, "project_id", None),
            session_id=getattr(args, "session_id", None),
        )
    if result.failed:
        print(f"content {args.command} failed for {result.failed} session(s)", file=sys.stderr)
        return 1
    return 0


def read_wav(path: str, sample_rate: int = 16000) -> np.ndarray:
    import soundfile as sf

    audio, sr = sf.read(path, dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if sr != sample_rate:
        raise SystemExit(
            f"{path}: expected {sample_rate} Hz mono, got {sr} Hz. "
            "Resample first, e.g. `ffmpeg -i in.wav -ar 16000 -ac 1 out.wav`."
        )
    return audio


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dicon_serve",
        description="Streaming multi-talker ASR on CPU (SE-DiCoN-en).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--wav", required=True, help="16 kHz mono wav")

    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--nemo-path", help="path to se_dicon.nemo")
    source.add_argument(
        "--prequant-artifact",
        help="directory built by scripts/build_prequant_artifact.py; "
        "loads in 18.7 s at 3.80 GB peak instead of 32.3 s at 7.05 GB",
    )

    p.add_argument(
        "--prequant-engine",
        choices=("x86", "fbgemm", "onednn", "qnnpack"),
        help="torch quantized backend for the artifact (process-wide). "
        "onednn loads 27.5%% faster but runs 4.5%% slower",
    )
    p.add_argument("--sortformer-nemo", help="override the streaming Sortformer checkpoint")

    p.add_argument(
        "--enroll", metavar="NAME=WAV", help="one enrollment recording; returns only that target"
    )
    p.add_argument(
        "--att",
        default="70,6",
        help="encoder left,right attention context; default 70,6 buffers 560 ms",
    )
    p.add_argument("--threads", type=int, default=16, help="torch thread budget in PHYSICAL cores")
    p.add_argument(
        "--quantize",
        action="store_true",
        help="dynamic per-channel int8 for the ASR encoder: 1.37x faster, "
        "measured accuracy-neutral (+0.04 pp cpWER). Recommended",
    )
    p.add_argument(
        "--quantize-diar",
        action="store_true",
        help="also quantize the diarizer: NO speedup, +0.58 pp cpWER. "
        "Present only to reproduce the measurement",
    )
    p.add_argument(
        "--diar-mask-mode",
        choices=("hard", "soft", "sharp"),
        default="hard",
        help="Sortformer confidence passed to ASR: hard=legacy, soft=posterior, "
        "sharp=symmetric gamma transform",
    )
    p.add_argument(
        "--diar-soft-gamma",
        type=float,
        default=1.0,
        help="gamma for --diar-mask-mode sharp; 0.7 is a historical experiment",
    )
    p.add_argument(
        "--blank-bias",
        type=float,
        default=0.0,
        help="subtract from RNNT blank logit; 0.5 is the measured accuracy profile",
    )
    p.add_argument(
        "--min-active-s",
        type=float,
        default=1.0,
        help="minimum diarized speech before a speaker gets an ASR stream",
    )
    p.add_argument("--max-seconds", type=float, default=0.0, help="truncate the input")
    p.add_argument("--json", dest="json_out", default="", help="write the full result JSON here")
    p.add_argument("--quiet", action="store_true")
    return p


def parse_enrollment(spec: str | None) -> tuple[str | None, np.ndarray | None]:
    if spec is None:
        return None, None
    if "=" not in spec:
        raise SystemExit(f"--enroll expects NAME=WAV, got {spec!r}")
    name, path = spec.split("=", 1)
    return name, read_wav(path)


def main(argv=None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "key":
        return asyncio.run(_key_command(raw_argv[1:]))
    if raw_argv and raw_argv[0] == "usage":
        return _usage_command(raw_argv[1:])
    if raw_argv and raw_argv[0] == "content":
        return _content_command(raw_argv[1:])
    args = build_parser().parse_args(raw_argv)
    # Imported here, not at module level: the usage and content ship units run
    # this CLI every 5 minutes on the worker VMs, and importing torch and the
    # model stack there took CPU from the serving worker (#265).
    from dicon_serve.pipeline import Pipeline, PipelineConfig

    if args.prequant_engine and not args.prequant_artifact:
        raise SystemExit("--prequant-engine requires --prequant-artifact")

    audio = read_wav(args.wav)
    if args.max_seconds:
        audio = audio[: int(args.max_seconds * 16000)]
    enroll_name, enroll_audio = parse_enrollment(args.enroll)

    cfg = PipelineConfig(
        nemo_path=args.nemo_path,
        prequant_artifact=args.prequant_artifact,
        prequant_engine=args.prequant_engine,
        sortformer_nemo=args.sortformer_nemo,
        att_context=[int(x) for x in args.att.split(",")],
        threads=args.threads,
        quantize_asr=args.quantize,
        quantize_diar=args.quantize_diar,
        diar_mask_mode=args.diar_mask_mode,
        diar_soft_gamma=args.diar_soft_gamma,
        blank_bias=args.blank_bias,
        min_active_s=args.min_active_s,
    )

    if not args.quiet:
        source = args.prequant_artifact or args.nemo_path
        print(
            f"loading {os.path.basename(source)} on CPU ({args.threads} threads)...",
            file=sys.stderr,
            flush=True,
        )
    pipeline = Pipeline(cfg)
    out = pipeline.transcribe(
        audio, enrollments=[enroll_audio] if enroll_audio is not None else None
    )

    for _i, speaker in enumerate(out["speakers"]):
        label = enroll_name if enroll_name is not None else f"speaker_{speaker['slot']}"
        print(f"\n[{label}]  ({speaker['speech_s']:.1f}s speech, {speaker['n_words']} words)")
        print(speaker["text"] or "(no speech recognized)")

    t = out["timing"]
    verdict = "faster than real time" if t["realtime_capable"] else "SLOWER THAN REAL TIME"
    print(f"\n--- {out['audio_s']:.1f}s audio, {out['n_speakers']} speaker(s) ---")
    print(f"pipeline RTF   {t['pipeline_rtf']:.3f}  ({verdict})")
    print(f"  diarizer     {t.get('diarize_rtf', 0):.3f}")
    print(f"  ASR          {t.get('asr_rtf', 0):.3f}")
    print(f"latency        {out['config']['algorithmic_latency_s']:.2f}s algorithmic")
    print(f"memory         {t['rss_gb']:.2f} GB resident (peak {t['peak_rss_gb']:.2f} GB)")

    if args.json_out:
        os.makedirs(os.path.dirname(args.json_out) or ".", exist_ok=True)
        with open(args.json_out, "w") as f:
            json.dump(out, f, indent=2)
        print(f"wrote {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
