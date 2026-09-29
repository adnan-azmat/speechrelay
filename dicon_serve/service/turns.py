"""A stored session's conversation, built the way the playground builds it (#268).

HEAT4's `transcript.final` is one line per speaker for the whole session, so a
stored transcript made of finals alone loses the order of speech, where each
turn falls and who spoke at the same time. The playground rebuilds those from
partials (`speechrelay-play` `src/lib/transcript.ts`, `applyPartial` and
`applyFinal`); this is the same rule, so a saved session reads as the live one
did. Positions are the partials' `audio_end_s`, which is session time, rather
than engine word times, which restart for a late-admitted ASR row (#245).
"""

from __future__ import annotations

import math
from dataclasses import dataclass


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
        self._revisions: dict[str, int] = {}
        self._gaps: set[str] = set()
        self._turns: list[_Turn] = []
        self._audio_end = 0.0

    def partial(self, event: dict) -> None:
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
        words.extend(event["appended"])
        self._add(speaker, start, len(words), at)

    def final(self, event: dict) -> None:
        speaker = event["speaker"]
        prior = self._words.get(speaker, [])
        words = event["text"].split()
        # Committed words never revise, so the final normally only adds the
        # tail. If it disagrees, the speaker's turns keep their positions and
        # take the final's words, as the playground shows them.
        if prior == words[: len(prior)]:
            covered = len(prior)
        else:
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
        self._gaps.discard(speaker)
        self._add(speaker, covered, len(words), self._audio_end)

    def lines(self) -> list[dict]:
        """One `transcript.turn` payload per turn, in spoken order."""
        return [
            {
                "type": "transcript.turn",
                "speaker": turn.speaker,
                "text": " ".join(self._words[turn.speaker][turn.start : turn.end]),
                "start_s": round(turn.first_s, 3),
                "end_s": round(turn.last_s, 3),
            }
            for turn in self._turns
        ]

    def _add(self, speaker: str, start: int, end: int, at: float) -> None:
        if end <= start:
            return
        last = self._turns[-1] if self._turns else None
        if last is not None and last.speaker == speaker and last.end == start:
            last.end = end
            last.last_s = at
        else:
            self._turns.append(_Turn(speaker, start, end, at, at))
