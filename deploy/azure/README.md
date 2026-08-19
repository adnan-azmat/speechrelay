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
(`AZURE_VALIDATION.md`:113-118), so the AMD artifact is the one that stays
rebuild-verifiable on the fleet that actually runs it. Architecture is in the
prefix name deliberately: the artifact is FBGEMM-packed and
build-architecture-specific (invariant 7).

`SHA256SUMS` lives at the **prefix root**, never inside `se_dicon_int8/` — the
loader fails closed on any file in that directory the manifest does not record
(`dicon_serve/prequant.py`). Generate it from the directory that will become
the blob-prefix root:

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

The systemd stop hook calls the loopback-only administrative drain endpoint,
waits up to 47 seconds, and then asks Docker to stop with a 50-second fallback
grace. Normally the endpoint has already cancelled deadline-expired sessions,
so process shutdown is immediate; the longer fallback covers a failed local
drain call. Readiness falls before the wait. If invoking `/v1/admin/drain`
remotely, configure and supply `DICON_AUTH_HEADER`; never publish that endpoint
through the public listener.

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
