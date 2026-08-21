# Azure VM Scale Set deployment

This template deploys the selected small-fleet topology: two zonal, warm VMSS
instances behind a private Standard Load Balancer. Attach its static private
VIP to an existing Application Gateway v2 for TLS, authentication/WAF policy,
and WebSocket forwarding. Application Gateway sees the LB VIP, not individual
workers; per-worker drain is therefore owned by the service and Standard LB
readiness probe, not Application Gateway connection draining.

Clients use the single-connection `/v1/stream` handshake, so the L4 load
balancer selects one worker once and session creation plus streaming remain on
that worker. The legacy POST-then-WebSocket API is not safe through this
topology because separate connections can hash to different VMs.

The VMSS managed identity receives read-only Blob Data Reader and private-ACR
pull access. Each node
copies one immutable model prefix to local OS disk before starting the container;
no storage key, registry password, or model URL token is embedded. Startup uses
the instance identity to log into ACR and retries identity/RBAC propagation plus
Blob download for up to ten minutes. The image reference must be pinned by
digest and belong to `containerRegistryName`.
The versioned Blob prefix must include `SHA256SUMS` entries for every file under
`se_dicon_int8/` and for `sortformer.nemo`; startup verifies it before model
loading. `se_dicon_int8/` is the hash-complete `2.6.0+cpu` artifact, **not** the
historical `prequant_current`, which is `2.6.0+cu124`, carries no per-file
hashes, and is refused by the CPU image.

The canonical artifact is the **AMD** build published at
`dicon-serve/2026-08-19-amd64` (state file SHA-256 `32e7ef59…`), not the Intel
build from Slurm job `617810` (same 1,116,878,104 B, but SHA-256 `60b2ea76…` —
per-host rebuilds are not byte-identical, `AZURE_VALIDATION.md` §4). Every
target host is AMD EPYC, and two independent AMD builds agree byte-for-byte
(`AZURE_VALIDATION.md`:113-118). Architecture is in the prefix name
deliberately: the artifact is FBGEMM-packed and build-architecture-specific
(invariant 7).

**The published artifact predates `fe5884c` and is only partly
rebuild-verifiable.** Rebuild-verifiability was the stated reason for choosing
the AMD build over the Intel one, so the limit matters. `fe5884c` changed what
the builder emits: `manifest.json` now records the checkpoint basename plus
`source_nemo_sha256` instead of an absolute path, and `model_config.yaml` no
longer carries the training-only `dicon_data` block. An AMD rebuild today
therefore reproduces **5 of the 7** `SHA256SUMS` lines — `model_int8.pt`
(the 1.1 GB state file, which is what actually holds the model), the three
tokenizer assets, and `sortformer.nemo`. It cannot reproduce `manifest.json`
or `model_config.yaml`. Verifying the published artifact by rebuild means
checking those five and diffing the other two by content, not by hash.

**The published bytes contain the build host's username and cluster paths,
permanently.** `se_dicon_int8/manifest.json` carries
`"source_nemo": "/home/azureuser/models/se_dicon.nemo"`, and
`model_config.yaml` carries the whole `dicon_data` block with
`/home3/adnan/data/TS_ASR/...` paths. `fe5884c` fixed the builder, not this
artifact, and the prefix is never overwritten. The container is private with
anonymous access disabled and shared-key access disabled, so the practical
disclosure risk is low — but the fact is permanent, and the next published
prefix is the first one that will be clean.

`SHA256SUMS` lives at the **prefix root**, never inside `se_dicon_int8/`.
Keeping it out is a convention that keeps one manifest authoritative for the
whole prefix — *not* a fail-closed check: `prequant.py` explicitly exempts the
name (`path.name not in {MANIFEST_NAME, "SHA256SUMS"}`), so a stray copy inside
`se_dicon_int8/` would be silently ignored rather than rejected. The loader
does fail closed on any *other* unrecorded file in that directory. Generate it
from the directory that will become the blob-prefix root:

```bash
find se_dicon_int8 -type f -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
sha256sum sortformer.nemo >> SHA256SUMS
```

The worker subnet has an explicit Standard NAT Gateway for image, package and
Blob downloads; workers still have no inbound public IP. Rolling upgrades use
surge capacity so a two-instance fleet can retain two warm old instances while
the replacement becomes ready, subject to regional SKU quota.

```bash
az deployment group create --resource-group "$RESOURCE_GROUP" \
  --template-file deploy/azure/main.bicep \
  --parameters storageAccountName="$MODEL_STORAGE" \
    modelVersion=dicon-serve/2026-08-05 \
    containerRegistryName=myregistry \
    containerImage='myregistry.azurecr.io/dicon-serve@sha256:...' \
    ingressSourcePrefix=10.42.2.0/24 \
    sshPublicKey="$(< ~/.ssh/id_ed25519.pub)"
```

Before production traffic, verify `lscpu` reports at least 16 distinct physical
cores for `Standard_F32s_v2` in the selected region, then rerun the network
benchmark on that exact SKU. The startup script selects one logical CPU from
each of 16 cores; it fails closed if topology cannot supply them. Remove an
instance from new admission first and wait for the LB's three-probe
withdrawal before replacement. Expect interrupted clients to open a new session
because live model state is intentionally not migrated. Validate this exact
sequence with an active WebSocket before production rollout; gateway draining
of the shared LB VIP cannot substitute for it.

## `DICON_HOST` and `DICON_AUTH_HEADER` are a pair — read this before opening 8000

`cloud-init.yaml` sets **neither**, and the worker binds `127.0.0.1` by default.
As written, therefore, this template deploys a service reachable only from the
VM itself. Nothing here is open, and that is the safe direction — but it is not
a working topology, and the failure is silent in both halves:

* `main.bicep`'s load balancer probes `/ready` on **port 8000 at each VM's
  private IP** and routes 8000 → 8000 to the same place. Every instance fails
  that probe, so the backend pool empties and the VIP serves nothing.
* The `ApplicationHealthLinux` extension in the same template probes `/ready`
  over the VM's **own loopback**, where the worker *is* listening, and keeps
  reporting every instance healthy. Split brain: VMSS sees a healthy fleet, the
  load balancer sees an empty one.

Fixing it means adding **both** environment variables to the `docker run` line
in `cloud-init.yaml`, in the same change:

```
-e DICON_HOST=0.0.0.0
-e DICON_AUTH_HEADER="$credential"
```

Adding only the first does not start: `resolve_bind_host()` refuses a
non-loopback bind while `DICON_AUTH_HEADER` is unset, because `_authorize()` is
a complete no-op without it and the result would be an open, unauthenticated
transcription service on the peer subnet that `ingressSourcePrefix` admits.
That work is ticket **SR-020** and is never a side effect of another change.

**There is no supported way to deliver `$credential` to these hosts yet.**
`main.bicep` has no parameter for it, and improvising one puts the secret in
ARM `customData` — which Azure retains in deployment history — or in `docker
inspect` and `/proc/<pid>/environ`. Provisioning it properly (Key Vault, fetched
by the VM's managed identity into a root-only file) is a named **SR-021**
precondition; see `docs/OPEN_ITEMS.md`. Do not improvise it in `customData`.

The systemd stop hook runs `/usr/local/sbin/drain-dicon`, which calls the
administrative drain endpoint over loopback, waits up to 47 seconds, and then
asks Docker to stop with a 50-second fallback grace. Normally the endpoint has
already cancelled deadline-expired sessions, so process shutdown is immediate;
the longer fallback covers a failed local drain call. Readiness falls before the
wait. **Once `DICON_AUTH_HEADER` is set, that local call needs the credential
too** — `/v1/admin/drain` requires it from every origin, loopback included,
because a same-host reverse proxy makes every peer address look like
`127.0.0.1`. `drain-dicon` therefore reads `/etc/dicon/auth-header` (one line,
`Authorization: <value>`, root-only) with `curl -H @file` when that file exists,
and logs loudly to the journal when the drain call fails instead of swallowing
it. Nothing in this template creates that file — see the SR-021 precondition
above. Never publish `/v1/admin/drain` through the public listener.

This module intentionally supplies the private worker foundation, not the
organization-specific public gateway. The gateway configuration is a required
deployment input: route only `/health`, `/ready`, `/v1/stream`, and explicitly
selected compatibility paths; keep `/metrics` on an operations-only route;
block `/v1/admin/drain`; use `/ready` as a plain HTTP probe; terminate TLS; and
enforce Entra/JWT or an authenticated-header policy before traffic reaches the
workers. The NSG accepts port 8000 only from `ingressSourcePrefix`, which must be
the gateway/operations subnet rather than the whole VNet.

Storage and ACR public endpoints are used during bootstrap through the NAT
Gateway. If either service disables public network access, provide its private
endpoint and private DNS in the VNet before deployment. The AzCopy bootstrap is
pinned to v10.31.0; a golden VM image is preferable where the OS package set and
bootstrap binary must also be byte-reproducible.

The template exposes no public IP or SSH rule. Use Azure Bastion/JIT through
your established operations network if break-glass access is required.
