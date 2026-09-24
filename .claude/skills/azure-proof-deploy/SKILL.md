---
name: azure-proof-deploy
description: Use before creating, changing or deleting any billable Azure resource for SpeechRelay - deploy-and-delete proof discipline, quota arithmetic, subscription-ID leak prevention, and the ordering deadlocks that have bitten this project. Invoke before any az command that costs money or exposes anything.
---

# Azure proof deployments

The pattern this project uses: **deploy into a throwaway resource group, prove
one specific property, delete it the same day.** Precedents: `sr-deploy-proof`,
`sr-deploy-proof2`, `sr-tunnel-proof` — all created and deleted within a day.

## Ask first. Every time.

**Never create a billable resource or expose anything publicly without the
owner's explicit approval in this session.** Approval for one deployment is not
approval for the next. State what you will create, in which region, and the
estimated cost before asking.

`az vm deallocate` stops billing. **`az vm stop` does not.**

## Check quota before choosing a SKU

`Total Regional vCPUs` is the binding limit and counts **every** family, so a
1-vCPU burstable VM still consumes it. **A deallocated VM keeps holding its
quota.**

```bash
az vm list-usage --location <region> -o tsv \
  --query "[?name.value=='cores'].[currentValue,limit]"
```

Measured 2026-08-25: `centralindia` was 16/20 with a deallocated
`Standard_F16als_v6` holding all 16 — 4 vCPU free, not enough for a worker plus
an ingress VM. `southindia`, `eastus`, `westus2`, `westeurope` were all 0/20.
**Moving region is usually cheaper than freeing quota**; Key Vault, ACR and
storage are reachable cross-region for a few cents of egress.

## Never leak a subscription or tenant ID

Not in logs, output, commits, docs, or a file you will later `cat`. A background
script that writes unfiltered `az` output **will** leak one. Filter *inside* the
script:

```bash
SUB=$(az account show --query id -o tsv)
... | sed "s|$SUB|<SUB>|g"
```

Same rule for the HF token and the Cloudflare token in `.env`.

## Ordering deadlocks — both were found the hard way

1. **RBAC after the VMSS.** Role assignments deployed after the scale set, but
   the health probe needs the credential they unlock, so a first-run
   `az deployment group create` into an empty RG could never succeed. Fixed
   (`cff138f`) with a user-assigned identity plus an explicit `dependsOn`. Seed
   role-assignment GUIDs off the **identity**, never off the VMSS — a `vmss.*`
   reference reinstates the deadlock while every visible line looks fixed.
2. **Rolling upgrade at low capacity.** `instanceCount=1` with
   `maxUnhealthyInstancePercent: 50` means one unhealthy instance is 100%
   unhealthy, so no template update can ever roll out. Recovery required
   deleting the VMSS by hand.

## Check exit status — do not print success unconditionally

An NSG rule creation failed (priority must be ≥ 100) while the script printed
"created ok", and the test that followed proved nothing.

Other measured traps:

- Azure does **not** return `customData` from `az vmss show`. Ask the instance.
- `cloudflared --config` is a **global** flag and must precede the subcommand.
- The sandbox classifier blocks mutating `az vmss run-command invoke`. Change
  configuration through the deployment path instead; do not fight it.
- Azure internal Standard LB **does not hairpin** — a backend VM cannot reach
  the LB frontend and be routed back to itself.
- Never put a credential in an `az vmss run-command --scripts` body: that
  ships it to Azure's run-command service. Have the script read
  `/etc/dicon/credential` on the host instead.
- Update the scale-set model at capacity 0 (`instanceCount=0
  ingressInstanceCount=0`), then scale up deliberately, and back to 0 the
  moment the arm finishes. Measured 2026-09-05: fresh instances answered
  `/ready` 200 within 95 seconds.
- Images from `cuf` (2026-09-24) on log `session.completed`; older images log
  only `session.created` and `session.cancelled`, so there a missing
  completion line is not evidence that a session failed. Save the logs with
  `scripts/capture_worker_logs.sh` before scaling to 0.
- `~/.ssh/config` on the login node forces `IdentityFile ~/.ssh/cluster` for
  every host, so SSH to a throwaway Azure VM needs
  `-i ~/.ssh/id_ed25519 -o IdentitiesOnly=yes`.

## Report the result narrowly

A green `az deployment group create` is **not** evidence of a working fleet: ARM
returned `Succeeded` in 62 s on `sr-deploy-proof2`, before instance health was
waited on.

State exactly what the run proves and what it does not. A short clip, one
client and `instanceCount=1` support **no** capacity, RTF or accuracy claim —
say so in the same breath as the result, and never let the caveat drift away
from its number.

## Tear down, and verify the teardown

Delete the resource group the same day. Then confirm: RG gone, DNS records back
to their prior count, any tunnel deleted, Key Vault secrets removed, local
credential files removed.
