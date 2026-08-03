#!/bin/bash
# Activate the CPU inference environment and exec the given command.
#
#   scripts/env.sh python -m dicon_serve --wav meeting.wav --nemo-path se_dicon.nemo
#
# Everything here is a *serving* setting; see docs/CONFIGURATION.md.
set -euo pipefail

if [[ -n "${DICON_CONDA_ENV:-}" ]]; then
  source "${CONDA_ROOT:-$HOME/miniconda3}/etc/profile.d/conda.sh"
  conda activate "$DICON_CONDA_ENV"
fi

# Models are read from the HF hub cache; never phone home from a serving host.
export HF_HOME=${HF_HOME:-$HOME/.cache/huggingface}
export HF_HUB_OFFLINE=${HF_HUB_OFFLINE:-1}
export TOKENIZERS_PARALLELISM=false

DICON_SERVE_ROOT=${DICON_SERVE_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
export PYTHONPATH=${DICON_SERVE_ROOT}${PYTHONPATH:+:$PYTHONPATH}

# Thread budget: default to the SLURM allocation, never the whole node. These
# must agree with --threads or the OpenMP pool and torch will disagree about
# how many workers exist.
NT=${DICON_THREADS:-${SLURM_CPUS_PER_TASK:-16}}
export OMP_NUM_THREADS=$NT
export MKL_NUM_THREADS=$NT
# Keep OpenMP workers pinned and spinning: streaming inference is a long chain
# of small ops, so thread wake-up latency shows up directly in RTF.
export OMP_PROC_BIND=${OMP_PROC_BIND:-close}
export OMP_PLACES=${OMP_PLACES:-cores}
export KMP_BLOCKTIME=${KMP_BLOCKTIME:-1}

cd "$DICON_SERVE_ROOT"
echo "[env] host=$(hostname) threads=$NT python=$(command -v python)" >&2
exec "$@"
