#!/bin/bash
#SBATCH --job-name=dicon-image
#SBATCH --partition=defq
#SBATCH --cpus-per-task=8
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:30:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/slurm-%j.image.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_IMAGE_ROOT:?set DICON_IMAGE_ROOT}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.out" 2>"$OUTPUT_ROOT/slurm-${SLURM_JOB_ID}.err"
cd /home3/adnan/repos/dicon_serve
IMAGE="localhost/dicon-serve:validation-${SLURM_JOB_ID}"
podman build --target production --format docker \
  -t "$IMAGE" -f docker/Dockerfile .
podman image inspect "$IMAGE" >"$OUTPUT_ROOT/image-inspect.json"
podman run --rm --entrypoint python "$IMAGE" -c \
  'import dicon_serve, torch; print(dicon_serve.__version__, torch.__version__)'
python - "$OUTPUT_ROOT/result.json" "$IMAGE" <<'PY'
import json, os, pathlib, sys
pathlib.Path(sys.argv[1]).write_text(json.dumps({
    "complete": True,
    "slurm_job_id": os.environ["SLURM_JOB_ID"],
    "image": sys.argv[2],
}, indent=2) + "\n")
PY
