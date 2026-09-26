# Azure VM Scale Set deployment

This template deploys the selected small-fleet topology: two zonal, warm VMSS
instances behind a private Standard Load Balancer. Public ingress is Cloudflare
Tunnel (see the next section); attaching the LB's static private VIP to an
existing Application Gateway v2 remains the documented alternative for TLS,
authentication/WAF policy, and WebSocket forwarding. Application Gateway sees
the LB VIP, not individual workers; per-worker drain is therefore owned by the
service and Standard LB readiness probe, not Application Gateway connection
draining.

Clients use the single-connection `/v1/stream` handshake, so the L4 load
balancer selects one worker once and session creation plus streaming remain on
that worker. The legacy POST-then-WebSocket API is not safe through this
topology because separate connections can hash to different VMs.

## Public ingress: Cloudflare Tunnel (SR-040 / issue #31) — UNVERIFIED ON A HOST

    Internet → Cloudflare edge → cloudflared (one ingress-tier replica) →
        private LB 10.42.1.10:8000 →
        any healthy worker

One ingress replica preserves two vCPU of headroom under centralindia's binding
20-vCPU regional quota: the 16-vCPU worker plus 2-vCPU ingress VM request 18.

Default OFF (`enableCloudflareTunnel=false`): the `ingress` subnet
(`10.42.2.0/24`) and its deny-all-inbound NSG are still created because they
cost nothing and the worker NSG must reference a prefix that really exists;
no ingress VMSS, identity, or role assignment is created. Workers always
receive the unchanged SR-092 cloud-init and never run cloudflared.

Two findings measured against the live `speechrelay.online` zone on
2026-08-24 with two healthy replicas — measured, not assumed:

1. **Tunnel replicas do NOT load balance.** 28 of 28 WebSocket connections
   (12 sequential, then 16 concurrent) were served by a single replica; zero
   reached the other. Replicas are failover/HA only.
2. **A graceful SIGTERM does not close WebSockets cleanly.** It drains for
   ~30 s, then the long-lived WebSocket ends with code 1006 ("no close frame
   received or sent"). The session does NOT migrate to the surviving replica;
   TCP cannot migrate.

Finding 1 is load-bearing and dictates the topology: unprivileged
`cloudflared` runs only in the separate ingress VMSS in `10.42.2.0/24`, whose
instances are not LB backends, and targets the **private load balancer, never
localhost**. Pointing each replica at its own local worker
would funnel every session onto whichever single instance holds the active
tunnel and silently destroy the capacity model (one session per two physical
cores); the private LB restores real spreading through its already-proven
`/ready` probe. The unit's stop grace is 30 s to match the measured drain —
it sizes the window, it does not make the close clean; clients reconnect and
re-enroll.

**Open item, documented not solved:** all ingress bandwidth funnels through
whichever single replica's `cloudflared` the edge selected. That is audio-rate
traffic, not compute, but it is unmeasured at fleet scale — no number is
claimed for it anywhere in this repo, do not invent one.

Setup (tunnel UUID is not a secret; the credential JSON is):

```bash
cloudflared tunnel login
cloudflared tunnel create speechrelay          # prints the UUID -> tunnelId
cloudflared tunnel route dns speechrelay <hostname>
az keyvault secret set --vault-name kv-speechrelay-dev \
  --name cloudflare-tunnel-credentials \
  --file ~/.cloudflared/<uuid>.json            # VALUE = the credential JSON
```

Deploy with `--parameters enableCloudflareTunnel=true tunnelId=<uuid> tunnelHostname=<hostname>`
(the deployment fails if either is omitted). The credential travels the SR-092
path and nothing else: its URL rides in customData, the value is fetched at
boot by the managed identity into `/etc/cloudflared/tunnel-credentials.json`
(`0640 root:cloudflared`), covered by a separate Key Vault Secrets User assignment
— never customData, argv, env or a unit file. The tunnel and fleet credentials
are deliberately isolated in separate directories and groups: cloudflared
cannot read the fleet credential, and the network-facing worker container
cannot read the tunnel credential.
`cloudflared` is pinned (2026.8.2, SHA-256
`fcfb02b575a52ca1af2e3267af4e1517bcdeb30ac48c834c69abaed3c0576ad2`, hashed
from the tagged release artifact) and re-verified on every start; a mismatch
fails the boot loudly. Rotation = update the vault secret, restart the units.

**The tunnel is not auth.** TLS terminates at Cloudflare and plain HTTP
reaches the LB; nothing changes about SR-020: `DICON_HOST=0.0.0.0` still
requires the configured credential, `_authorize()` still runs on every route,
and there is deliberately no bypass, allowlist or trusted-proxy exemption.
`DICON_FORWARDED_ALLOW_IPS` stays unset — trusting forwarded headers would let
a caller forge the loopback peer address that `/v1/admin/drain` exempts.
The worker instead uses `CF-Connecting-IP` only for failed-auth throttle keys
when the ASGI peer is in `ingressSubnetPrefix` (`10.42.2.0/24`). These two
settings are unconditional: without ingress, no request can arrive from that
subnet, so the worker continues to use the ASGI peer.

Nothing above has been deployed: the Bicep and cloud-init changes are
unverified on any real host, and the offline checks have historically passed
while deployment-blocking defects were live. A first enabled deployment must
re-prove the SR-092 smoke arms AND establish: tunnel up end-to-end, credential
read by uid `cloudflared` through its own group 2001, a real WebSocket transcript over
the tunnel, and the SIGTERM drain behavior described above.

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
    modelVersion=dicon-serve/2026-08-19-amd64 \
    containerRegistryName=myregistry \
    containerImage='myregistry.azurecr.io/dicon-serve@sha256:...' \
    ingressSourcePrefix=10.42.2.0/24 \
    keyVaultName=kv-speechrelay-dev \
    sshPublicKey="$(< ~/.ssh/id_ed25519.pub)"
```

`keyVaultName` must name an **existing** RBAC-mode vault holding the
`authSecretName` secret (default `worker-auth-header`); the template references
it as `existing` and never creates it. Neither parameter is `@secure()`, because
neither is a secret — no credential value ever enters the template.

**The storage account, registry and vault do not have to share a resource
group with each other or with the deployment.** `storageResourceGroupName`,
`registryResourceGroupName` and `keyVaultResourceGroupName` each default to
`resourceGroup().name` (the deployment's own RG), which is unchanged if all
three are co-located there. Set the ones that differ explicitly — the real
estate this project deploys into never had a single RG that held all three:
`speechrelayartifacts` and `speechrelayacr` live in RG
`speechrelay-artifacts`, while `kv-speechrelay-dev` lives in RG
`speechrelay-dev`, so a real deployment needs at least

```bash
    --parameters registryResourceGroupName=speechrelay-artifacts \
    keyVaultResourceGroupName=speechrelay-dev \
```

added to the example above (`storageResourceGroupName` too, if
`storageAccountName` isn't in the deployment's own RG either). The role
assignments each of these three needs are granted from a module deployed at
the resource's own RG (`deploy/azure/modules/*.bicep`) rather than inline,
because ARM does not allow a role assignment declared in one Bicep file to
target a resource that lives in a different resource group than the file's
own deployment scope.

Before production traffic, verify `lscpu` reports at least 16 distinct physical
cores for `Standard_F16als_v6` in the selected region, then rerun the network
benchmark on that exact SKU. The startup script selects one logical CPU from
each of 16 cores; it fails closed if topology cannot supply them. Remove an
instance from new admission first and wait for the LB's three-probe
withdrawal before replacement. Expect interrupted clients to open a new session
because live model state is intentionally not migrated. Validate this exact
sequence with an active WebSocket before production rollout; gateway draining
of the shared LB VIP cannot substitute for it.

## How the worker gets its credential, and how to rotate it (SR-092)

`cloud-init.yaml` sets `DICON_HOST=0.0.0.0` **and** delivers a credential, in
the same change. Neither is allowed without the other: `resolve_bind_host()`
refuses a non-loopback bind while no credential is configured, because
`_authorize()` is a complete no-op without one and the result would be an open,
unauthenticated transcription service on the peer subnet that
`ingressSourcePrefix` admits. Setting `DICON_HOST` alone was ticket **SR-020**
and is still never a side effect of another change.

Widening the bind is what ends the split brain this template used to ship with:
`main.bicep`'s load balancer probes `/ready` on **port 8000 at each VM's private
IP** and routes 8000 → 8000 to the same place, while the
`ApplicationHealthLinux` extension probes `/ready` over the VM's **own
loopback**. A loopback-only worker therefore looked healthy to VMSS and empty to
the load balancer. This change does **not** open the NSG, which still admits
8000 only from `ingressSourcePrefix`.

The path the value takes:

1. The secret lives in an **existing** RBAC-mode Key Vault
   (`keyVaultName`/`authSecretName`, created by hand — soft-delete reserves a
   deleted vault name for 90 days, so a template that owned the vault could not
   redeploy after any deletion).
2. `main.bicep` grants the VMSS identity **Key Vault Secrets User** scoped to
   `authSecretName` only, and substitutes the secret's **URL** — never its value — into
   `__AUTH_SECRET_URL__` in `customData`.
3. `start-dicon`'s `fetch_credential()` runs **inside** the existing 60 × 10 s
   retry loop, which is what absorbs identity/RBAC propagation on a fresh
   instance. It takes an IMDS token for `https://vault.azure.net`, passes the
   bearer to `curl` on **stdin** (`-H @-`, so it is never in argv), parses
   `.value` with `python3` on stdin, writes a temp file in `/etc/dicon` with the
   bash `printf` **builtin** (no `execve`, no argv), and renames it over
   `/etc/dicon/credential` — mode `0640 root:dicon`, group GID 2000. The script
   must never run under `set -x`.
4. `docker run` adds `--group-add 2000`, `-v /etc/dicon:/etc/dicon:ro` and
   `-e DICON_AUTH_HEADER_FILE=/etc/dicon/credential`. The **directory** is
   mounted, never the single file: a single-file bind mount is inode-bound, so
   the atomic rename above would leave the container reading the old inode
   forever. And `--group-add`, never `chown 1000`: the image runs as uid 1000
   and the Azure admin account is very likely uid 1000 too, so chowning would
   hand the credential to anyone with SSH.

So the value never reaches ARM deployment history, `docker inspect`,
`/proc/<pid>/environ`, the unit file, or any log line.

**The file holds one credential per line and every line is accepted.** That is
what lets a rotation cost zero 401s behind an L4 load balancer: add the new
value as a second line, roll one instance at a time waiting for `/ready` plus
the LB's 3 × 10 s re-add, move clients over, remove the old line, roll again.
Do it at low load — at the overload boundary a worker drops *every* session it
holds rather than shedding one (SR-090, #58), so draining one of two instances
can cascade. The full procedure is in `docs/DEPLOYMENT.md` §5.

**Two things this does not prove.** No smoke job has run this image as uid 1000
(job 2734 ran `--user 0`), so the container actually reading the file through
group 2000 is untested; and `cloud-init.yaml` has never run end to end on any
host. If instances reimage in a loop, a fetch is failing permanently: SSH a
fresh instance within the 15-minute `automaticRepairsPolicy` grace and read
`journalctl -u dicon-serve` for the `dicon.provisioning_failed` line, because
the repair deletes the instance and its journal.

This is **one credential for the whole fleet**, not one per worker. Issuance,
per-project scoping, hashed storage and revocation remain **SR-021**.

The systemd stop hook runs `/usr/local/sbin/drain-dicon`, which calls the
administrative drain endpoint over loopback, waits up to 47 seconds, and then
asks Docker to stop with a 50-second fallback grace. Normally the endpoint has
already cancelled deadline-expired sessions, so process shutdown is immediate;
the longer fallback covers a failed local drain call. Readiness falls before the
wait. **A credential is configured on every instance, so that local call must
carry it** — `/v1/admin/drain` requires it from every origin, loopback included,
because a same-host reverse proxy makes every peer address look like
`127.0.0.1`. `drain-dicon` therefore reads the first non-blank line of
`/etc/dicon/credential` — **bare values, not the `Authorization: <value>` header
form** — builds the header itself and hands it to `curl` on stdin with `-H @-`,
so the value stays out of argv. Any accepted line authorizes, so this stays
correct mid-rotation. It logs loudly to the journal when the drain call fails
instead of swallowing it. Getting this wrong fails *quietly*: the drain 401s and
every shutdown then cuts live sessions with no readiness withdrawal, which is
the one thing the hook exists to prevent. Never publish `/v1/admin/drain` through the public listener.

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


### N3 default migration (review branch, 2026-09-27)

The model bundle's `sortformer.nemo` must now contain released
`nvidia/Nemotron-3-Diarization` (checkpoint SHA-256
`867c53f552998f772e5b5e5c082962ae85ee7ca5669c2bc17d7f615133d4e96d`).
Retain the existing `se_dicon_int8/` bytes unchanged and regenerate bundle
`SHA256SUMS`. Setting a new default repository does not replace an already
mounted old `DICON_SORTFORMER_NEMO` file. An explicit old checkpoint remains
an override, not an N3 deployment. Verify ready-event model identity.
No image, bundle, or deployment was rolled out by this change.
