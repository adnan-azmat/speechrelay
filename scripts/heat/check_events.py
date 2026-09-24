"""Validate retained real-engine events, including append-only publication."""

import itertools
import json
import sys
from pathlib import Path


def check(result):
    sessions = 0
    for events in result["events"].values():
        appended, revisions, finals = {}, {}, set()
        completed = 0
        for event in events:
            kind, payload = event["kind"], event["payload"]
            if kind == "error":
                raise AssertionError(payload)
            if kind == "partial":
                speaker = payload["speaker"]
                prior = appended.setdefault(speaker, [])
                assert payload["stable_prefix_words"] == len(prior)
                assert payload["revision"] > revisions.get(speaker, 0)
                revisions[speaker] = payload["revision"]
                prior.extend(payload["appended"])
            elif kind == "final":
                speaker = payload["speaker"]
                assert speaker not in finals
                finals.add(speaker)
                words = payload["_words"]
                assert appended.get(speaker, []) == [w["word"] for w in words]
                assert all(a["start"] <= b["start"] for a, b in itertools.pairwise(words))
                assert payload["text"] == " ".join(w["word"] for w in words)
            elif kind == "completed":
                completed += 1
                assert payload["reason"] == "end_of_stream"
        assert completed == 1
        assert set(appended) <= finals
        sessions += 1
    return sessions


if __name__ == "__main__":
    for name in sys.argv[1:]:
        result = json.loads(Path(name).read_text())
        print(Path(name).name, check(result), "sessions passed")
