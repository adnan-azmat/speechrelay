# Serving-stack research

Examined 2026-08-05. Primary documentation and maintained source were preferred.
The decision is intentionally narrow: reuse mature transport and model
primitives, but retain a small scheduler because no generic runtime models this
pipeline's two independent clocks, speaker-row expansion, and per-session
mutable caches without recreating the scheduler inside that runtime.

Version ledger for reproducibility: the adopted runtime pins NeMo commit
`8cad3a635a36782cb91571edcb4d1c4ec07b836e` (2.8.0rc0 source), FastAPI 0.139.0,
Starlette 1.3.1, Uvicorn 0.50.2 and WebSockets 16.0. The comparison examined
Triton r26.04, BentoML 1.4.39, Ray 2.55.1, KServe 0.18.0, sherpa-onnx 1.12.27,
and the WhisperLive `main` documentation snapshot on the date above. Riva,
NeMo Export-Deploy and Dynamo use rolling NVIDIA documentation; their examined
reference is therefore the dated documentation link rather than a binary used
by this repository. Framework source licenses are Apache-2.0 except
MIT-licensed FastAPI and WhisperLive and the BSD-3-Clause Starlette, Uvicorn and
WebSockets components; checkpoint/container terms remain separate and must be
reviewed by the deployer.

| project/component | maintenance and licence | useful here | limitation and decision |
|---|---|---|---|
| [NVIDIA NeMo Speech](https://docs.nvidia.com/nemo/speech/nightly/asr/inference.html), [source](https://github.com/NVIDIA-NeMo/NeMo) | active; Apache-2.0 framework | cache-aware RNNT, streaming Sortformer, speaker embeddings | Model primitives are reused. NeMo does not supply the network session/admission scheduler. |
| [Streaming Sortformer](https://docs.nvidia.com/nemo/speech/nightly/asr/speaker_diarization/models.html) | active NeMo component; checkpoint has NVIDIA model terms | four stable streaming slots and Arrival-Order Speaker Cache | Adopt. It has no documented exact-speaker-count neural constraint; the API option is downstream slot admission. |
| [NeMo TitaNet](https://docs.nvidia.com/nemo/speech/nightly/asr/speaker_recognition/results.html) | active NeMo component; Apache-2.0 code, NVIDIA checkpoint terms | credible text-independent embedding baseline | Reject for production matching. Causal mixture-derived candidates reached only 23--50% identification in the non-leaky screen; overlap contamination defeated the verifier. The adapter remains only to reproduce the rejected experiment. |
| [PalabraAI ReDimNet2](https://github.com/PalabraAI/redimnet2), [paper](https://arxiv.org/abs/2603.11841) | young active research code; MIT repository; main commit `cdc875670034dd7068013ca2ab21ec083a040ff8` examined 2026-08-06 | very small CPU speaker encoders: B0 1.1M/0.33 GMAC and B1 2.1M/0.56 GMAC per published 2 s input | Reject as a production replacement after the paired screen below. It loads cheaply, but does not solve contaminated causal slot evidence. Keep evaluation-only; never use runtime `torch.hub` downloads. |
| [FastAPI/Starlette WebSockets](https://starlette.dev/websockets/), [Uvicorn](https://www.uvicorn.org/settings/) | active; BSD-3-Clause | typed HTTP, ASGI lifespan, WebSockets, bounded transport queues, ping and graceful timeout | Adopt as transport. Handlers submit immutable commands and never call models. |
| [gRPC bidirectional streaming](https://grpc.io/docs/languages/python/basics/) | active; Apache-2.0 | strong typed enterprise transport and cancellation | Compatible future adapter, not required for v1. Cancellation would use the same scheduler path. |
| [NVIDIA Triton](https://docs.nvidia.com/deeplearning/triton-inference-server/user-guide/docs/user_guide/model_configuration.html) | active r26.04; BSD-3-Clause | mature health/metrics and sequence batching | Reject as worker runtime. Direct sequence batching fixes sequences to slots and cannot express independent diarizer/ASR cadence plus speaker fan-out. A Python backend would still contain this scheduler; ONNX also failed end-to-end accuracy here. |
| [NVIDIA Riva](https://docs.nvidia.com/deeplearning/riva/user-guide/docs/public/asr/asr-overview.html) | active commercial stack | mature streaming gRPC ASR operations | Reject: GPU/Triton deployment does not preserve this CPU PyTorch DiCoN conditioning path. |
| [NeMo Export-Deploy](https://docs.nvidia.com/nemo/export-deploy/latest/index.html) | active; Apache-2.0 | export/deployment tooling for supported model families | Reject for this worker: no validated CPU route for the paired stateful speech models. |
| [NVIDIA Dynamo](https://docs.nvidia.com/dynamo/getting-started/introduction) | active/alpha; Apache-2.0 | distributed generative-model serving | Reject: GPU LLM/KV-cache architecture, not streaming RNNT/Sortformer state. |
| [Ray Serve dynamic batching](https://docs.ray.io/en/latest/serve/advanced-guides/dyn-req-batch.html) | active; Apache-2.0 | replicas, queues, health and streaming responses | Reject initially. It adds a control plane but still needs a custom state-aware batcher. Reconsider only for measured multi-node demand. |
| [BentoML adaptive batching](https://docs.bentoml.org/en/latest/get-started/adaptive-batching.html) | active (1.4.39 examined); Apache-2.0 | packaging and unary request batching | Reject: no stateful two-clock session/slot scheduler; batch order is not a state mapping contract. |
| [KServe V2](https://kserve.github.io/website/docs/concepts/architecture/data-plane/v2-protocol) | active; Apache-2.0 | Kubernetes rollout and unary inference protocol | Not an application runtime for full-duplex sessions. It may deploy this finished container if AKS is later selected. |
| [sherpa-onnx WebSocket server](https://k2-fsa.github.io/sherpa/onnx/python/streaming-websocket-server.html) | active; Apache-2.0 | useful multi-client protocol and queue reference | Reject for reuse: it requires ONNX Runtime and cannot represent DiCoN FDDT/enrollment; ORT regressed this repository by 14--20 pp cpWER. |
| [WhisperLive](https://github.com/collabora/WhisperLive) | maintained; MIT | client UX ideas | Reject: Whisper chunking and no compatible MT/TS state semantics. |

The adopted target path reuses Sortformer's documented arrival-order cache:
enrollment audio pre-fills a reserved slot before live frames, and a one-second
live-activity gate rejects absence. This removes a model and avoids extracting a
speaker embedding from inseparable mixture audio. On the 40-session non-leaky
screen (32 target-present, 8 target-absent) it produced 29/32 correct locks,
3/32 no-match, 0/32 wrong locks, and 0/8 absent accepts. A later full-corpus
non-oracle run (Slurm job `6205`, 3,000 cuts) measured 79.25% correct target
locks and a 9.875% wrong-speaker lock rate over 2,400 target-present sessions;
the `0/32` above is a 32-trial screen and must not be read as a wrong-speaker
rate. `docs/ACCURACY.md` §9c carries the full record (issue #78). Native
post-hoc cache cosine matching was also rejected: its
best zero-FAR causal policy identified only 20/32 targets.

### ReDimNet2 B0/B1 screen

On 2026-08-06, jobs `617848`--`617852` compared TitaNet, ReDimNet2-B0-LM,
and ReDimNet2-B1-LM on the same saved non-leaky, causal Sortformer-slot evidence.
The 37-session manifest contained 30 present and seven absent targets; enrollment
came from a different source recording. Candidate construction used only the
mixture and causal Sortformer probabilities. Oracle target slots were used only
after locking to score the result.

At zero observed absent accepts, all three encoders identified only **7/30
(23.3%)** present targets and rejected 23/30; none chose a wrong present slot.
The median lock time among those seven correct decisions was 9.36 seconds,
versus 1.58-second mean audio time for current prefill on its production screen.
Lowering ReDimNet2's cosine threshold to 0.2 added an absent false accept without
finding another correct target. At 0.1, B0 produced two wrong locks and three
of seven absent accepts; B1 produced three wrong locks and two absent accepts.
The bottleneck is candidate contamination, not TitaNet model size.

B0/B1 loaded much faster than the NeMo TitaNet stack, but they were not faster
for the variable-length embedding work in this faithful adapter: embedding RTF
was 0.0158/0.0167 versus TitaNet's batched 0.0083. The upstream ReDimNet2
forward has no length argument, so unequal clips were processed independently
to avoid padding changing attentive pooling. These component figures do not
measure the production prefill policy, which loads no speaker-verification
model. That policy recorded 29/32 correct, 0/32 wrong, and 0/8 absent accepts
on its own 40-session screen (32 present / 8 absent), a different manifest from
this 37-session screen (30 present / 7 absent), so the two are not directly
comparable. The production policy's full-corpus wrong-speaker rate is 9.875%;
`docs/ACCURACY.md` §9c carries the full record (issue #78). A comparison needs
matched corpora, which nobody has run.

Raw results are under
`/home3/adnan/data/TS_ASR/dicon_serve_prod_20260806/redimnet2/`. B0/B1 release
weights were pinned locally with SHA-256
`4b5a8c00f813ab0d92fc81ea7c504475d8201bed608fb2c6aaba65be723e9c61` and
`9f5b2364524c3ce42f4852b8d9e6c8eb0c14a5a8878dba27f0c93ca500ee37f3`.
The repository is MIT; checkpoint/training-data provenance still requires the
same deployment legal review as any biometric model.

## Architecture consequence

One process owns one loaded model set and one dedicated scheduler thread. The
ASGI loop owns sockets only. The scheduler holds all session/model state,
collects one ready Sortformer item per session, and separately collects ASR
speaker rows. Model calls are serialized but batched; sockets remain concurrent.
Workers scale as separately pinned processes or containers, and a session never
migrates between them. The production `/v1/stream` handshake therefore creates
the session as the first message on the same WebSocket that carries its audio;
it does not rely on affinity between separate HTTP and WebSocket connections.

The independent review required transactional state pack/split, per-row ASR
timestamps, join-after-first-tick coverage, a high-priority cancellation path,
bounded/coalescing outbound queues, and explicit enrollment lock hysteresis.
Those are implementation invariants, not deployment suggestions.

## Azure comparison

Official Microsoft documentation examined 2026-08-05:

| option | fit | decision criterion |
|---|---|---|
| [VM Scale Sets](https://learn.microsoft.com/en-us/azure/virtual-machine-scale-sets/virtual-machine-scale-sets-maxsurge) | direct affinity/NUMA control, local artifact cache, rolling MaxSurge and health repair | Preferred for a small performance-sensitive fleet if measurements favor one pinned worker per VM. |
| [AKS](https://learn.microsoft.com/en-us/azure/aks/best-practices-app-cluster-reliability) | dedicated node pools, probes, PDBs, topology spreading, Prometheus; highest operations cost | Choose when measured scale or organizational needs justify Kubernetes. CPU/topology manager behavior must be benchmarked. |
| [Azure Container Apps](https://learn.microsoft.com/en-us/azure/container-apps/premium-ingress) | low operations, WebSocket ingress, min replicas and revision routing | Pilot only after real WebSocket soak. It lacks equivalent physical-core/NUMA control and connection count is not ASR load. |
| App Service | WebSockets and simple deployment | Not preferred for deterministic heavy CPU placement. |
| [Azure ML online endpoints](https://learn.microsoft.com/en-us/azure/machine-learning/concept-endpoints-online?view=azureml-api-2) | model registry and managed synchronous HTTP | Reject for long-lived bidirectional state. |

No platform migrates mutable live-session state. Run at least two warm instances
in separate zones, stop admission before drain, and require clients to start a
new session after a lost connection. Application Gateway v2 supports
[WebSockets](https://learn.microsoft.com/en-us/azure/application-gateway/application-gateway-websocket)
and [connection draining](https://learn.microsoft.com/en-us/azure/application-gateway/configuration-http-settings#connection-draining),
but when its only backend is a shared private-LB VIP it cannot drain one VMSS
worker. Per-worker replacement uses service readiness, explicit bounded drain,
and Standard LB probe convergence.
Artifacts should be immutable and copied from Blob storage to verified local
disk before readiness; [BlobFuse cache-on-open](https://learn.microsoft.com/en-us/azure/storage/blobs/blobfuse2-configure-caching)
must not sit on the hot inference read path.

Azure vCPU is not synonymous with a physical core. Some SKUs expose SMT threads;
Microsoft's [vCore customization](https://learn.microsoft.com/en-us/azure/virtual-machines/vm-customization)
can set one vCPU per core on supported SKUs. Every capacity claim must record the
actual `lscpu` topology and benchmarked physical-core allocation.
