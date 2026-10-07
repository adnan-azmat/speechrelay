"""Opt-in HEAT4 MT engine with four ASR rows and eight N3 identities."""

import math
import time
from dataclasses import dataclass, field, replace

import numpy as np

from dicon_serve.pipeline import Pipeline
from dicon_serve.service.engine import EngineEvent
from dicon_serve.service.heat_artifact import verify_heat4_artifact, verify_heat4_prequant
from dicon_serve.service.protocol import Mode
from dicon_serve.service.real_engine import RealStreamingEngine, _LiveState
from dicon_serve.service.speaker import SpeakerCountSelector
from dicon_serve.streaming.diarizer import derive_stno_from_activity
from dicon_serve.streaming.heat_attribution import word_owner
from dicon_serve.streaming.heat_router import CausalActivityRouter
from dicon_serve.streaming.timeline import ProbabilityRing


class HeatPipeline(Pipeline):
    def __init__(self, cfg):
        super().__init__(cfg)
        if cfg.device == "cpu":
            from dicon_serve.model.asr_fast_paths import install

            install(self.model)

    def _load_asr(self):
        from dicon_serve.model.loading import load_dicon_model

        began = time.perf_counter()
        if self.cfg.prequant_artifact:
            from dicon_serve.prequant import load_prequant_artifact

            path = verify_heat4_prequant(self.cfg.prequant_artifact)
            model = load_prequant_artifact(
                str(path),
                self.cfg.device,
                quantized_engine=self.cfg.prequant_engine,
                fuse_fddt_layers=self.cfg.fuse_fddt_layers,
                require_hashes=self.cfg.require_artifact_hashes,
            )
            self.load_asr_s = time.perf_counter() - began
            return model.eval()
        path = verify_heat4_artifact(self.cfg.nemo_path)
        model = load_dicon_model(str(path), map_location=self.cfg.device, strict=True)
        self.load_asr_s = time.perf_counter() - began
        return model.eval()


HEAT4_IDLE_CLOSE_FRAMES = 13


@dataclass
class _HeatState:
    router: CausalActivityRouter
    owners: ProbabilityRing
    transcripts: dict = field(default_factory=dict)
    waiting: dict = field(default_factory=dict)
    revisions: dict = field(default_factory=dict)
    pending: dict = field(default_factory=dict)
    admitted: set = field(default_factory=set)


class HeatStreamingEngine(RealStreamingEngine):
    """Reuse the serving scheduler and streaming features with physical attribution.

    HEAT admits rows lazily, retaining one decoder per used activity stream. Only
    committed words are published; revisable text has no trustworthy speaker yet.
    """

    def __init__(self, config, *, pipeline=None):
        if config.max_asr_batch_rows > 2:
            raise ValueError("HEAT4 supports at most two rows per ASR batch")
        if config.pipeline.quantize_diar:
            raise ValueError("HEAT4 requires fp32 N3")
        self.streams = 4
        self.speakers = 8
        self.heat = {}
        self.overflow_frames = 0
        self.unknown_words = 0
        self.max_rows_seen = 0
        self.max_owner_frames = 0
        super().__init__(config, pipeline=pipeline or HeatPipeline(config.pipeline))
        if self.diarizer.diarizer.n_slots != 8:
            raise ValueError("HEAT4 requires the eight-slot N3 diarizer")
        # A speaker's last word stayed open until their next word, 5-36 s later
        # (#274). Close it after 13 decoded frames (1.04 s) with no new piece.
        # Replayed offline (workspace docs/planning/2026-09-30/held-274/): pieces
        # of one word were at most 8 frames apart, 6 split a word, and 10 or 13
        # published every word within 2.64 s with the same final text.
        self.asr.idle_close_frames = HEAT4_IDLE_CLOSE_FRAMES

    def metadata(self):
        return {
            **super().metadata(),
            "asr_engine": "heat4",
            "asr": "HEAT4",
            "diarizer": "nvidia/Nemotron-3-Diarization",
            "physical_speaker_slots": self.speakers,
            "recognition_stream_limit": self.streams,
            "max_asr_batch_rows": self.config.max_asr_batch_rows,
            "partial_policy": "committed words only",
            "overflow_policy": "report unassigned activity; retain as interference",
        }

    def metrics(self):
        return {
            "active_sessions": float(len(self.sessions)),
            "active_asr_rows": float(sum(len(s.rows) for s in self.sessions.values())),
            "heat_overflow_speaker_frames": float(self.overflow_frames),
            "heat_unknown_words": float(self.unknown_words),
            "heat_max_owner_frames": float(self.max_owner_frames),
            "process_wall_seconds": self._process_wall_s,
        }

    def open(self, session):
        if session.mode is not Mode.MT:
            raise ValueError("the HEAT4 engine supports MT only")
        if session.session_id in self.sessions:
            raise ValueError("duplicate session")
        self._generation += 1
        self.sessions[session.session_id] = _LiveState(
            session.session_id,
            self._generation,
            session.mode,
            SpeakerCountSelector(
                session.expected_num_speakers,
                min_evidence_frames=self.config.slot_min_evidence_frames,
                n_slots=self.speakers,
                max_speakers=self.speakers,
            ),
            probabilities=ProbabilityRing(self.speakers),
        )
        self.heat[session.session_id] = _HeatState(
            CausalActivityRouter(self.speakers, self.streams, "least_recent"),
            ProbabilityRing(self.streams),
        )
        self.diarizer.add_session(session.session_id)

    def _on_probabilities(self, state, begin, probabilities, events):
        selected = set(state.selector.update(probabilities))
        heat = self.heat[state.session_id]
        for slot in sorted(selected - heat.admitted):
            events.append(
                EngineEvent(
                    "speaker", {"slot": slot, "speaker": f"speaker_{slot}", "status": "admitted"}
                )
            )
        heat.admitted |= selected
        active = probabilities >= 0.5
        routed = heat.router.push(active)
        owners, overflow = routed.owners, int(routed.overflow.sum())
        heat.owners.append(owners)
        self.overflow_frames += overflow
        if overflow:
            events.append(
                EngineEvent("speaker", {"speaker": "unknown", "slot": None, "status": "suppressed"})
            )
        for stream in range(owners.shape[1]):
            if stream in state.rows:
                continue
            if not any(int(owner) in selected for owner in owners[:, stream] if owner >= 0):
                continue
            start = max(
                state.probabilities.start, state.probabilities.end - self.config.slot_preroll_frames
            )
            self._add_row(state, stream, start, enrollment=None)
        self.max_rows_seen = max(
            self.max_rows_seen, sum(len(s.rows) for s in self.sessions.values())
        )

    def _add_row(self, state, slot, start_frame, enrollment):
        super()._add_row(state, slot, start_frame, enrollment=enrollment)
        state.rows[slot].time_origin_seconds = start_frame * 0.08

    def _conditioning(self, state, transcript, probs):
        heat = self.heat[state.session_id]
        owners = heat.owners.slice(transcript.frame_cursor, transcript.frame_cursor + len(probs))
        target = np.isin(owners[:, transcript.row.slot], state.selector.selected).astype(np.float32)
        # Overflow remains interfering speech, even though no fifth target row exists.
        other = ((probs >= 0.5).sum(axis=1) > target).astype(np.float32)
        return derive_stno_from_activity(target, other)

    def _owner(self, state, stream, start, end):
        heat = self.heat[state.session_id]
        ring = heat.owners
        first = max(0, math.floor((start - 1.28) / 0.08))
        if first < ring.start:
            cached = heat.pending.get(stream)
            return cached[2] if cached and cached[:2] == (start, end) else -1
        values = ring.slice(ring.start, ring.end)[:, stream]
        return word_owner(values, start, end, lookback_seconds=1.28, first_frame=ring.start)

    def _publish_emission(self, state, transcript, emission, events):
        heat = self.heat[state.session_id]
        grouped = {}
        for word in emission.words:
            word = replace(
                word,
                start=word.start + transcript.time_origin_seconds,
                end=word.end + transcript.time_origin_seconds,
            )
            owner = self._owner(state, emission.row.slot, word.start, word.end)
            self.unknown_words += owner < 0
            grouped.setdefault(owner, []).append(word)
        for owner, words in grouped.items():
            heat.waiting.setdefault(owner, []).extend(words)
        if emission.final:
            state.rows.pop(emission.row.slot, None)
            heat.pending.pop(emission.row.slot, None)
        else:
            row = self.asr._rows[emission.row]
            frames = row.assembler._frames
            if frames:
                start = frames[0] * 0.08 + transcript.time_origin_seconds
                end = (frames[-1] + 1) * 0.08 + transcript.time_origin_seconds
                owner = self._owner(state, emission.row.slot, start, end)
                heat.pending[emission.row.slot] = (start, end, owner)
            else:
                heat.pending.pop(emission.row.slot, None)

    def _asr_round(self, events, feature_cache=None):
        progressed = super()._asr_round(events, feature_cache)
        # All rows in a batch must contribute their closed words before publication.
        for state in self.sessions.values():
            self._flush_committed(state, events[state.session_id])
        return progressed

    def _replay_floor(self, state):
        """Seconds before which no row admitted later can replay a word (#337).

        A row admitted later replays the last `slot_preroll_frames` of audio, but
        only the frames its stream carried speech in can yield words. A stream
        that already has a row never replays, and one silent over that window
        adds nothing before the present, so publication waits only for the first
        speech on a stream still without a row, not a fixed 2 s. On 24 held-out
        windows every word, speaker and time matched the fixed hold and words
        appeared about 1 s sooner (workspace docs/planning/2026-10-07/latency-337/).
        """
        ring = self.heat[state.session_id].owners
        end = state.probabilities.end
        begin = max(state.probabilities.start, ring.start, end - self.config.slot_preroll_frames)
        window = ring.slice(begin, min(end, ring.end))
        floor = end
        for stream in range(self.streams):
            if stream in state.rows:
                continue
            active = np.flatnonzero(window[:, stream] >= 0)
            if active.size:
                floor = min(floor, begin + int(active[0]))
        return floor * 0.08

    def _flush_committed(self, state, events, final=False):
        heat = self.heat[state.session_id]
        frontier = min(
            (
                self.asr._rows[row.row].emitted_frames * 0.08 + row.time_origin_seconds
                for row in state.rows.values()
                if row.row in self.asr._rows
            ),
            default=float("inf"),
        )
        if not final:
            # A newly admitted row can replay the retained admission preroll.
            frontier = min(frontier, self._replay_floor(state))
        for owner in sorted(heat.waiting, key=lambda value: (value < 0, value)):
            if owner < 0 and not final:
                continue
            watermark = (
                float("inf")
                if final
                else min(
                    [frontier]
                    + [
                        start
                        for start, _, pending_owner in heat.pending.values()
                        if pending_owner == owner or pending_owner < 0
                    ]
                )
            )
            ready, waiting = [], []
            prior = heat.transcripts.setdefault(owner, [])
            for word in sorted(heat.waiting[owner], key=lambda w: (w.start, w.end)):
                if word.end > watermark:
                    waiting.append(word)
                elif owner >= 0 and prior and word.start < prior[-1].start:
                    # An open word's owner can change as more tokens arrive. Keep
                    # rare late reassignments visible without revising committed text.
                    heat.waiting.setdefault(-1, []).append(word)
                    self.unknown_words += 1
                else:
                    ready.append(word)
            heat.waiting[owner] = waiting
            if ready:
                prefix = len(prior)
                prior.extend(ready)
                heat.revisions[owner] = heat.revisions.get(owner, 0) + 1
                events.append(
                    EngineEvent(
                        "partial",
                        {
                            "speaker": f"speaker_{owner}" if owner >= 0 else "unknown",
                            "revision": heat.revisions[owner],
                            "stable_prefix_words": prefix,
                            "appended": [w.word for w in ready],
                            "open_word": "",
                            "audio_end_s": state.probabilities.end * 0.08,
                            # Session time, for stored turns only (#271).
                            "_word_times": [(w.start, w.end) for w in ready],
                        },
                    )
                )
        if final and heat.waiting.get(-1):
            # The unknown bucket may have been introduced while visiting a known owner.
            self._flush_committed(state, events, final=True)

    def _finish_if_ready(self, state, events):
        if state.diar_final and state.diar_done and not state.rows:
            self._flush_committed(state, events, final=True)
            heat = self.heat[state.session_id]
            for owner, words in sorted(heat.transcripts.items()):
                # Finals preserve the order already committed in partials, including ties.
                words = list(words)
                events.append(
                    EngineEvent(
                        "final",
                        {
                            "speaker": f"speaker_{owner}" if owner >= 0 else "unknown",
                            "text": " ".join(w.word for w in words),
                            "start_s": 0.0,
                            "end_s": state.received / 16000,
                            "target_confidence": None,
                            "_words": words,
                        },
                    )
                )
        super()._finish_if_ready(state, events)

    def _trim(self, state):
        super()._trim(state)
        ring = self.heat[state.session_id].owners
        earliest = min((r.frame_cursor for r in state.rows.values()), default=ring.end)
        ring.discard_before(min(earliest, max(0, ring.end - 375)))
        self.max_owner_frames = max(self.max_owner_frames, ring.end - ring.start)

    def process(self, work):
        events = super().process(work)
        for session_id in list(self.heat):
            if session_id not in self.sessions:
                del self.heat[session_id]
        return events

    def cancel(self, session_id):
        super().cancel(session_id)
        self.heat.pop(session_id, None)
