"""Streaming output events and token->word assembly for SentencePiece BPE."""

from dataclasses import dataclass, field
from typing import List


@dataclass
class WordEvent:
    word: str
    start: float  # audio time of first token's encoder frame (s)
    end: float  # audio time just after last token's frame (s)
    emitted_at: float  # audio time that had been consumed when the word became final (s)

    @property
    def latency(self) -> float:
        return self.emitted_at - self.end


@dataclass
class StreamResult:
    words: List[WordEvent] = field(default_factory=list)
    partial_tokens: List[str] = field(
        default_factory=list
    )  # tokens of the in-flight (unfinished) word

    @property
    def text(self) -> str:
        return " ".join(w.word for w in self.words)


class WordAssembler:
    """Accumulates (piece, global_frame) pairs and closes words at '▁' boundaries.

    RNNT greedy output is monotonic: once a token is emitted it never changes, so
    a word is final as soon as the next word starts (or the stream ends)."""

    def __init__(self, frame_seconds: float):
        self.frame_seconds = frame_seconds
        self._pieces: List[str] = []  # pieces of the currently open word
        self._frames: List[int] = []
        self.words: List[WordEvent] = []

    def _close_word(self, emitted_at: float):
        if not self._pieces:
            return
        word = "".join(self._pieces).replace("▁", "").strip()
        if word:
            self.words.append(
                WordEvent(
                    word=word,
                    start=self._frames[0] * self.frame_seconds,
                    end=(self._frames[-1] + 1) * self.frame_seconds,
                    emitted_at=emitted_at,
                )
            )
        self._pieces, self._frames = [], []

    def add(self, piece: str, global_frame: int, emitted_at: float):
        if piece.startswith("▁") and self._pieces:
            self._close_word(emitted_at)
        self._pieces.append(piece)
        self._frames.append(global_frame)

    def finish(self, emitted_at: float) -> List[WordEvent]:
        self._close_word(emitted_at)
        return self.words

    @property
    def open_pieces(self) -> List[str]:
        return list(self._pieces)

    def fork_pending(self) -> "WordAssembler":
        """Copy only revisable state for transactional batch decoding."""
        fork = WordAssembler(self.frame_seconds)
        fork._pieces = list(self._pieces)
        fork._frames = list(self._frames)
        return fork

    def commit_pending(self, fork: "WordAssembler") -> None:
        """Commit words and open pieces produced by a successful staged decode."""
        self.words.extend(fork.words)
        self._pieces = list(fork._pieces)
        self._frames = list(fork._frames)
