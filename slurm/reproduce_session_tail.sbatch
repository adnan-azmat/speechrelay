#!/bin/bash
#SBATCH --job-name=dicon-tail
#SBATCH --partition=defq
#SBATCH --cpus-per-task=16
#SBATCH --hint=nomultithread
#SBATCH --mem=0
#SBATCH --time=03:00:00
#SBATCH --output=/home3/adnan/data/TS_ASR/session_tail/slurm-%j.bootstrap.out

# #233: offline tail comparison, then 1x WebSocket sessions against a service
# pinned to eight cores, the width of one production worker. The driver and
# the offline decode use the other eight.
set -euo pipefail
OUTPUT_ROOT=${DICON_TAIL_ROOT:-/home3/adnan/data/TS_ASR/session_tail/run-${SLURM_JOB_ID}}
mkdir -p "$OUTPUT_ROOT"
exec >"$OUTPUT_ROOT/slurm.out" 2>"$OUTPUT_ROOT/slurm.err"
export OMP_NUM_THREADS=8 MKL_NUM_THREADS=8 OMP_PROC_BIND=close OMP_PLACES=cores
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
cd /home3/adnan/repos/SpeechRelay/dicon_serve
CPUS=$(taskset -cp $$ | awk -F': ' '{print $2}')
SERVICE_CPUS=$(python3 -c "import sys;from itertools import chain;r=[range(int(a),int(b or a)+1) for a,_,b in (p.partition('-') for p in sys.argv[1].split(','))];c=list(chain(*r));print(','.join(map(str,c[:8])))" "$CPUS")
"${DICON_TAIL_PYTHON:-/home3/adnan/conda-envs/dicon-cpu/bin/python}" scripts/reproduce_session_tail.py \
  --artifact "${DICON_TAIL_ARTIFACT:-/home3/adnan/data/TS_ASR/cpu_eval_20260802/outputs/repo_readiness/prequant_current}" \
  --sortformer /home3/adnan/.cache/huggingface/hub/models--nvidia--diar_streaming_sortformer_4spk-v2.1/snapshots/fafaab5faa1617a0ca52d38dd3dc4bd636800d3d/diar_streaming_sortformer_4spk-v2.1.nemo \
  --clips "${DICON_TAIL_CLIPS:-slurm/session_tail_clips.json}" \
  --phase "${DICON_TAIL_PHASE:-both}" --repeats "${DICON_TAIL_REPEATS:-3}" \
  --threads 8 --service-cpus "$SERVICE_CPUS" \
  --output "$OUTPUT_ROOT/results.json"
