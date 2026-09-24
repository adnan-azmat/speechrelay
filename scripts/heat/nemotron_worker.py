"""Private pipe worker for the pinned released Nemotron runtime; no network IO."""

import os
import pickle
import resource
import sys
import time

# Model libraries log to stdout. Reserve the original stream for private RPC.
wire = sys.stdout.buffer
sys.stdout = sys.stderr
if not os.environ.get("SLURM_JOB_ID"):
    raise RuntimeError("model workers must run under Slurm")

import torch
from nemo.collections.asr.models import SortformerEncLabelModel
from nemo.collections.asr.parts.utils.sortformer_utils import configure_output_subsampling_factor

from dicon_serve.streaming.diarizer_batch import (
    BatchedSortformerStreamingStno,
    SortformerBatchScheduler,
)
from dicon_serve.streaming.local_wire import pack, unpack


def send(value):
    pickle.dump(pack(value), wire, protocol=5)
    wire.flush()


def main():
    path, device, threads = sys.argv[1:]
    torch.set_num_threads(int(threads))
    torch.set_num_interop_threads(1)
    model = SortformerEncLabelModel.restore_from(path, map_location=device, strict=True).eval()
    for name, value in {
        "chunk_len": 9,
        "chunk_right_context": 4,
        "fifo_len": 264,
        "spkcache_len": 264,
        "spkcache_update_period": 222,
    }.items():
        setattr(model.sortformer_modules, name, value)
    model.sortformer_modules._check_streaming_parameters()
    configure_output_subsampling_factor(model, 8)
    diarizer = BatchedSortformerStreamingStno.from_loaded(model, None, device)
    scheduler = SortformerBatchScheduler(diarizer, max_batch_sessions=8)
    # Released Nemotron tracks first cache compression separately for each row.
    scheduler._STATE_FIELDS = (*scheduler._STATE_FIELDS, "spkcache_compressed")
    attrs = {
        name: getattr(model.sortformer_modules, name)
        for name in ("chunk_len", "chunk_right_context", "chunk_left_context", "subsampling_factor")
    }
    send({"modules": attrs, "slots": diarizer.n_slots, "pid": os.getpid()})
    with torch.inference_mode():
        while True:
            try:
                op, args, kwargs = unpack(pickle.load(sys.stdin.buffer))
            except EOFError:
                break
            try:
                if op == "close":
                    send((True, None))
                    break
                if op == "features":
                    audio, lengths = args
                    feat, length = model.process_signal(
                        audio_signal=torch.from_numpy(audio).to(device),
                        audio_signal_length=torch.from_numpy(lengths).to(device),
                    )
                    value = (feat.cpu().numpy(), length.cpu().numpy())
                elif op == "submit_owned_features":
                    args = list(args)
                    args[1] = torch.from_numpy(args[1]).to(device)
                    value = scheduler.submit_owned_features(*args, **kwargs)
                elif op == "stats":
                    value = {
                        "cpu": time.process_time(),
                        "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                    }
                elif op in ("add_session", "remove_session", "tick", "reset_timing"):
                    value = getattr(scheduler, op)(*args, **kwargs)
                elif op == "ready_sessions":
                    value = scheduler.ready_sessions
                else:
                    raise ValueError("unsupported worker operation")
                send((True, value))
            except Exception as exc:
                import traceback

                traceback.print_exc()
                send((False, f"{type(exc).__name__}: {exc}"))


if __name__ == "__main__":
    main()
