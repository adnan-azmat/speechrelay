# Review and merge: N3 diarizer and 800 ms serving defaults

Review task: https://github.com/adnan-azmat/speechrelay/issues/249

Owner request, 2026-09-27: implement the change, then perform a separate
self-review, verify on the existing Azure fleet within one hour, and merge.
This supersedes the original request to hand review to another session.
Temporary public UI/backend verification is authorized; an enduring fleet
rollout is not part of this task.

## Decided scope

- Preserve the served SE-DiCoN-en weights/artifact, pinned Torch/NeMo versions,
  per-channel int8 ASR, decoder/joint fp32, blank bias, FDDT and enrollment.
- Change ASR default context to `[70,9]`: ten 80 ms frames per chunk.
- Default diarizer is released `nvidia/Nemotron-3-Diarization`, revision
  `f667ed73aee57d40cc39428eb768b4fd87a0a29e`, at chunk8/right2, left0,
  FIFO/cache264 and update222. This is a custom 800 ms buffer configuration.
- N3 needs newer diarizer architecture code. Private upstream inference sources
  preserve the old ASR runtime; source hashes and adaptations are recorded in
  `dicon_serve/streaming/n3_private/PROVENANCE.json`.
- Average N3's native 10 ms predictions onto the existing 80 ms conditioning grid.
  Retain eight internal slots, all of them in other-speaker masks, while the
  public service still admits at most four speakers. Preserve compression flags
  when packing, splitting and snapshotting independent session caches.
- No enduring deployment, API speaker-limit or dependency-pin changes.

## Review acceptance and falsification

1. Read the final diff against the branch base. Reject any ASR weight, decoder,
   quantization, blank-bias or runtime-pin change beyond the requested context.
2. Check all default entrypoints, runtime metadata, explicit checkpoint overrides,
   and the default pinned cached N3 revision. Both model buffers must be 0.8 s;
   the existing serial buffer estimate is 1.6 s, not measured word latency.
3. Review private N3 inference adaptations against their exact upstream commit.
   Strict full checkpoint loading and native/private probability agreement must
   hold through FIFO/cache compression, sync and ragged async cases.
4. Run the fast test suite, Ruff and changed-text hygiene. Repeat the real CPU
   Slurm smoke using `scripts/check_n3_serving.py`: two sessions with unequal
   lengths and final tails, then full 12-second TS enrollment and decoding.
5. Check eight-slot admission, late-slot replacement, all-slot non-target masks,
   per-session compression state, cache snapshots and finite probabilities.
6. Distinguish execution smoke from accuracy/capacity evidence. Historical SF
   numbers and research MLC cpWER are not new serving capacity measurements.
7. Merge only after acceptance; report any issue instead of weakening checks.

## Enduring deployment follow-up

An existing mounted `sortformer.nemo` remains an explicit override. A future
model-bundle rollout must replace that file with the released N3 checkpoint and
regenerate SHA256SUMS while preserving `se_dicon_int8/` byte-for-byte. See
`deploy/azure/README.md`. The candidate was temporarily tested on the existing
fleet, but its desired image and published model bundle remain unchanged.

## Checks performed before handoff

- Fast suite: 800 passed, 16 model-dependent skips. The subsequently added
  pinned-revision resolver test passed with all 22 unit tests.
- Ruff lint and formatting: passed.
- Slurm15753: strict released-checkpoint loading under pinned Torch2.6 and
  single/batched CPU streaming passed.
- Slurm15754: private Torch2.6 vs native Torch2.12, 80 streaming steps each
  in sync and ragged async modes, including FIFO/cache compression. Frontend
  outputs were identical; maximum probability difference was 6.11e-7.
- Slurm15757: the real CPU serving smoke passed with production blank bias0.5,
  two120/121-second streams with final tails, and12-second TS enrollment.
  It used the existing local legacy ASR artifact with artifact hashes optional;
  the production service still requires hashes. This does not prove a deployed
  image or production model bundle. See the adjacent evidence JSON.

Reproduction scripts: `scripts/check_n3_backend.py` and
`scripts/check_n3_serving.py`. Run model checks through Slurm, never on the
login node. The native comparison needs the pinned NeMo Speech revision in
PROVENANCE.json in its separate environment; the private path uses the unchanged
serving environment. Compare matching NPZ arrays at atol2e-5/rtol1e-4.

## Final clean-commit validation

Slurm15758 completed successfully on commit
`5bfe9cfd2af465b5d05689f4b63025b4f6f96a5f`, with a clean checkout before and
after. It repeated the full serving smoke and native/private parity using the
committed scripts. All checks passed; see `n3_800ms_evidence.json` for artifact
and runtime fingerprints, scope and numerical differences. The committed fast
suite passed801 tests with16 model-dependent skips. The following handoff commit
only adds receipts and corrects documentation/copyright comments.


## Separate self-review and live Azure verification

The final functional diff was reviewed against
`64ef09e6674fb8df460743dcaef027433291e5c2`. ASR checkpoint, decoder,
quantization, dependency pins, batch ceiling and enrollment behavior were
preserved. N3 checkpoint loading is strict; the private adaptation has native
probability parity evidence through cache compression. Review found stale
SF model identification in the README diagram/download comment and corrected
those descriptions. No runtime fix was needed after the live test.

A candidate image was built on the existing F16als_v6 worker from clean source
`d5206e8`, on top of the existing pinned production image, replacing only the
package with `pip install --no-deps --no-build-isolation`. The runtime remained
Torch 2.6.0+cpu with the original NeMo/dependency environment. Both containers
kept their original CPU/memory limits, authentication, mounts and settings.
Only the temporary host diarizer file changed to the SHA-verified pinned N3
checkpoint. All six production ASR artifact files matched before and after.

- Both actual backends reported SE-DiCoN-en, N3, ASR context [70,9],
  diarizer [8,2], blank bias 0.5 and 1.6 s conservative combined buffer estimate.
- The real production playground, signed in through the exempt test account,
  streamed 45.3501875 seconds from Chromium's file-backed microphone. It showed
  two speakers, received two nonempty final transcripts, completed normally and
  closed with 1000. No browser errors or server error events occurred.
- Keyboard start worked. Streaming and completed screenshots were inspected at
  1440, 768 and 375 px. These check responsive rendering, not physical mobile audio.
- Direct backend MT streamed 120.0108125 seconds including an unaligned final
  tail; TS streamed 30.0049375 seconds with 12-second enrollment. Both emitted
  nonempty finals and reported exact input durations and normal completion.
  TS enrollment repeated six clean seconds; this is a lifecycle check, not
  target-speaker accuracy validation.
- An unauthenticated metadata request returned 401. Both containers remained
  running without OOM or structured error-level logs. The built package
  included the private source license and provenance.
- Self-review reran the fast suite: 801 passed, 16 skipped; Ruff lint/format
  passed. The adjacent `n3_azure_e2e.json` contains machine-readable receipts.

Screenshots, the browser trace, backend test driver and hosting comparison are
in the workspace at `docs/planning/2026-09-27/n3-249/`. This proves live
compatibility on the production runtime/artifact. It does not measure cpWER,
word latency, sustained concurrent capacity or transparent session recovery.

Cleanup verified: worker and ingress instance counts returned to zero; the
closed-window readiness probe passed. Temporary review blobs and the mistakenly
created standalone VM/resource group were deleted. The whole window was
21.37 minutes (0.3562 hours), with a conservative compute
estimate below $0.45 before storage/network charges. The next fleet start still
uses the previously published image/model bundle until an enduring rollout.
