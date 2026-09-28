"""Guard against silent NeMo API drift.

`dicon_serve/model/encoder.py` reimplements `ConformerEncoder.forward_internal`
so it can inject conditioning in the layer loop, and the streaming code relies
on the exact semantics of the cache and timestamp helpers below.

If NeMo is upgraded and any of these change, this test fails — and the copied
loop plus the assumptions documented in `dicon_serve/streaming/asr.py` must be
re-verified against the new source before shipping.
"""

import hashlib
import inspect

import pytest

PINNED = {
    "forward_internal": "b9f7329d794103ea",
    "setup_streaming_params": "55e345576fcae4f9",
    "streaming_post_process": "6f8157eec37b8fb7",
    "cache_aware_stream_step": "c20c22303c30430a",
    "conformer_stream_step": "424dae6e65a44a80",
    "hypothesis_merge": "d111e27c91686618",
    # dicon_serve/model/asr_fast_paths.py rewrites this loop for its CPU exit.
    "label_loop_torch_impl": "3967205a352d6172",
}

PINNED_NEMO_VERSION = "2.8.0rc0"


def _h(fn):
    return hashlib.sha256(inspect.getsource(fn).encode()).hexdigest()[:16]


def test_nemo_api_pins():
    from nemo.collections.asr.modules.conformer_encoder import ConformerEncoder
    from nemo.collections.asr.parts.mixins.mixins import ASRModuleMixin
    from nemo.collections.asr.parts.mixins.streaming import StreamingEncoder
    from nemo.collections.asr.parts.submodules.transducer_decoding.rnnt_label_looping import (
        GreedyBatchedRNNTLabelLoopingComputer,
    )
    from nemo.collections.asr.parts.utils.rnnt_utils import Hypothesis

    actual = {
        "forward_internal": _h(ConformerEncoder.forward_internal),
        "setup_streaming_params": _h(ConformerEncoder.setup_streaming_params),
        "streaming_post_process": _h(ConformerEncoder.streaming_post_process),
        "cache_aware_stream_step": _h(StreamingEncoder.cache_aware_stream_step),
        "conformer_stream_step": _h(ASRModuleMixin.conformer_stream_step),
        "hypothesis_merge": _h(Hypothesis.merge_),
        # The pinned source is NeMo's, even after asr_fast_paths has rewritten it.
        "label_loop_torch_impl": _h(
            getattr(
                GreedyBatchedRNNTLabelLoopingComputer.torch_impl,
                "_speechrelay_original",
                GreedyBatchedRNNTLabelLoopingComputer.torch_impl,
            )
        ),
    }
    mismatches = {k: (PINNED[k], v) for k, v in actual.items() if PINNED[k] != v}
    assert not mismatches, (
        "NeMo internals changed; re-verify dicon_serve/model/encoder.py against "
        f"the new source: {mismatches}"
    )


def test_nemo_version():
    import nemo

    if nemo.__version__ != PINNED_NEMO_VERSION:
        pytest.fail(
            f"NeMo is {nemo.__version__}, pinned to {PINNED_NEMO_VERSION}. "
            "Re-verify the encoder copy and rebuild any prequant artifact."
        )
