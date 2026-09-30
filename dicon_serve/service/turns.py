"""A stored session's conversation, built the way the playground builds it (#268).

HEAT4's `transcript.final` is one line per speaker for the whole session, so a
stored transcript made of finals alone loses the order of speech, where each
turn falls and who spoke at the same time. The playground rebuilds those from
partials (`speechrelay-play` `src/lib/transcript.ts`, `applyPartial` and
`applyFinal`); this is the same rule, so a saved session reads as the live one
did. Positions are the partials' `audio_end_s`, which is session time, rather
than engine word times, which restart for a late-admitted ASR row (#245).

`audio_end_s` follows the speech by the partial latency, so a turn also carries
`speech_start_s`/`speech_end_s`, its words' own span, when every word in it
came with a session time (#271). Only HEAT4 supplies them; the `dicon` engine's
word times are row-relative, so its turns have no speech span.

HEAT4 holds a speaker's last word or two until that speaker talks again, then
publishes them with the new turn: live (2026-09-30), such stragglers were
spoken 8 to 36 s before the rest of their turn, so the plain earliest word put
a turn's start in the previous one. The span leaves out a word published more
than `STRAGGLER_S` later, after it ended, than the turn's typical word.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# Words of one turn published together differ in lag by at most a few seconds;
# the stragglers seen live lagged their turn by 8 s or more.
STRAGGLER_S = 5.0


@dataclass
class _Turn:
    speaker: str
    start: int
    end: int
    # `audio_end_s` of the partials that started and last extended the turn.
    first_s: float
    last_s: float


class TurnLog:
    """Committed words per speaker and the turns they arrived in."""

    def __init__(self) -> None:
        self._words: dict[str, list[str]] = {}
        # One (start, end, published at) per committed word, None where the
        # time is unknown.
        self._times: dict[str, list[tuple[float, float, float] | None]] = {}
        self._revisions: dict[str, int] = {}
        self._gaps: set[str] = set()
        self._turns: list[_Turn] = []
        self._audio_end = 0.0

    def partial(self, event: dict, word_times: list | None = None) -> None:
        speaker = event["speaker"]
        if event["revision"] <= self._revisions.get(speaker, 0) or speaker in self._gaps:
            return
        position = event.get("audio_end_s")
        at = (
            float(position)
            if isinstance(position, (int, float)) and math.isfinite(position)
            else self._audio_end
        )
        self._audio_end = max(self._audio_end, at)
        self._revisions[speaker] = event["revision"]
        words = self._words.setdefault(speaker, [])
        if event["stable_prefix_words"] != len(words):
            # Cannot happen for the recorder, which sees every partial; kept so
            # a broken sequence waits for the final as the playground does.
            self._gaps.add(speaker)
            return
        start = len(words)
        appended = event["appended"]
        words.extend(appended)
        timed = word_times is not None and len(word_times) == len(appended)
        self._times.setdefault(speaker, []).extend(
            [(float(a), float(b), at) for a, b in word_times] if timed else [None] * len(appended)
        )
        self._add(speaker, start, len(words), at)

    def final(self, event: dict) -> None:
        speaker = event["speaker"]
        prior = self._words.get(speaker, [])
        words = event["text"].split()
        # Committed words never revise, so the final normally only adds the
        # tail. If it disagrees, the speaker's turns keep their positions and
        # take the final's words, as the playground shows them.
        times = self._times.get(speaker, [])
        if prior == words[: len(prior)]:
            covered = len(prior)
            times = times + [None] * (len(words) - len(prior))
        else:
            # Which spoken time belongs to which corrected word is unknown.
            times = [None] * len(words)
            kept = []
            for turn in self._turns:
                if turn.speaker == speaker:
                    if turn.start >= len(words):
                        continue
                    turn.end = min(turn.end, len(words))
                kept.append(turn)
            self._turns = kept
            covered = max((t.end for t in kept if t.speaker == speaker), default=0)
        self._words[speaker] = words
        self._times[speaker] = times
        self._gaps.discard(speaker)
        self._add(speaker, covered, len(words), self._audio_end)

    def lines(self) -> list[dict]:
        """One `transcript.turn` payload per turn, in spoken order."""
        lines = []
        for turn in self._turns:
            line = {
                "type": "transcript.turn",
                "speaker": turn.speaker,
                "text": " ".join(self._words[turn.speaker][turn.start : turn.end]),
                "start_s": round(turn.first_s, 3),
                "end_s": round(turn.last_s, 3),
            }
            times = self._times[turn.speaker][turn.start : turn.end]
            if all(times):
                lags = sorted(at - end for _, end, at in times)
                typical = lags[len(lags) // 2]
                spoken = [t for t in times if t[2] - t[1] <= typical + STRAGGLER_S]
                line["speech_start_s"] = round(min(t[0] for t in spoken), 3)
                line["speech_end_s"] = round(max(t[1] for t in spoken), 3)
            lines.append(line)
        return lines

    def _add(self, speaker: str, start: int, end: int, at: float) -> None:
        if end <= start:
            return
        last = self._turns[-1] if self._turns else None
        if last is not None and last.speaker == speaker and last.end == start:
            last.end = end
            last.last_s = at
        else:
            self._turns.append(_Turn(speaker, start, end, at, at))
