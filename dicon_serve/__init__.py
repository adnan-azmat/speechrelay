"""dicon_serve — CPU-only streaming multi-talker ASR with SE-DiCoN-en.

    from dicon_serve import Pipeline, PipelineConfig

    pipe = Pipeline(PipelineConfig(nemo_path="se_dicon.nemo",
                                   threads=16, quantize_asr=True))
    out = pipe.transcribe(audio)          # (Ns,) float32 @ 16 kHz

Importing this module is cheap; the heavy NeMo/torch imports happen when a
`Pipeline` is constructed.
"""

__version__ = "1.1.0"

__all__ = ["Pipeline", "PipelineConfig", "__version__"]


def __getattr__(name):
    if name in ("Pipeline", "PipelineConfig"):
        from dicon_serve import pipeline

        return getattr(pipeline, name)
    raise AttributeError(name)
