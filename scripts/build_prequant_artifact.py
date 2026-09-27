#!/usr/bin/env python
"""Build the load-fast int8 artifact from `se_dicon.nemo`.

    scripts/env.sh python scripts/build_prequant_artifact.py \
        --nemo /path/to/se_dicon.nemo --out /srv/models/se_dicon_int8

Run this once per (checkpoint, torch version, quantized backend). Serving then
uses `--prequant-artifact /srv/models/se_dicon_int8`:

    cold start   32.3 s -> 18.7 s
    peak RSS     7.05 GB -> 3.80 GB

The artifact is ~1.12 GB. It is NOT portable across torch versions — loading
checks and refuses a mismatch.
"""

import argparse
import json
import time

from dicon_serve.prequant import build_prequant_artifact


def main() -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--nemo", required=True, help="path to se_dicon.nemo")
    p.add_argument("--out", required=True, help="artifact directory to create")
    p.add_argument(
        "--heat4",
        action="store_true",
        help="the checkpoint is a HEAT4 export; verify its manifest and record its policy",
    )
    p.add_argument(
        "--engine",
        choices=("x86", "fbgemm", "onednn", "qnnpack"),
        help="quantized backend to pack for (default: torch's own)",
    )
    args = p.parse_args()

    if args.engine:
        import torch

        torch.backends.quantized.engine = args.engine

    t0 = time.perf_counter()
    heat4_policy = None
    if args.heat4:
        from dicon_serve.service.heat_artifact import HEAT4_POLICY, verify_heat4_artifact

        verify_heat4_artifact(args.nemo)
        heat4_policy = HEAT4_POLICY
    manifest = build_prequant_artifact(args.nemo, args.out, heat4_policy=heat4_policy)
    print(json.dumps(manifest, indent=2))
    print(
        f"\nbuilt {args.out} in {time.perf_counter() - t0:.1f}s "
        f"({manifest['state_bytes'] / 1e9:.2f} GB)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
