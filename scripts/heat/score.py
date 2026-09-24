"""Score retained serving events under Slurm with the research normalizer."""

import json
import os
import sys
from pathlib import Path

if not os.environ.get("SLURM_JOB_ID"):
    raise RuntimeError("run under Slurm")

import meeteval
from dicon.eval.seglst import normalize_hyp_segments, reference_segments, to_seglst
from dicon.txt_norm import get_text_norm
from lhotse import CutSet

normalize = get_text_norm("whisper_nsf")
for name in sys.argv[1:]:
    path = Path(name)
    result = json.loads(path.read_text())
    root = Path(result["args"]["index"]).parent
    index = json.loads((root / "index.json").read_text())
    cuts = {cut.id: cut for cut in CutSet.from_file(root / "cuts.jsonl.gz")}
    scores = []
    for i, (session, events) in enumerate(result["events"].items()):
        cut = cuts[index[(i + result["args"].get("meeting_offset", 0)) % len(index)]["id"]]
        cut = cut.truncate(offset=0, duration=result["audio_seconds"], preserve_id=True)
        ref = reference_segments(cut, session, normalize)
        hyp = []
        for event in events:
            if event["kind"] == "error":
                raise RuntimeError(event["payload"])
            if event["kind"] != "final":
                continue
            for word in event["payload"]["_words"]:
                hyp.append(
                    {
                        "session_id": session,
                        "speaker": event["payload"]["speaker"],
                        "start_time": word["start"],
                        "end_time": word["end"],
                        "words": word["word"],
                    }
                )
        hyp = normalize_hyp_segments(hyp, normalize)
        row = {"session": session, "cut_id": cut.id}
        for metric in ["tcpwer", "cpwer"]:
            score = getattr(meeteval.wer, metric)(
                reference=to_seglst(ref),
                hypothesis=to_seglst(hyp),
                **({"collar": 5} if metric == "tcpwer" else {}),
            )[session]
            row[metric] = {"errors": score.errors, "length": score.length, "rate": score.error_rate}
        scores.append(row)
    path.with_suffix(".scores.json").write_text(json.dumps(scores, indent=2) + "\n")
    print(path.name, json.dumps(scores), flush=True)
