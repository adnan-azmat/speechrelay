"""CPU speaker embeddings for enrollment and diarizer-slot matching.

The adapter restores only from an explicit local ``.nemo`` file.  It does not
use NeMo's file-based inference helpers, so audio stays in memory and no
temporary recordings are created.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Sequence

import numpy as np
import torch


DEFAULT_TITANET_NEMO = Path(
    "/home3/adnan/.cache/torch/NeMo/NeMo_2.8.0rc0/titanet-l/"
    "11ba0924fdf87c049e339adbf6899d48/titanet-l.nemo"
)


class SpeakerEmbeddingAdapter:
    """Own a CPU TitaNet model and produce normalized enrollment embeddings.

    Instances are mutable model owners and should not be shared concurrently
    without external scheduling.  ``from_loaded`` exists for tests and for a
    worker that has already restored the model; normal construction always
    restores from the supplied local checkpoint.
    """

    sample_rate = 16_000

    def __init__(
        self,
        checkpoint_path: str | Path = DEFAULT_TITANET_NEMO,
        *,
        min_audio_s: float = 0.5,
        max_audio_s: float = 60.0,
    ) -> None:
        path = Path(checkpoint_path).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"speaker embedding checkpoint not found: {path}")
        if path.suffix != ".nemo":
            raise ValueError(
                f"speaker embedding checkpoint must be a .nemo file: {path}"
            )

        # An explicit archive path keeps restoration offline: unlike
        # ``from_pretrained``, restore_from has no registry or download step.
        from nemo.collections.asr.models import EncDecSpeakerLabelModel

        model = EncDecSpeakerLabelModel.restore_from(
            restore_path=str(path.resolve()), map_location=torch.device("cpu")
        )
        self._initialize(model, path.name, min_audio_s, max_audio_s)

    @classmethod
    def from_loaded(
        cls,
        model: Any,
        *,
        checkpoint_name: str = "loaded-model",
        min_audio_s: float = 0.5,
        max_audio_s: float = 60.0,
    ) -> "SpeakerEmbeddingAdapter":
        """Wrap a loaded model, primarily for worker composition and unit tests."""
        self = cls.__new__(cls)
        self._initialize(model, checkpoint_name, min_audio_s, max_audio_s)
        return self

    def _initialize(
        self, model: Any, checkpoint_name: str, min_audio_s: float, max_audio_s: float
    ) -> None:
        if not math.isfinite(min_audio_s) or min_audio_s <= 0:
            raise ValueError("min_audio_s must be finite and positive")
        if not math.isfinite(max_audio_s) or max_audio_s < min_audio_s:
            raise ValueError("max_audio_s must be finite and at least min_audio_s")

        # This object owns the model device and mode.  Keeping that ownership
        # here prevents callers from accidentally feeding a GPU model CPU data.
        self._model = model.to(torch.device("cpu")).eval()
        self._checkpoint_name = Path(checkpoint_name).name
        self._min_audio_s = float(min_audio_s)
        self._max_audio_s = float(max_audio_s)
        self._min_samples = math.ceil(self._min_audio_s * self.sample_rate)
        self._max_samples = math.floor(self._max_audio_s * self.sample_rate)
        self._embedding_dim = self._dimension_from_config(model)

    @staticmethod
    def _dimension_from_config(model: Any) -> int | None:
        cfg = getattr(model, "_cfg", None)
        decoder = getattr(cfg, "decoder", None)
        sizes = getattr(decoder, "emb_sizes", None)
        if sizes is None and isinstance(decoder, dict):
            sizes = decoder.get("emb_sizes")
        if isinstance(sizes, int):
            return sizes
        if isinstance(sizes, Sequence) and sizes:
            return int(sizes[-1])
        return None

    @torch.inference_mode()
    def embed_batch(
        self, audios: Sequence[np.ndarray], sample_rate: int = 16_000
    ) -> np.ndarray:
        """Embed variable-length mono float32 waveforms as an ``(B, D)`` array."""
        if sample_rate != self.sample_rate:
            raise ValueError(
                f"speaker embedding expects {self.sample_rate} Hz audio, got {sample_rate}"
            )
        if not audios:
            raise ValueError("audios must contain at least one waveform")

        arrays = [
            self._validate_audio(audio, index) for index, audio in enumerate(audios)
        ]
        lengths = torch.tensor([len(audio) for audio in arrays], dtype=torch.long)
        batch = torch.zeros((len(arrays), int(lengths.max())), dtype=torch.float32)
        for row, audio in enumerate(arrays):
            batch[row, : len(audio)].copy_(torch.from_numpy(audio))

        output = self._model(input_signal=batch, input_signal_length=lengths)
        if not isinstance(output, tuple) or len(output) < 2:
            raise RuntimeError(
                "speaker embedding model did not return (logits, embeddings)"
            )
        embeddings = output[1]
        if (
            embeddings is None
            or embeddings.ndim != 2
            or embeddings.shape[0] != len(arrays)
        ):
            shape = None if embeddings is None else tuple(embeddings.shape)
            raise RuntimeError(f"invalid speaker embedding output shape: {shape}")
        if not bool(torch.isfinite(embeddings).all()):
            raise RuntimeError("speaker embedding model returned non-finite values")

        embeddings = embeddings.float()
        norms = torch.linalg.vector_norm(embeddings, dim=1, keepdim=True)
        if bool((norms <= torch.finfo(torch.float32).eps).any()):
            raise RuntimeError("speaker embedding model returned a zero-norm vector")
        normalized = embeddings / norms
        self._embedding_dim = int(normalized.shape[1])
        return normalized.cpu().numpy().astype(np.float32, copy=False)

    def _validate_audio(self, audio: np.ndarray, index: int) -> np.ndarray:
        array = np.asarray(audio)
        if array.dtype != np.float32:
            raise TypeError(f"audio {index} must have dtype float32, got {array.dtype}")
        if array.ndim != 1:
            raise ValueError(
                f"audio {index} must be mono with shape (samples,), got {array.shape}"
            )
        if not self._min_samples <= len(array) <= self._max_samples:
            raise ValueError(
                f"audio {index} has {len(array)} samples; expected "
                f"{self._min_samples}..{self._max_samples} at {self.sample_rate} Hz"
            )
        if not bool(np.isfinite(array).all()):
            raise ValueError(f"audio {index} contains non-finite samples")
        return np.ascontiguousarray(array)

    def metadata(self) -> dict[str, object]:
        """Return JSON-safe, privacy-safe model and input contract metadata."""
        return {
            "adapter": "nemo_titanet_speaker_embedding",
            "checkpoint": self._checkpoint_name,
            "device": "cpu",
            "precision": "float32",
            "sample_rate_hz": self.sample_rate,
            "embedding_dim": self._embedding_dim,
            "l2_normalized": True,
            "min_audio_s": self._min_audio_s,
            "max_audio_s": self._max_audio_s,
        }


# The concrete name is convenient in configuration and metadata while the
# generic name keeps callers independent of a future checkpoint replacement.
TitaNetSpeakerEmbedder = SpeakerEmbeddingAdapter
