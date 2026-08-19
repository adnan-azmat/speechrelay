#!/bin/bash
#SBATCH --job-name=dicon-cpu-artifact
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=01:30:00
#SBATCH --output=/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact/slurm-%j.bootstrap.out

set -euo pipefail
OUTPUT_ROOT=${DICON_CPU_ARTIFACT_ROOT:-/home3/adnan/data/TS_ASR/dicon_serve_prod_20260805/cpu_artifact}
BASE_PYTHON=/home3/adnan/conda-envs/dicon-cpu/bin/python
CURRENT=/home3/adnan/data/TS_ASR/cpu_eval_20260802/outputs/repo_readiness/prequant_current
NEMO=/home3/adnan/exp/DiCoN/se_dicon/se_dicon.nemo
WAV=/home3/adnan/repos/TS-ASR-Whisper/sess_01_LOTR_JANE_mixed_input.wav
RUN_ROOT="$OUTPUT_ROOT/run-$SLURM_JOB_ID"
VENV="$RUN_ROOT/venv"
ARTIFACT="$RUN_ROOT/prequant_cpu"
mkdir -p "$RUN_ROOT"
exec >"$RUN_ROOT/slurm.out" 2>"$RUN_ROOT/slurm.err"
export OMP_NUM_THREADS=16 MKL_NUM_THREADS=16 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
export PYTHONPATH=/home3/adnan/repos/SpeechRelay/dicon_serve${PYTHONPATH:+:$PYTHONPATH}
cd /home3/adnan/repos/SpeechRelay/dicon_serve

"$BASE_PYTHON" -m venv --system-site-packages "$VENV"
"$VENV/bin/python" -m pip install --quiet --upgrade 'pip==26.1.2'
"$VENV/bin/python" -m pip install --quiet --force-reinstall --no-deps \
  --index-url https://download.pytorch.org/whl/cpu \
  'torch==2.6.0' 'torchaudio==2.6.0'
"$VENV/bin/python" -m pip install --quiet --no-deps -e .
"$VENV/bin/python" - <<'PY'
import torch
assert torch.__version__ == "2.6.0+cpu", torch.__version__
assert torch.version.cuda is None, torch.version.cuda
PY

"$VENV/bin/python" scripts/build_prequant_artifact.py \
  --nemo "$NEMO" --out "$ARTIFACT" --engine x86
"$BASE_PYTHON" scripts/benchmark.py --wav "$WAV" --prequant-artifact "$CURRENT" \
  --threads 16 --json "$RUN_ROOT/current.json"
"$VENV/bin/python" scripts/benchmark.py --wav "$WAV" --prequant-artifact "$ARTIFACT" \
  --threads 16 --json "$RUN_ROOT/cpu.json"
"$VENV/bin/python" scripts/compare_prequant_reports.py \
  --reference "$RUN_ROOT/current.json" --candidate "$RUN_ROOT/cpu.json" \
  --output "$RUN_ROOT/result.json"
