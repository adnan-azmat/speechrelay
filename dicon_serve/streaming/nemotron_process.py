"""Experimental scheduler proxy to an isolated local Nemotron Python runtime.

Pickle is confined to anonymous pipes to our own child, never client input.
Model paths and commands are operator supplied; no shell or socket is used.
"""

import os
import pickle
import subprocess
from pathlib import Path
from types import SimpleNamespace

import torch

from dicon_serve.streaming.local_wire import pack, unpack


class NemotronProcess:
    def __init__(self, *, python, nemo_source, checkpoint, device="cpu", threads=8, log_path):
        root = Path(__file__).resolve().parents[2]
        env = dict(
            os.environ,
            PYTHONPATH=f"{nemo_source}:{root}",
            HF_HUB_OFFLINE="1",
            OMP_NUM_THREADS=str(threads),
            MKL_NUM_THREADS=str(threads),
        )
        self._log = open(log_path, "wb")  # noqa: SIM115 -- owned until child shutdown
        self.child = subprocess.Popen(
            [
                str(python),
                str(root / "scripts/heat/nemotron_worker.py"),
                str(checkpoint),
                device,
                str(threads),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._log,
            env=env,
        )
        try:
            meta = pickle.load(self.child.stdout)
        except Exception:
            self.child.wait(timeout=10)
            self._log.close()
            raise RuntimeError(f"Nemotron worker failed; see {log_path}") from None
        if meta["slots"] != 8:
            self.close()
            raise ValueError("expected released eight-slot Nemotron")
        self.model = SimpleNamespace(
            sortformer_modules=SimpleNamespace(**meta["modules"]), process_signal=self.features
        )
        self.diarizer = SimpleNamespace(subsampling=meta["modules"]["subsampling_factor"])

    def rpc(self, op, *args, **kwargs):
        pickle.dump(pack((op, args, kwargs)), self.child.stdin, protocol=5)
        self.child.stdin.flush()
        ok, result = unpack(pickle.load(self.child.stdout))
        if not ok:
            raise RuntimeError(result)
        return result

    def features(self, *, audio_signal, audio_signal_length):
        feat, length = self.rpc(
            "features", audio_signal.cpu().numpy(), audio_signal_length.cpu().numpy()
        )
        return torch.from_numpy(feat), torch.from_numpy(length)

    @property
    def ready_sessions(self):
        return self.rpc("ready_sessions")

    def add_session(self, session_id):
        return self.rpc("add_session", session_id)

    def remove_session(self, session_id):
        return self.rpc("remove_session", session_id)

    def submit_owned_features(self, session_id, features, *args, **kwargs):
        return self.rpc(
            "submit_owned_features", session_id, features.cpu().numpy(), *args, **kwargs
        )

    def tick(self):
        return self.rpc("tick")

    def close(self):
        try:
            if self.child.poll() is None:
                self.rpc("close")
                self.child.wait(timeout=30)
        finally:
            if self.child.poll() is None:
                self.child.terminate()
                self.child.wait(timeout=10)
            self.child.stdin.close()
            self.child.stdout.close()
            self._log.close()
