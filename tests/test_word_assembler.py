from dicon_serve.streaming.events import WordAssembler


def _assembler():
    assembler = WordAssembler(0.08)
    for piece, frame in (("▁no", 10), ("▁cont", 20), ("in", 21), ("ually", 22)):
        assembler.add(piece, frame, emitted_at=2.0)
    return assembler


def test_a_speakers_last_word_closes_after_idle_frames_not_before():
    # Without the idle close, "continually" waited for the speaker's next word (#274).
    assembler = _assembler()
    assert [w.word for w in assembler.words] == ["no"]
    assembler.close_if_idle(end_frame=28, idle_frames=6, emitted_at=2.2)
    assert assembler.open_pieces == ["▁cont", "in", "ually"]
    assembler.close_if_idle(end_frame=29, idle_frames=6, emitted_at=2.3)
    word = assembler.words[-1]
    assert (word.word, word.start, word.end, word.emitted_at) == ("continually", 1.6, 1.84, 2.3)
    assert assembler.open_pieces == []


def test_a_piece_within_the_idle_window_continues_the_same_word():
    assembler = _assembler()
    assembler.close_if_idle(end_frame=27, idle_frames=6, emitted_at=2.2)
    assembler.add("s", 27, emitted_at=2.2)
    assert [w.word for w in assembler.finish(2.4)] == ["no", "continuallys"]
