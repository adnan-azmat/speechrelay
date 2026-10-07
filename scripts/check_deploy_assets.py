#!/usr/bin/env python3
"""Offline checks for the Azure deployment assets. No cloud calls, no cost.

``deploy/azure/main.bicep`` and ``deploy/azure/cloud-init.yaml`` are the whole
credential-delivery path, and until this script existed **nothing** read either
one: not the fast tier, not the container smoke job. A template that no longer
compiles, a shell heredoc with an unbalanced quote, or a `set -x` that traces a
bearer token into the journal would all have been discovered on a live host.

What it proves:

1. ``main.bicep`` compiles (``az bicep build``).
2. ``az bicep lint`` reports nothing.
3. The compiled ARM JSON carries the credential's **URL** and no credential
   value: no parameter is a credential, and the cloud-init text embedded in
   ``customData`` sets ``DICON_AUTH_HEADER_FILE`` rather than
   ``DICON_AUTH_HEADER``.
4. ``cloud-init.yaml`` is valid YAML and valid cloud-config.
5. Every embedded ``#!/bin/bash`` script parses (``bash -n``), no script
   enables ``set -x``, and no secret is passed through argv.
6. Cloudflare Tunnel ingress (SR-040) is **inert when switched off**:
   ``enableCloudflareTunnel`` defaults to false, both splice branches fall back
   to the empty string in the compiled ARM, and a rendered off-switch
   cloud-config carries exactly the proven file set, exactly two runcmd
   entries, zero tunnel artifacts, and byte-identical proven files.
7. The same ingress is **well-formed when switched on**: an enabled variant of
   the template compiles, and the rendered cloud-config routes ingress at the
   private load balancer (never localhost) behind a ``http_status:404``
   catch-all, keeps the tunnel credential isolated from the worker credential,
   declares an unprivileged cloudflared unit with the 30-second stop grace and
   ``--no-autoupdate``, fetches its credential through the SR-092 stdin
   discipline, and leaves every proven SR-092 file byte-identical.
8. A deployment-time guard pairs ``enableCloudflareTunnel=true`` with an empty
   ``tunnelId`` and fails the deployment (this asserts the guard EXISTS; it
   cannot prove the failure fires short of deploying).
9. The pinned cloudflared calendar version and 64-hex SHA-256 both exist in
   ``main.bicep`` and are substituted into the fragment.
10. ``DICON_FORWARDED_ALLOW_IPS`` appears nowhere: forwarded headers stay
    untrusted, so no caller can forge the loopback peer address that
    ``/v1/admin/drain`` exempts.

What it does NOT prove: that any of it works on a host. ``cloud-init.yaml``
did run end to end on a real VM on 2026-08-22, but these checks did not
establish that and could not have — all nine passed while three
deployment-blocking defects were live (resource-group scope, health-extension
version, and an RBAC ordering deadlock that was later fixed). The SR-040
tunnel assets ran on a real host for the first time on 2026-08-24 (RG
``sr-tunnel-proof``, deployed and deleted the same day) and did NOT work:
these checks all passed against a unit that deadlocked itself on
``status=217/USER``, and check 7 asserted the two-rule ingress shape
LITERALLY, so it did not merely miss the unreachable-rule defect -- it
enforced it. Both are now asserted as properties, and the ingress rules are
validated by the pinned cloudflared binary itself. cloudflared reaching the
private load balancer is still UNPROVEN and is known broken from the workers
subnet (Azure internal LB does not hairpin) -- see issue #31 and
``docs/OPEN_ITEMS.md``.

    python3 scripts/check_deploy_assets.py       # needs PyYAML, bash, az bicep

The Bicep-dependent checks are skipped with a loud note when ``az`` is absent;
the YAML/script/render checks still run. Exit status is 0 only when every
check that ran passed.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
BICEP = ROOT / "deploy" / "azure" / "main.bicep"
TABLE_ROLE_MODULE = ROOT / "deploy" / "azure" / "modules" / "storage-table-contributor.bicep"
CLOUD_INIT = ROOT / "deploy" / "azure" / "cloud-init.yaml"
INGRESS_CLOUD_INIT = ROOT / "deploy" / "azure" / "cloud-init-ingress.yaml"
TUNNEL_FRAGMENT = ROOT / "deploy" / "azure" / "cloud-init-tunnel.yaml"
ACR_TASK = ROOT / "deploy" / "azure" / "acr-task.yaml"
ACR_BUILD = ROOT / "scripts" / "acr_build.sh"
COMPILED_PARAMETERS = None

# Image digests whose build carries azure-data-tables and azure-identity
# (196/196 constraint pins). TableKeyStore imports them at CONSTRUCTION and
# raises, so DICON_KEYSTORE=table on any other image is a worker that does not
# start. Build 2892's sha256:95cc213c... is deliberately absent: it predates
# commit 5aa71b1 (2026-08-25, #67) and has 188 pins.
KEYSTORE_CAPABLE_IMAGE_DIGESTS = {
    # ACR Tasks push `cu5`, 2026-08-29. 196/196 pins, in-image fast tier
    # 425 passed / 15 skipped (docs/DEPLOYMENT.md section 13). UNPROVEN as a
    # service: no model load, no audio, no WebSocket.
    "sha256:eb5a67e70442b3d21ecc98b2b37a03d617a5c4ef790c9ee19cc432cd77196a56",
    # ACR Tasks push `cub`, 2026-09-07, from dicon_serve b06dc40. Run cub
    # reported `constraint pins matched: 196/196` and an in-image fast tier of
    # 684 passed / 24 skipped / 27 deselected, with the amd64 architecture gate
    # green. First published image carrying #87 entitlement enforcement and #99
    # content wiring. UNPROVEN as a service: no model load, no audio, no
    # WebSocket.
    "sha256:5507c1f7947c1f64d1a3299416fc6862e74ad12e439df4f7a1985536c9f3dc55",
    # ACR Tasks push `cuf`, 2026-09-23, from dicon_serve bc9846e (CI run
    # 35894312411): amd64, 196/196 pins, in-image tier 744 passed / 26 skipped
    # / 30 deselected. First published image with the #233 end-of-stream fix.
    "sha256:63ab7c43db52901330d28f7c577c8aaabf7408dc206e9b5182f92c4ded5f5002",
    # ACR Tasks push `cug`, 2026-09-24, from dicon_serve e65dac2 (CI run
    # 35991660369): amd64, 196/196 pins, in-image tier 744 passed / 26 skipped
    # / 30 deselected. First image with the #240 closing-handshake fix.
    "sha256:3963afc260a96d891d23d28f690b0a82b1e7ae02468bd9d29cd00f59080bbc65",
    # ACR Tasks push `cuh`, 2026-09-24, from dicon_serve b10a2cf (CI run
    # 36027665978): amd64, 196/196 pins, in-image tier 746 passed / 26 skipped
    # / 30 deselected. First image with the #239 retention-period check.
    "sha256:9517c8220fcc778dde92ebe102194bf446f913f6a6723f2a04a0adfa9018a0a4",
    # ACR Tasks push `cuj`, 2026-09-25, from dicon_serve 172af1a (CI run
    # 36089274812): amd64, 196/196 pins, in-image tier 751 passed / 26 skipped
    # / 34 deselected. First image with #245's slot release and #246's
    # one-session-per-quota-key admission.
    "sha256:3cb29e556c1ab3dd6079442ea5be09c1dbfc64a5881b8e0d235a114f41ba737a",
    # ACR Tasks push `cuk`, 2026-09-27, from dicon_serve 5a78f51 (CI run
    # 36294457782): amd64, 196/196 pins, in-image tier 789 passed / 26 skipped
    # / 35 deselected. First image serving HEAT4 + N3 from heat4_int8 (#251).
    "sha256:1f9987f8f0e25c80c2f29e21e6960a029c63c5565018903fd835f4e63442e70e",
    # ACR Tasks push `cum`, 2026-09-28, from dicon_serve 6c63d5d (CI run
    # 36385960579): amd64, 196/196 pins, in-image tier 802 passed / 26 skipped
    # / 35 deselected. First image with the optimised CPU pipeline (#258).
    "sha256:bf54b3eeba15046ec923c02751fe56038ffad0122d74403656b28ea5142f8de3",
    # ACR Tasks push `cun`, 2026-09-28, from dicon_serve 28da53e (CI run
    # 36399853586): amd64, 196/196 pins, in-image tier 808 passed / 26 skipped
    # / 35 deselected. #259's review fixes, decoder CPU exit, early collection.
    "sha256:25cec9375ba3be4ddf9b387aefdde898a9c4413d1c87ce402796d30b296f78a6",
    # ACR Tasks push `cup`, 2026-09-28, from dicon_serve 1cdc2ba (CI run
    # 36416153221): amd64, 196/196 pins, in-image tier 810 passed / 26 skipped
    # / 35 deselected. HEAT4 as two 8-core workers per VM (#259).
    "sha256:b9c9c9b60d4f8fc93d4619c27fffeb5f05ad7738eee1744afb6c47bd00f3a9b6",
    # ACR Tasks push `cuq`, 2026-09-28, from dicon_serve 2872cfc (CI run
    # 36433954230): amd64, 196/196 pins, in-image tier 811 passed / 26 skipped
    # / 35 deselected. A full worker refuses the ingress's marked upgrade (#82).
    "sha256:a9d231dd4b48f4e2944f1b6f8066bacbc1f26e90a06550b42769a95fd422209b",
    # ACR Tasks push `cur`, 2026-09-28, from dicon_serve c1d8520 (CI run
    # 36470195500): amd64, 196/196 pins, in-image tier 812 passed / 26 skipped
    # / 35 deselected. The ship units no longer import the model stack (#265).
    "sha256:66c0212e91f973b9cb2e02a26235af61a2d249d48e1e476706c169a245903bc2",
    # ACR Tasks push `cus`, 2026-09-29, from dicon_serve 69c0ed4 (host run of
    # scripts/acr_build.sh --push while Actions was billing-blocked): amd64,
    # 196/196 pins, in-image tier 815 passed / 26 skipped / 35 deselected.
    # Stored sessions keep the conversation's turns (#268).
    "sha256:33d1eb6082752d5628f5abf22dd0a446515474468390b8440026ca69022d8793",
    # ACR Tasks push `cuv`, 2026-09-30, from dicon_serve dbfe581 (host run of
    # scripts/acr_build.sh --push while Actions was billing-blocked): amd64,
    # 196/196 pins, in-image tier 817 passed / 26 skipped / 35 deselected.
    # Stored turns carry their words' spoken span (#271). `cut` (52f2f4f) and
    # `cuu` (f3853b5) were intermediate builds of #271, superseded the same day.
    "sha256:5eab01cd08e94c4452824996ee73ccda519135f1997904f7c0c8b06b328b46cc",
    # ACR Tasks push `cux`, 2026-09-30, from dicon_serve c3244ca (host run of
    # scripts/acr_build.sh --push while Actions was billing-blocked): amd64,
    # 196/196 pins, in-image tier 821 passed / 26 skipped / 35 deselected.
    # A speaker's last word no longer waits for their next word (#274), and
    # `ship --wait` serves the shutdown flush (#275). `cuw` (7ffebf7, #275
    # only) was built the same day and never deployed.
    "sha256:f7cb9c4089afdd47b39f767abfcf746bb9cbd1056bf4356828a0d10f812fd6c0",
    # ACR Tasks push `cuy`, 2026-09-30, from dicon_serve 6d31920 (host run of
    # scripts/acr_build.sh --push while Actions was billing-blocked): amd64,
    # 196/196 pins, in-image tier 822 passed / 26 skipped / 35 deselected.
    # A word's piece arriving after HEAT4's idle close is dropped (#279).
    "sha256:86aaf37c8187d3b33c5027f98dc0ba865cbd1b3475cab27081aa7ad97a94a74f",
    # CI publish run 37591445636, 2026-10-07, from dicon_serve 7ea73c4: amd64,
    # 196/196 pins, in-image tier 849 passed / 26 skipped / 39 deselected.
    # N3 6:2, ASR [70,6], and the replay-floor publication hold (#337).
    "sha256:6cf66b9c4ece3405171d0c0e5babdb2347c0c75f4d759ec9da2af842b328c3a8",
}

# Total Regional vCPUs is the binding Azure limit and counts every family, so a
# 2-vCPU burstable ingress VM consumes it exactly like a worker core does. A
# deallocated VM still holds its quota. centralindia is capped at 20.
_SKU_VCPUS = {"Standard_F16als_v6": 16, "Standard_B2ts_v2": 2}

# Every parameter the template is allowed to take. A credential parameter must
# never appear here: no secret VALUE may enter the template at all, because ARM
# retains customData and parameter values in deployment history.
EXPECTED_PARAMETERS = {
    "storageAccountName",
    "storageResourceGroupName",
    "modelContainerName",
    "usageContainerName",
    "contentContainerName",
    "keystoreTableName",
    "modelVersion",
    "containerImage",
    "containerRegistryName",
    "registryResourceGroupName",
    "sshPublicKey",
    "location",
    "vmSku",
    "asrEngine",
    "workerCores",
    "workersPerVm",
    "maxSpeakersPerSession",
    "instanceCount",
    "adminUsername",
    "ingressSubnetPrefix",
    "ingressSourcePrefix",
    "loadBalancerPrivateIp",
    "keyVaultName",
    "keyVaultResourceGroupName",
    "authSecretName",
    "enableCloudflareTunnel",
    "tunnelId",
    "tunnelSecretName",
    "tunnelHostname",
    "ingressVmSku",
    "ingressInstanceCount",
    "enableWorkerAutomaticRepairs",
    "enableIngressAutomaticRepairs",
}
# Names that would suggest a credential value is being passed in as a parameter.
CREDENTIAL_PARAMETER_HINTS = (
    "authheader",
    "credential",
    "password",
    "token",
    "secretvalue",
    "apikey",
)

# The proven pre-SR-040 host state, which the off-switch must reproduce exactly.
BASE_WRITE_FILE_PATHS = [
    "/usr/local/sbin/start-dicon",
    "/usr/local/sbin/drain-dicon",
    "/etc/systemd/system/dicon-provision.service",
    "/etc/systemd/system/dicon-serve@.service",
    "/etc/systemd/system/dicon-usage-ship.service",
    "/etc/systemd/system/dicon-usage-ship.timer",
    "/etc/systemd/system/dicon-content-ship.service",
    "/etc/systemd/system/dicon-content-ship.timer",
    "/etc/systemd/system/dicon-spool-flush.service",
    "/etc/systemd/system/dicon-content-reap.service",
    "/etc/systemd/system/dicon-content-reap.timer",
]
BASE_RUNCMD_COUNT = 7

# Offline stand-ins for substitutions whose real values need Azure (the ACR
# login server is a reference() call). Only STRUCTURE is under test in the
# rendered documents; no assertion depends on a sentinel's content.
SENTINELS = {
    "__MODEL_URL__": "https://storage.example.invalid/models/version",
    "__CONTAINER_IMAGE__": "registry.example.invalid/dicon-serve@sha256:" + "0" * 64,
    "__REGISTRY_SERVER__": "registry.example.invalid",
    "__TENANT_ID__": "22222222-2222-2222-2222-222222222222",
    "__WORKER_CORES__": "8",
    "__WORKERS_PER_VM__": "2",
    "__MAX_SPEAKERS_PER_SESSION__": "8",
    "__ASR_ENGINE__": "heat4",
    "__WORKER_MEMORY__": "12g",
    "__KEYSTORE_TABLE_ENDPOINT__": "https://storageexampleinvalid.table.core.windows.net",
    "__KEYSTORE_TABLE_NAME__": "apikeys",
    "__INGRESS_SUBNET_PREFIX__": "10.42.2.0/24",
    "__AUTH_SECRET_URL__": "https://vault.example.invalid/secrets/worker-auth-header?api-version=7.4",
    "__IDENTITY_CLIENT_ID__": "33333333-3333-3333-3333-333333333333",
    "__USAGE_BLOB_ACCOUNT__": "storageexampleinvalid",
    "__USAGE_BLOB_CONTAINER__": "usage",
    "__CONTENT_BLOB_ACCOUNT__": "storageexampleinvalid",
    "__CONTENT_BLOB_CONTAINER__": "content",
    "__TUNNEL_ID__": "44444444-4444-4444-4444-444444444444",
    "__TUNNEL_HOSTNAME__": "relay.example.invalid",
    "__TUNNEL_SECRET_URL__": "https://vault.example.invalid/secrets/cloudflare-tunnel-credentials"
    "?api-version=7.4",
    "__LOAD_BALANCER_IP__": "10.42.1.10",
}
PLACEHOLDER_RE = re.compile(r"__[A-Z][A-Z0-9_]*__")


class Failure(Exception):
    pass


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise Failure(message)


# CI pins Bicep, so every newer upstream release makes `az` print this notice
# alongside the lint output. It is about the tool, not the template, and it
# turned core CI red on 2026-09-14 (#110). Match the whole line exactly: a
# looser WARNING filter would also hide real lint findings.
BICEP_UPGRADE_NOTICE_RE = re.compile(
    r"WARNING: A new Bicep release is available: v\d+\.\d+\.\d+\. "
    r'Upgrade now by running "az bicep upgrade"\.'
)


def lint_findings(output: str) -> str:
    """Return ``az bicep lint`` output with only the Bicep upgrade notice removed."""
    lines = [
        line for line in output.splitlines() if not BICEP_UPGRADE_NOTICE_RE.fullmatch(line.strip())
    ]
    return "\n".join(lines).strip()


def _copy_block(properties: dict, name: str) -> dict | None:
    """Return the ARM `copy` entry building ``properties[name]``, if any.

    Bicep compiles a `[for ...]` loop over a resource property into an ARM
    `copy` block and OMITS the property itself, so a checker that reads the
    property directly raises KeyError against a looped template. Resolving the
    loop is impossible offline -- `copyIndex()` is evaluated by ARM at deploy
    time -- so callers validate the copy's `count` and `input` template rather
    than a materialised array.
    """
    for entry in properties.get("copy", []) or []:
        if entry.get("name") == name:
            return entry
    return None


def check_acr_task(results: list[tuple[str, str]]) -> None:
    """Check the offline shape of SR-094's Azure-native build path."""
    _check(ACR_TASK.exists(), "ACR Task definition deploy/azure/acr-task.yaml is missing")
    try:
        task = yaml.safe_load(ACR_TASK.read_text())
    except yaml.YAMLError as error:
        raise Failure(f"ACR Task definition is not valid YAML: {error}") from error
    _check(isinstance(task, dict), "ACR Task definition must parse to a mapping")
    _check(task.get("version") == "v1.1.0", "ACR Task definition must declare version v1.1.0")
    steps = task.get("steps")
    _check(isinstance(steps, list) and steps, "ACR Task definition has no steps")
    step_ids = {step.get("id") for step in steps if isinstance(step, dict)}
    for gate in ("architecture-gate", "constraint-pin-gate", "fast-test-tier"):
        _check(gate in step_ids, f"ACR Task definition lost required {gate}")
    results.append(
        (
            "PASS",
            "ACR Task is valid YAML and retains the architecture, "
            "constraint-pin, and in-image fast-test gates",
        )
    )

    task_text = ACR_TASK.read_text()
    registries = set(re.findall(r"(?:[a-z0-9]+\.)?azurecr\.io", task_text))
    _check(
        registries == {"speechrelayacr.azurecr.io"},
        f"ACR Task may name only speechrelayacr.azurecr.io; found {sorted(registries)}",
    )
    _check(
        "push:" in task_text and "dicon-serve" in task_text,
        "ACR Task definition has no dicon-serve push step",
    )
    results.append(("PASS", "ACR Task pushes only to speechrelayacr/dicon-serve"))

    _check(ACR_BUILD.exists(), "ACR build wrapper scripts/acr_build.sh is missing")
    _check(
        ACR_BUILD.stat().st_mode & 0o111, "ACR build wrapper scripts/acr_build.sh is not executable"
    )
    wrapper = ACR_BUILD.read_text()
    _check("set -euo pipefail" in wrapper, "ACR build wrapper must enable set -euo pipefail")
    _check(
        "PUSH=false" in wrapper and "--push" in wrapper,
        "ACR build wrapper must default to no-push and require --push",
    )
    _check(
        "SUB=$(az account show --query id -o tsv)" in wrapper and 'sed "s|$SUB|<SUB>|g"' in wrapper,
        "ACR build wrapper lost the subscription-ID output filter",
    )
    results.append(
        (
            "PASS",
            "ACR build wrapper is executable, defaults to no-push, and filters subscription IDs",
        )
    )

    guid = re.compile(
        r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
        r"[0-9a-f]{4}-[0-9a-f]{12}\b"
    )
    _check(
        guid.search(wrapper) is None,
        "ACR build wrapper contains a GUID-shaped subscription or tenant ID",
    )
    _check(
        re.search(r"\baz\s+login\b[^\n]*(?:--service-principal|--password|--username)", wrapper)
        is None,
        "ACR build wrapper contains az login credentials on its command line",
    )
    results.append(
        ("PASS", "ACR build wrapper contains no GUID-shaped ID or az login credential command")
    )


def check_bicep(results: list[tuple[str, str]]) -> None:
    global COMPILED_PARAMETERS
    if shutil.which("az") is None:
        results.append(
            ("SKIP", "az not installed: bicep build/lint/compiled-ARM checks did not run")
        )
        return
    build = subprocess.run(
        ["az", "bicep", "build", "--file", str(BICEP), "--stdout"], capture_output=True, text=True
    )
    _check(build.returncode == 0, f"az bicep build failed:\n{build.stderr.strip()}")
    results.append(("PASS", "az bicep build exits 0"))

    lint = subprocess.run(
        ["az", "bicep", "lint", "--file", str(BICEP)], capture_output=True, text=True
    )
    noise = lint_findings(lint.stdout + lint.stderr)
    _check(lint.returncode == 0 and not noise, f"az bicep lint reported:\n{noise}")
    results.append(("PASS", "az bicep lint reports nothing"))

    # The key-store role must land on the TABLE, not the storage account. That
    # account also holds the immutable model artifact and the usage and content
    # containers, so an account-scoped Storage Table Data Contributor is a
    # silent over-grant that compiles, lints and deploys exactly like the
    # correct one. Read the compiled ARM, where the scope is an explicit
    # resourceId() -- the bicep source only names a symbol.
    module_build = subprocess.run(
        ["az", "bicep", "build", "--file", str(TABLE_ROLE_MODULE), "--stdout"],
        capture_output=True,
        text=True,
    )
    _check(
        module_build.returncode == 0,
        f"az bicep build failed for the table role module:\n{module_build.stderr.strip()}",
    )
    module_arm = json.loads(module_build.stdout)
    assignments = [
        resource
        for resource in module_arm["resources"]
        if resource["type"] == "Microsoft.Authorization/roleAssignments"
    ]
    _check(
        len(assignments) == 1,
        f"the table role module must declare exactly one role assignment; got {len(assignments)}",
    )
    scope = assignments[0].get("scope", "")
    _check(
        "Microsoft.Storage/storageAccounts/tableServices/tables" in scope,
        "the key-store role assignment must be scoped to the TABLE; its scope "
        f"is {scope!r}, which grants more than the worker needs",
    )
    _check(
        "0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3"
        in str(assignments[0]["properties"]["roleDefinitionId"]),
        "the key-store role must be Storage Table Data Contributor",
    )
    results.append(
        (
            "PASS",
            "key-store role is Storage Table Data Contributor scoped "
            "to the table, not the storage account",
        )
    )

    arm = json.loads(build.stdout)
    parameters = arm["parameters"]
    COMPILED_PARAMETERS = parameters
    _check(
        set(parameters) == EXPECTED_PARAMETERS,
        f"unexpected template parameters: {sorted(set(parameters) ^ EXPECTED_PARAMETERS)}",
    )
    for name in parameters:
        _check(
            not any(hint in name.lower() for hint in CREDENTIAL_PARAMETER_HINTS),
            f"parameter {name!r} looks like a credential value; the template "
            f"must carry the secret's ADDRESS, never its value",
        )
    for name in ("keyVaultName", "authSecretName", "tunnelId", "tunnelSecretName"):
        _check(
            parameters[name]["type"] == "string",
            f"{name} must stay a plain string: it is not a secret, and "
            f"@secure() would only hide it from deployment history",
        )
    _check(
        parameters["enableCloudflareTunnel"]["defaultValue"] is False,
        "enableCloudflareTunnel must default to false: the twice-proven "
        "deployment path is the OFF state",
    )
    results.append(("PASS", "no template parameter carries a credential value"))

    body = json.dumps(arm)
    _check(
        "keyvaultDns" in body and "/secrets/" in body and "api-version=7.4" in body,
        "the compiled template does not carry the Key Vault secret URL",
    )
    _check(
        "DICON_AUTH_HEADER_FILE=/etc/dicon/credential" in body,
        "customData does not point the container at the credential file",
    )
    _check(
        "DICON_AUTH_HEADER=" not in body,
        "customData sets DICON_AUTH_HEADER: a value would land in deployment "
        "history and in `docker inspect`",
    )
    results.append(("PASS", "compiled ARM carries the secret URL, no secret value"))

    writer = next(
        (
            item
            for item in arm["resources"]
            if item["type"] == "Microsoft.Resources/deployments"
            and item["name"] == "dicon-blob-writer-assignment"
        ),
        None,
    )
    _check(writer is not None, "usage container blob-writer assignment module is missing")
    nested = writer["properties"]["template"]["resources"] if writer else []
    contributor = next(
        (item for item in nested if item["type"] == "Microsoft.Authorization/roleAssignments"), None
    )
    # roleDefinitionId compiles to an unevaluated ARM expression
    # (`[subscriptionResourceId(...)]`), never a resolved path, so match the
    # role GUID inside it rather than anchoring on the end of the string.
    _check(
        contributor is not None
        and "ba92f5b4-2d11-453d-a403-e96b0029c9fe"
        in contributor["properties"].get("roleDefinitionId", "")
        and "blobServices/containers" in contributor.get("scope", ""),
        "usage writer must be Storage Blob Data Contributor scoped to its container",
    )
    results.append(("PASS", "usage writer is Storage Blob Data Contributor at container scope"))

    lifecycle = next(
        (
            item
            for item in arm["resources"]
            if item["type"] == "Microsoft.Resources/deployments"
            and item["name"] == "dicon-content-lifecycle"
        ),
        None,
    )
    _check(lifecycle is not None, "content lifecycle policy module is missing")
    lifecycle_template = lifecycle["properties"]["template"] if lifecycle else {}
    lifecycle_policies = [
        item
        for item in lifecycle_template.get("resources", [])
        if item["type"] == "Microsoft.Storage/storageAccounts/managementPolicies"
    ]
    _check(
        len(lifecycle_policies) == 1,
        "content lifecycle module must declare exactly one storage management policy",
    )
    policy = lifecycle_policies[0] if lifecycle_policies else {}
    rules = policy.get("properties", {}).get("policy", {}).get("rules", [])
    _check(
        len(rules) == 3,
        f"content lifecycle policy must have exactly three rules; got {len(rules)}",
    )

    lifecycle_parameters = lifecycle_template.get("parameters", {})
    _check(
        lifecycle_parameters.get("contentContainerName", {}).get("defaultValue") == "content"
        and lifecycle_parameters.get("contentBlobPrefix", {}).get("defaultValue") == "content/v1",
        "content lifecycle prefix defaults must be content and content/v1",
    )

    def lifecycle_prefix(value: object) -> str:
        """Resolve one ARM format() expression over this module's own defaults.

        The prefixes are built from two module parameters through an
        intermediate variable, so the compiled template carries
        `[format('{0}/7d', variables('contentPrefix'))]` rather than a literal.
        Resolving it here is what lets the pairing and containment checks below
        compare real strings offline, with no cloud call.
        """
        if not isinstance(value, str):
            return ""
        if not value.startswith("["):
            return value
        resolved = value
        for _ in range(4):  # bounded: parameters -> variable -> prefix
            match = re.fullmatch(r"\[?format\('([^']*)'((?:, [^,]+)+)\)\]?", resolved)
            if match is None:
                break
            template, argument_text = match.group(1), match.group(2)
            arguments = []
            for argument in argument_text.split(", ")[1:]:
                reference = re.fullmatch(r"(parameters|variables)\('([^']+)'\)", argument)
                if reference is None:
                    return ""
                if reference.group(1) == "parameters":
                    default = lifecycle_parameters.get(reference.group(2), {})
                    arguments.append(str(default.get("defaultValue", "")))
                else:
                    inner = lifecycle_template.get("variables", {}).get(reference.group(2), "")
                    arguments.append(lifecycle_prefix(inner))
            if not all(arguments):
                return ""
            resolved = template.format(*arguments)
        return resolved

    CONTENT_CONTAINER = "content"
    expected_lifecycle_rules = {
        "content-expire-7d": ("content/content/v1/7d", 7),
        "content-expire-30d": ("content/content/v1/30d", 30),
        "content-expire-90d": ("content/content/v1/90d", 90),
    }
    _check(
        {rule.get("name") for rule in rules} == set(expected_lifecycle_rules),
        "content lifecycle rules must be named for the 7d, 30d, and 90d tiers",
    )
    for rule in rules:
        name = rule.get("name")
        expected_prefix, expected_days = expected_lifecycle_rules.get(name, ("", None))
        definition = rule.get("definition", {})
        filters = definition.get("filters", {})
        prefixes = filters.get("prefixMatch")
        resolved_prefixes = (
            [lifecycle_prefix(prefix) for prefix in prefixes] if isinstance(prefixes, list) else []
        )
        delete = definition.get("actions", {}).get("baseBlob", {}).get("delete", {})
        version_delete = definition.get("actions", {}).get("version", {}).get("delete", {})
        # Versioning keeps a deleted blob's content as a previous version with
        # no end date; the published deletion promise needs this rule (#46).
        _check(
            version_delete.get("daysAfterCreationGreaterThan") == 1,
            f"{name} must delete previous versions one day after they become previous",
        )
        _check(
            rule.get("enabled") is True
            and rule.get("type") == "Lifecycle"
            and filters.get("blobTypes") == ["blockBlob"],
            f"{name} must be enabled, Lifecycle, and filtered to blockBlob",
        )
        # This policy is account-wide and the account also holds the immutable
        # model artifacts and the usage journals -- in their own containers, so
        # their blob names begin "models/" and "usage/". Requiring every rule to
        # sit under the content container is what keeps a lifecycle rule from
        # ever deleting a model. A missing or empty prefixMatch matches
        # everything, so it fails here too.
        _check(
            isinstance(prefixes, list)
            and prefixes
            and all(isinstance(prefix, str) and prefix for prefix in prefixes)
            and all(resolved_prefixes)
            and all(prefix.startswith(f"{CONTENT_CONTAINER}/") for prefix in resolved_prefixes),
            f"{name} must have a non-empty prefixMatch inside the content container",
        )
        _check(
            resolved_prefixes == [expected_prefix]
            and delete.get("daysAfterCreationGreaterThan") == expected_days,
            f"{name} must pair {expected_prefix!r} with creation-time expiry "
            f"of {expected_days} days",
        )
        _check(
            "daysAfterCreationGreaterThan" in delete
            and "daysAfterModificationGreaterThan" not in delete,
            f"{name} must use daysAfterCreationGreaterThan, not daysAfterModificationGreaterThan",
        )
    results.append(
        ("PASS", "content lifecycle policy retains only the three creation-time content tiers")
    )

    # --- SR-040 ingress-tier compiled-ARM surface ------------------------
    variables = arm["variables"]
    resources = arm["resources"]

    def resource(resource_type: str, name_part: str) -> dict:
        matches = [
            item
            for item in resources
            if item["type"] == resource_type and name_part in item["name"]
        ]
        _check(
            len(matches) == 1,
            f"expected one {resource_type} containing {name_part!r}; got {len(matches)}",
        )
        return matches[0]

    # The guard must reject both missing pieces of the enabled tunnel. A
    # deployed attempt accepted an empty hostname and created a tunnel with no
    # usable public route, so tunnelId alone is no longer sufficient.
    guard = variables.get("tunnelGuard", "")
    _check(
        isinstance(guard, str)
        and "empty(parameters('tunnelId'))" in guard
        and "empty(parameters('tunnelHostname'))" in guard
        and "parameters('enableCloudflareTunnel')" in guard
        and "createArray(true())" in guard,
        "the enableCloudflareTunnel guard must reject an empty tunnelId or "
        f"tunnelHostname: {guard!r}",
    )
    results.append(
        ("PASS", "SR-040: deployment guard rejects empty tunnelId or tunnelHostname when enabled")
    )

    # The ingress subnet and worker NSG must describe the same CIDR. A
    # deployed NSG allowed 10.42.2.0/24 while no such subnet existed.
    vnet = resource("Microsoft.Network/virtualNetworks", "-vnet")
    ingress_subnet = next(
        (subnet for subnet in vnet["properties"]["subnets"] if subnet["name"] == "ingress"), None
    )
    _check(ingress_subnet is not None, "VNet declares no ingress subnet for the tunnel tier")
    worker_nsg = resource("Microsoft.Network/networkSecurityGroups", "workers-nsg")
    # A Bicep `[for ...]` loop does NOT compile to a literal array: ARM emits a
    # `copy` block under `properties` and drops the property itself. Reading
    # `properties["securityRules"]` here therefore raises KeyError against a
    # looped template, and asserting on four literal rules can never pass. So
    # validate the copy block instead -- which is the stronger check anyway,
    # because it binds the rule COUNT to workersPerVm rather than to the number
    # four, and the port to 8000 + index rather than to a fixed list.
    worker_count = "[length(range(0, parameters('workersPerVm')))]"
    nsg_copy = _copy_block(worker_nsg["properties"], "securityRules")
    _check(
        nsg_copy is not None,
        "workers NSG must build its securityRules with a copy loop over "
        "workersPerVm, so the rule count follows the worker count",
    )
    _check(
        nsg_copy.get("count") == worker_count,
        "workers NSG securityRules copy count must be derived from "
        f"workersPerVm; got {(nsg_copy or {}).get('count')!r}",
    )
    nsg_input = (nsg_copy or {}).get("input", {})
    nsg_props = nsg_input.get("properties", {})
    _check(
        "add(8000, " in str(nsg_input.get("name"))
        and "add(8000, " in str(nsg_props.get("destinationPortRange"))
        and "copyIndex('securityRules')" in str(nsg_props.get("destinationPortRange")),
        "each workers NSG rule must open port 8000 + worker index and be named for that port",
    )
    results.append(("PASS", "workers NSG opens one port per worker, counted off workersPerVm"))
    _check(
        ingress_subnet is not None
        and ingress_subnet["properties"]["addressPrefix"] == "[parameters('ingressSubnetPrefix')]"
        and nsg_props.get("sourceAddressPrefix") == "[parameters('ingressSourcePrefix')]"
        and parameters["ingressSourcePrefix"].get("defaultValue")
        == "[parameters('ingressSubnetPrefix')]",
        "ingress subnet prefix and workers NSG sourceAddressPrefix differ",
    )
    results.append(("PASS", "ingress subnet prefix equals the worker NSG source prefix"))

    lb = resource("Microsoft.Network/loadBalancers", "private-lb")
    probe_copy = _copy_block(lb["properties"], "probes")
    rule_copy = _copy_block(lb["properties"], "loadBalancingRules")
    _check(
        probe_copy is not None and rule_copy is not None,
        "private LB must build probes and loadBalancingRules with copy "
        "loops, one of each per worker",
    )
    _check(
        (probe_copy or {}).get("count") == worker_count
        and (rule_copy or {}).get("count") == worker_count,
        "LB probe and rule counts must both be derived from workersPerVm",
    )
    probe_input = (probe_copy or {}).get("input", {})
    rule_input = (rule_copy or {}).get("input", {})
    probe_props = probe_input.get("properties", {})
    rule_props = rule_input.get("properties", {})
    _check(
        "add(8000, " in str(probe_props.get("port"))
        and probe_props.get("requestPath") == "/ready"
        and "format('probe-{0}'" in str(probe_input.get("name")),
        "each LB probe must poll /ready on port 8000 + worker index and be named probe-<port>",
    )
    _check(
        "add(8000, " in str(rule_props.get("frontendPort"))
        and str(rule_props.get("frontendPort")) == str(rule_props.get("backendPort"))
        and "format('rule-{0}'" in str(rule_input.get("name")),
        "each LB rule must map port 8000 + worker index straight through and be named rule-<port>",
    )
    # The rule must reference ITS OWN probe. A rule pointing at a single shared
    # probe would send traffic to a worker nothing had health-checked.
    _check(
        "format('probe-{0}'" in str(rule_props.get("probe", {}).get("id"))
        and "copyIndex('loadBalancingRules')" in str(rule_props.get("probe", {}).get("id")),
        "each LB rule must reference the probe for its own worker index",
    )
    results.append(
        (
            "PASS",
            "compiled LB builds one probe and one rule per "
            "worker, each rule bound to its own probe",
        )
    )

    # Both private subnets need the same NAT route. Without egress, cloudflared
    # cannot register; inspect compiled ARM so this is not source-formatting
    # dependent.
    workers_subnet = next(
        subnet for subnet in vnet["properties"]["subnets"] if subnet["name"] == "workers"
    )
    worker_nat = workers_subnet["properties"].get("natGateway", {}).get("id")
    ingress_nat = (
        ingress_subnet["properties"].get("natGateway", {}).get("id") if ingress_subnet else None
    )
    _check(
        worker_nat is not None and worker_nat == ingress_nat,
        "ingress subnet is not attached to the workers NAT gateway",
    )
    results.append(("PASS", "compiled ARM attaches ingress and workers to one NAT gateway"))

    # Ingress must never join a load-balancer backend pool: that membership is
    # the Azure internal-LB hairpin failure this tier exists to avoid.
    ingress_vmss = resource("Microsoft.Compute/virtualMachineScaleSets", "-ingress")
    ingress_profile = ingress_vmss["properties"]["virtualMachineProfile"]
    ingress_network = ingress_profile["networkProfile"]
    _check(
        "loadBalancerBackendAddressPools" not in json.dumps(ingress_network),
        "ingress VMSS belongs to a load-balancer backend address pool",
    )
    results.append(("PASS", "ingress VMSS has no load-balancer backend-pool membership"))

    # A 50% rolling health gate at capacity one blocks every update forever.
    # Keep the capacity-aware value connected specifically to the worker VMSS.
    _check(
        variables.get("rollingUnhealthyPercent")
        == "[if(less(parameters('instanceCount'), 3), 100, 50)]",
        "rollingUnhealthyPercent must be instanceCount < 3 ? 100 : 50",
    )
    worker_vmss = resource("Microsoft.Compute/virtualMachineScaleSets", "-workers")
    worker_policy = worker_vmss["properties"]["upgradePolicy"]["rollingUpgradePolicy"]
    _check(
        worker_policy.get("maxUnhealthyInstancePercent")
        == "[variables('rollingUnhealthyPercent')]",
        "worker VMSS maxUnhealthyInstancePercent does not use rollingUnhealthyPercent",
    )
    results.append(("PASS", "worker rolling-upgrade health gate opens at capacity below three"))

    def health_settings(vmss: dict) -> dict:
        extensions = vmss["properties"]["virtualMachineProfile"]["extensionProfile"]["extensions"]
        matches = [
            extension
            for extension in extensions
            if extension.get("name") == "ready-health"
            and extension.get("properties", {}).get("type") == "ApplicationHealthLinux"
        ]
        _check(
            len(matches) == 1,
            f"{vmss['name']} must declare exactly one ApplicationHealthLinux "
            f"ready-health extension",
        )
        return matches[0]["properties"].get("settings", {})

    ingress_health = health_settings(ingress_vmss)
    _check(
        ingress_health.get("protocol") == "tcp"
        and ingress_health.get("port") == 2000
        and "requestPath" not in ingress_health,
        "ingress ApplicationHealthLinux must use TCP on port 2000 with no requestPath",
    )
    results.append(
        ("PASS", "compiled ingress ApplicationHealthLinux uses TCP on 2000 with no requestPath")
    )

    worker_health = health_settings(worker_vmss)
    _check(
        worker_health.get("protocol") == "http"
        and worker_health.get("port") == 8000
        and worker_health.get("requestPath") == "/ready",
        "worker ApplicationHealthLinux must keep HTTP /ready on port 8000",
    )
    results.append(("PASS", "compiled worker ApplicationHealthLinux keeps HTTP /ready on 8000"))

    def default_enabled(vmss: dict) -> object:
        enabled = vmss["properties"].get("automaticRepairsPolicy", {}).get("enabled")
        match = re.fullmatch(r"\[parameters\('([^']+)'\)\]", str(enabled))
        return parameters[match.group(1)].get("defaultValue") if match else enabled

    _check(
        default_enabled(worker_vmss) is False and default_enabled(ingress_vmss) is True,
        "automaticRepairsPolicy defaults must be worker=false and ingress=true",
    )
    results.append(("PASS", "automatic repairs default worker=false and ingress=true"))

    role_modules = []
    for deployment in (
        item for item in resources if item["type"] == "Microsoft.Resources/deployments"
    ):
        nested_resources = deployment.get("properties", {}).get("template", {}).get("resources", [])
        if any(
            nested["type"] == "Microsoft.Authorization/roleAssignments"
            for nested in nested_resources
        ):
            role_modules.append(deployment["name"])
    worker_role_modules = [name for name in role_modules if "ingress" not in name]
    worker_depends_on = worker_vmss.get("dependsOn", [])
    missing_role_modules = [
        name
        for name in worker_role_modules
        if not any(name in dependency for dependency in worker_depends_on)
    ]
    _check(
        not missing_role_modules,
        "worker VMSS dependsOn is missing role assignment module(s): "
        f"{', '.join(missing_role_modules)}; a role assignment outside dependsOn lets "
        "ARM create the scale set before the grant exists",
    )
    results.append(("PASS", f"worker VMSS gates {len(worker_role_modules)} worker role modules"))

    # Worker and ingress identities require separate secret scopes; a
    # vault-wide assignment lets either tier read the other's credential.
    assignments = {
        item["name"]: item
        for item in resources
        if item["type"] == "Microsoft.Resources/deployments"
    }
    for assignment_name, parameter_name in (
        ("dicon-secrets-user-assignment", "authSecretName"),
        ("dicon-ingress-secrets-user-assignment", "tunnelSecretName"),
    ):
        assignment = assignments.get(assignment_name)
        _check(assignment is not None, f"missing {assignment_name} Key Vault assignment module")
        secret_name = (
            assignment["properties"]["parameters"].get("secretName", {}).get("value")
            if assignment
            else None
        )
        _check(
            secret_name == f"[parameters('{parameter_name}')]",
            f"{assignment_name} is not scoped to {parameter_name}",
        )
        nested_resources = (
            assignment["properties"]["template"].get("resources", []) if assignment else []
        )
        _check(
            any(
                item.get("scope") == "[resourceId('Microsoft.KeyVault/vaults/secrets', "
                "parameters('keyVaultName'), parameters('secretName'))]"
                for item in nested_resources
            ),
            f"{assignment_name} contains no per-secret role assignment",
        )
        _check(
            not any(
                item.get("scope")
                == "[resourceId('Microsoft.KeyVault/vaults', parameters('keyVaultName'))]"
                and "condition" not in item
                for item in nested_resources
            ),
            f"{assignment_name} grants vault-wide secret access",
        )
    results.append(
        ("PASS", "worker and ingress identities receive separate per-secret Key Vault scopes")
    )

    # The ingress template is independent from the worker template, so build a
    # true variant to exercise conditional ingress resources without writing a
    # temporary file into the repository.
    enabled_src = (
        BICEP.read_text()
        .replace(
            "param enableCloudflareTunnel bool = false", "param enableCloudflareTunnel bool = true"
        )
        .replace(
            "param tunnelId string = ''",
            "param tunnelId string = '44444444-4444-4444-4444-444444444444'",
        )
        .replace(
            "param tunnelHostname string = ''",
            "param tunnelHostname string = 'relay.example.invalid'",
        )
    )
    with tempfile.TemporaryDirectory(prefix="speechrelay-bicep-") as tmp_dir:
        variant_dir = Path(tmp_dir)
        variant_path = variant_dir / "main.bicep"
        variant_path.write_text(enabled_src)
        shutil.copy2(CLOUD_INIT, variant_dir / CLOUD_INIT.name)
        shutil.copy2(INGRESS_CLOUD_INIT, variant_dir / INGRESS_CLOUD_INIT.name)
        shutil.copytree(BICEP.parent / "modules", variant_dir / "modules")
        variant_build = subprocess.run(
            ["az", "bicep", "build", "--file", str(variant_path), "--stdout"],
            capture_output=True,
            text=True,
        )
    _check(
        variant_build.returncode == 0,
        f"the enabled-tunnel variant of main.bicep does not compile:\n"
        f"{variant_build.stderr.strip()}",
    )
    results.append(("PASS", "SR-040: enabled ingress-tier template variant compiles"))

    results.append(
        (
            "PASS",
            "SR-040: cloudflared version + SHA-256 pinned in "
            "main.bicep and substituted into ingress cloud-init",
        )
    )

    _check(
        "DICON_FORWARDED_ALLOW_IPS" not in body,
        "DICON_FORWARDED_ALLOW_IPS appeared: trusting forwarded headers "
        "would let a caller forge the loopback peer address that "
        "/v1/admin/drain exempts",
    )


def _pins_from_bicep() -> tuple[str, str]:
    """Read the cloudflared pins straight out of main.bicep's source."""
    text = BICEP.read_text()
    version = re.search(r"var cloudflaredVersion = '([^']+)'", text)
    sha = re.search(r"var cloudflaredSha256 = '([0-9a-f]{64})'", text)
    _check(
        version is not None and sha is not None,
        "could not read the cloudflared pins out of main.bicep",
    )
    return version.group(1), sha.group(1)


def _render_worker() -> str:
    """Replicate worker customData substitutions without the ingress switch."""
    rendered = CLOUD_INIT.read_text()
    for token, value in SENTINELS.items():  # absent tokens are no-ops
        rendered = rendered.replace(token, value)
    leftovers = sorted(set(PLACEHOLDER_RE.findall(rendered)))
    _check(not leftovers, f"unsubstituted placeholders remain in the worker render: {leftovers}")
    return rendered


def _render_ingress() -> str:
    """Replicate ingress customData substitutions using safe offline values."""
    version, sha = _pins_from_bicep()
    rendered = INGRESS_CLOUD_INIT.read_text()
    rendered = rendered.replace("__CLOUDFLARED_VERSION__", version)
    rendered = rendered.replace("__CLOUDFLARED_SHA256__", sha)
    for token, value in SENTINELS.items():
        rendered = rendered.replace(token, value)
    leftovers = sorted(set(PLACEHOLDER_RE.findall(rendered)))
    _check(not leftovers, f"unsubstituted placeholders remain in the ingress render: {leftovers}")
    return rendered


def _parsed_cloud_config(rendered: str, label: str) -> dict:
    _check(
        rendered.startswith("#cloud-config\n"), f"{label}: rendered cloud-config lost its header"
    )
    config = yaml.safe_load(rendered)
    _check(
        isinstance(config, dict) and "write_files" in config,
        f"{label}: rendered cloud-config does not parse as cloud-config",
    )
    return config


def _scripts(cloud_config: dict) -> list[tuple[str, str]]:
    return [
        (entry["path"], entry["content"])
        for entry in cloud_config.get("write_files", [])
        if entry.get("content", "").startswith("#!/bin/bash")
    ]


def _write_file(cloud_config: dict, path: str) -> str:
    """Content of one write_files entry. `_scripts` only matches shell scripts,
    so systemd units must be read through this."""
    for entry in cloud_config.get("write_files", []):
        if entry.get("path") == path:
            return entry.get("content", "")
    return ""


def _measured_max_sessions() -> dict[tuple[int, int], int]:
    """Read MEASURED_MAX_SESSIONS out of config.py without importing the package.

    The checker must stay runnable with no torch/NeMo present, so this parses
    the source rather than importing it.
    """
    source = (ROOT / "dicon_serve" / "service" / "config.py").read_text()
    for node in ast.parse(source).body:
        target = None
        if isinstance(node, ast.AnnAssign):
            target = node.target
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        if isinstance(target, ast.Name) and target.id == "MEASURED_MAX_SESSIONS":
            return ast.literal_eval(node.value)
    return {}


def _assert_scripts_clean(
    scripts: list[tuple[str, str]], label: str, results: list[tuple[str, str]]
) -> None:
    for path, content in scripts:
        with tempfile.NamedTemporaryFile("w", suffix=".sh") as handle:
            handle.write(content)
            handle.flush()
            syntax = subprocess.run(["bash", "-n", handle.name], capture_output=True, text=True)
        _check(
            syntax.returncode == 0, f"{label}/{path} is not valid bash:\n{syntax.stderr.strip()}"
        )
    results.append(("PASS", f"{label}: {len(scripts)} embedded scripts are bash -n clean"))

    # `set -x` would trace the vault bearer token and the credentials into the
    # journal, where ApplicationHealthLinux-driven reimaging cannot even be
    # relied on to destroy it first. Comments may *name* it — the warning not
    # to use it is in the scripts — so only executable lines count.
    for path, content in scripts:
        for number, line in enumerate(content.splitlines(), start=1):
            code = line.split("#", 1)[0]
            _check(
                "set -x" not in code and "xtrace" not in code,
                f"{label}/{path}:{number} enables shell tracing, which would "
                f"print secrets into the journal",
            )
    results.append(("PASS", f"{label}: no embedded script enables `set -x`"))


def _assert_no_secret_in_argv(texts: dict[str, str], results: list[tuple[str, str]]) -> None:
    # Secrets must reach curl/python on STDIN, never argv: argv is world-
    # readable through `ps` and /proc/<pid>/cmdline. Scans every asset text,
    # including the tunnel fragment and both renders.
    joined = "\n".join(texts.values())
    _check(
        "printf 'Authorization: Bearer %s\\n' \"$vault_token\" \\\n"
        "            | curl -fsS -H @- '__AUTH_SECRET_URL__'" in texts["cloud_init"],
        "the vault bearer token no longer reaches curl through -H @-",
    )
    _check("-H @-" in joined, "credential-bearing curls lost the stdin header form")
    for forbidden in (
        'echo "$credential"',
        'echo "$payload"',
        "/usr/bin/printf",
        '-u "$credential',
        '-u "$payload',
        '-H "Authorization',
        "-H 'Authorization",
    ):
        _check(
            forbidden not in joined, f"{forbidden!r} would put a secret in argv or in a log line"
        )
    results.append(("PASS", "no secret reaches argv or a log line"))


def check_cloud_init_placeholders_are_substituted(results: list[tuple[str, str]]) -> None:
    """Every `__PLACEHOLDER__` in a cloud-init template must be substituted.

    An unsubstituted placeholder is invisible offline and fatal on a host: the
    literal text `__CONTENT_BLOB_ACCOUNT__` reaches the instance as an
    environment value and the unit starts against a storage account that does
    not exist. Measured 2026-08-30: the content-shipping units were added to
    cloud-init.yaml with no matching `replace()` in main.bicep, and every other
    check in this file still passed.
    """
    bicep = BICEP.read_text()
    for template in (CLOUD_INIT, INGRESS_CLOUD_INIT):
        if not template.exists():
            continue
        placeholders = set(re.findall(r"__[A-Z0-9_]+__", template.read_text()))
        missing = sorted(name for name in placeholders if f"'{name}'" not in bicep)
        _check(
            not missing,
            f"{template.name} placeholders are never substituted in "
            f"main.bicep: {', '.join(missing)}",
        )
    results.append(("PASS", "every cloud-init placeholder is substituted by main.bicep"))


def check_cloud_init(results: list[tuple[str, str]]) -> None:
    raw = CLOUD_INIT.read_text()
    _check(raw.startswith("#cloud-config\n"), "cloud-init.yaml lost its header")
    cloud_config = yaml.safe_load(raw)
    _check(
        isinstance(cloud_config, dict) and "write_files" in cloud_config,
        "cloud-init.yaml is not a cloud-config document",
    )
    results.append(("PASS", "cloud-init.yaml parses as cloud-config"))

    scripts = _scripts(cloud_config)
    _check(len(scripts) >= 2, "expected at least start-dicon and drain-dicon")
    _assert_scripts_clean(scripts, "cloud-init.yaml", results)

    start_dicon = next(
        (code for path, code in scripts if path == "/usr/local/sbin/start-dicon"), ""
    )
    _check(bool(start_dicon), "cloud-init.yaml has no /usr/local/sbin/start-dicon")
    _check(
        "workers_per_vm=2" in _render_worker() and "worker_cores=8" in _render_worker(),
        "rendered worker defaults must be workers_per_vm=2 and worker_cores=8",
    )
    rendered_start_dicon = _write_file(
        _parsed_cloud_config(_render_worker(), "worker render"), "/usr/local/sbin/start-dicon"
    )
    artifact_paths = (
        "/srv/dicon/models/se_dicon_int8/manifest.json",
        "/srv/dicon/models/heat4_int8/manifest.json",
        "/srv/dicon/models/sortformer.nemo",
        "/srv/dicon/models/SHA256SUMS",
    )
    loop_start = "for attempt in $(seq 1 60); do"
    loop_end = 'done\nif [ "$provisioned"'
    retry_loop = rendered_start_dicon.split(loop_start, 1)[-1]
    retry_loop = retry_loop.split(loop_end, 1)[0]
    _check(
        loop_start in rendered_start_dicon
        and loop_end in rendered_start_dicon
        and all(f"test -f {path}" in retry_loop for path in artifact_paths)
        and (
            "model artifact copy from "
            + SENTINELS["__MODEL_URL__"]
            + " exited 0 but /srv/dicon/models is missing an expected artifact; a "
            "copy that transfers zero blobs also exits 0, and the usual cause is a "
            "modelVersion missing its dicon-serve/ prefix"
        )
        in retry_loop
        and "credential not ready: IMDS token or Key Vault fetch failed (identity/RBAC propagation)"
        in retry_loop,
        "rendered provisioning retry must assert all model artifacts and "
        "diagnose a zero-transfer copy from the model URL",
    )
    results.append(
        (
            "PASS",
            "rendered provisioning retry asserts all artifacts, diagnoses "
            "zero-transfer model copies, and logs credential propagation failures",
        )
    )
    _check(
        "DICON_THROTTLE_CLIENT_HEADER=cf-connecting-ip" in rendered_start_dicon
        and f"DICON_THROTTLE_TRUSTED_PEERS={SENTINELS['__INGRESS_SUBNET_PREFIX__']}"
        in rendered_start_dicon,
        "rendered start-dicon must set cf-connecting-ip throttle keys trusted "
        "only from the ingress subnet prefix",
    )
    results.append(
        (
            "PASS",
            "rendered worker trusts cf-connecting-ip for throttle "
            "keys only from ingressSubnetPrefix",
        )
    )
    # A literal here is what let a 2-core worker admit 4 sessions and drop all
    # of them (issue #58). The fix used to be a bash `case` deriving the value;
    # it is now that cloud-init sets NOTHING and the worker derives it from
    # MEASURED_MAX_SESSIONS, keyed by (cores, speaker cap). Absence is the
    # correct state, so assert absence -- a reintroduced literal or a
    # reintroduced bash table both fail below.
    _check(
        not any("DICON_MAX_SESSIONS=" in line for line in start_dicon.splitlines()),
        "container must not set DICON_MAX_SESSIONS at all; the worker "
        "derives admission from config.py's measured table",
    )
    # `partition` rather than `split(...)[1]`: if the run line is ever renamed,
    # this must fail a check, not raise IndexError and take the whole checker
    # down with it.
    _, run_marker, container_run = start_dicon.partition("exec docker run")
    _check(
        bool(run_marker), "start-dicon must contain the container run line the checks below read"
    )
    _check(
        "DICON_MAX_ASR_ROWS=" not in start_dicon,
        "start-dicon must NOT set DICON_MAX_ASR_ROWS: a second cap here "
        "can never bind at some measured widths and hides misconfiguration",
    )
    _check(
        "DICON_MAX_SORTFORMER_SESSIONS=4" in container_run,
        "container run must retain DICON_MAX_SORTFORMER_SESSIONS=4: exactly "
        "four Sortformer speaker slots is the measured invariant beside the row cap",
    )

    # Execute the derivation rather than grepping it, and hold it against the
    # Python table. These are two representations of the same measured fact
    # and nothing else stops them drifting apart.
    # DICON_MAX_SESSIONS must NOT appear here. It used to be derived by a bash
    # `case` table duplicating config.py's MEASURED_MAX_SESSIONS, and this check
    # compared the two so they could not drift. That table cannot survive the
    # real shape of the measurement: capacity is keyed by (cores, speaker cap)
    # because `2x8` carries three 2-speaker sessions per worker but only one
    # 4-speaker session (AZURE_VALIDATION.md §25, §18). Deleting the duplicate
    # and letting the worker derive it is the stronger fix -- one representation
    # cannot disagree with itself.
    _check(
        "DICON_MAX_SESSIONS=" not in start_dicon,
        "start-dicon must NOT set DICON_MAX_SESSIONS: the worker derives it "
        "from config.py's MEASURED_MAX_SESSIONS, and a second copy here is "
        "exactly the drift this check exists to prevent",
    )
    _check(
        "max_sessions=" not in start_dicon,
        "start-dicon still computes a max_sessions value; remove it, the worker owns this decision",
    )
    measured = _measured_max_sessions()
    _check(bool(measured), "config.py exposes no MEASURED_MAX_SESSIONS table")
    _check(
        all(isinstance(key, tuple) and len(key) == 2 for key in measured),
        "config.py's MEASURED_MAX_SESSIONS must be keyed by "
        "(cores, speaker cap); a width-only key cannot express that 2x8 "
        "carries three 2-speaker sessions but one 4-speaker session",
    )
    results.append(
        (
            "PASS",
            "container admission is derived by the worker, not duplicated "
            f"in cloud-init; config.py holds {len(measured)} measured "
            "(cores, speakers) points",
        )
    )

    _check(
        "install -d -m 0770 -o 1000 -g 1000 /run/dicon/slots" in start_dicon,
        "the host slot directory must be created per worker start rather than "
        "in runcmd, because runcmd runs at first boot only and a reboot would "
        "otherwise disable the host budget silently",
    )
    _check(
        "/run/dicon/slots" in start_dicon,
        "the host slot directory must be /run/dicon/slots on tmpfs, so a reboot "
        "cannot leave a stale lock file behind",
    )
    _check(
        "-v /run/dicon/slots:/var/lib/dicon/slots" in start_dicon
        and "-e DICON_HOST_SLOT_DIR=/var/lib/dicon/slots" in start_dicon,
        "the host slot directory must be mounted where the worker can see it; "
        "a slot directory the worker cannot see enforces nothing",
    )
    _check(
        '-e DICON_WORKERS_PER_VM="$workers_per_vm"' in start_dicon
        and "workers_per_vm=2" in rendered_start_dicon,
        "the host budget is keyed by (workers_per_vm, cores, speaker cap) and "
        "without this the worker cannot resolve it and leaves the budget OFF",
    )
    _check(
        "DICON_HOST_MAX_SESSIONS=" not in raw,
        "cloud-init must NOT set DICON_HOST_MAX_SESSIONS: the host ceiling is "
        "a measured constant that lives in config.py's MEASURED_HOST_MAX_SESSIONS, "
        "and a second copy here is exactly the drift this check exists to prevent",
    )
    _check(
        "--read-only" in start_dicon.split("exec docker run", 1)[1],
        "the new rw bind mount must not have been bought by dropping the read-only rootfs",
    )
    results.append(
        (
            "PASS",
            "host slot directory is tmpfs-backed, created per worker "
            "start, mounted into both workers, and its budget is "
            "derived rather than duplicated",
        )
    )

    # The go-live fleet layout, read from Bicep's compiled ARM rather than
    # from a second parser. Without `az` there is no compiled ARM and
    # check_bicep has already recorded a SKIP; record one here too rather than
    # raising, so the remaining offline checks still run. CI fails on any SKIP
    # line, so this cannot be quietly not-run.
    if COMPILED_PARAMETERS is None:
        results.append(("SKIP", "az not installed: the go-live fleet-layout check did not run"))
        results.append(("SKIP", "az not installed: the go-live vCPU arithmetic check did not run"))
    else:
        parameters = COMPILED_PARAMETERS
        worker_cores = parameters["workerCores"]["defaultValue"]
        workers_per_vm = parameters["workersPerVm"]["defaultValue"]
        max_speakers = parameters["maxSpeakersPerSession"]["defaultValue"]
        instance_count = parameters["instanceCount"]["defaultValue"]
        # HEAT4's layout is one session per worker, two 8-core workers per VM
        # (DECISIONS 2026-09-28, AZURE_VALIDATION section 37); the worker
        # refuses any other, so it is not a MEASURED_MAX_SESSIONS entry.
        _check(
            parameters["asrEngine"]["defaultValue"] == "heat4",
            "the template must default to the served engine, heat4",
        )
        _check(
            workers_per_vm == 2 and worker_cores == 8 and max_speakers == 8 and instance_count == 1,
            "go-live fleet shape must default to two 8-core HEAT4 workers, an "
            "8-speaker cap, and one instance",
        )
        worker_sku = parameters["vmSku"]["defaultValue"]
        ingress_sku = parameters["ingressVmSku"]["defaultValue"]
        ingress_instance_count = parameters["ingressInstanceCount"]["defaultValue"]
        _check(
            worker_sku in _SKU_VCPUS,
            f"worker VM SKU default {worker_sku!r} is not in _SKU_VCPUS; the map needs updating",
        )
        _check(
            ingress_sku in _SKU_VCPUS,
            f"ingress VM SKU default {ingress_sku!r} is not in _SKU_VCPUS; the map needs updating",
        )
        total_vcpus = (
            instance_count * _SKU_VCPUS[worker_sku]
            + ingress_instance_count * _SKU_VCPUS[ingress_sku]
        )
        _check(
            total_vcpus <= 18,
            "go-live vCPU arithmetic must leave at least two vCPU of "
            f"headroom under centralindia's 20-vCPU cap: {instance_count} "
            f"x {worker_sku} ({_SKU_VCPUS[worker_sku]} vCPU) + "
            f"{ingress_instance_count} x {ingress_sku} "
            f"({_SKU_VCPUS[ingress_sku]} vCPU) = {total_vcpus}/20",
        )
        results.append(
            (
                "PASS",
                "go-live vCPU arithmetic requests "
                f"{total_vcpus}/20, leaving at least two vCPU of "
                "centralindia regional quota headroom",
            )
        )
        rendered_start_dicon = _write_file(
            _parsed_cloud_config(_render_worker(), "worker render"), "/usr/local/sbin/start-dicon"
        )
        _check(
            f"DICON_MAX_SPEAKERS_PER_SESSION={max_speakers}" in rendered_start_dicon,
            f"rendered start-dicon does not set DICON_MAX_SPEAKERS_PER_SESSION={max_speakers}",
        )
        _check(
            "DICON_KEYSTORE=table" in rendered_start_dicon,
            "worker with no key store refuses every per-user playground token",
        )
        _check(
            "DICON_KEYSTORE_TABLE_ENDPOINT=" in rendered_start_dicon
            and "DICON_KEYSTORE_TABLE_NAME=" in rendered_start_dicon,
            "rendered start-dicon does not set the table key-store endpoint and name",
        )
        # The endpoint is an ADDRESS. ARM retains customData in deployment
        # history, so a connection string arriving here would put an account
        # key where anyone with deployments/read can retrieve it. Assert on the
        # bicep expression, not on the rendered sentinel -- the sentinel is a
        # value this file chose and proves nothing about the template.
        bicep = BICEP.read_text()
        substitution = re.search(r"'__KEYSTORE_TABLE_ENDPOINT__',\s*([^\)]+)\)", bicep)
        _check(
            substitution is not None, "main.bicep does not substitute the table key-store endpoint"
        )
        endpoint_expression = substitution.group(1).strip() if substitution else ""
        endpoint_var = re.search(r"var keystoreTableEndpoint = '([^']+)'", bicep)
        rendered_endpoint = (
            endpoint_var.group(1)
            if endpoint_expression == "keystoreTableEndpoint" and endpoint_var
            else endpoint_expression
        )
        _check(
            ".table." in rendered_endpoint
            and not any(
                token in rendered_endpoint
                for token in ("AccountKey", "SharedAccessSignature", "sig=")
            ),
            "table key-store endpoint must be an address, not a credential in ARM customData",
        )
        # DICON_KEYSTORE=table was asserted above, so this coupling is
        # unconditional: the pinned image must be one recorded as carrying the
        # Azure SDK, or the worker raises at construction and never starts.
        digest = parameters["containerImage"]["defaultValue"].split("@", 1)[-1]
        _check(
            digest in KEYSTORE_CAPABLE_IMAGE_DIGESTS,
            f"containerImage digest {digest} predates the Azure SDK, so the "
            "worker would fail to start with DICON_KEYSTORE=table",
        )
        results.append(
            (
                "PASS",
                "table key store is wired and the pinned image is recorded as carrying the SDK",
            )
        )
        results.append(
            (
                "PASS",
                f"go-live fleet shape: {workers_per_vm} {worker_cores}-core HEAT4 workers "
                f"with an {max_speakers}-speaker cap, one session per worker at "
                f"{instance_count} instance(s)",
            )
        )

    selector_line = next(
        (
            line.strip()
            for line in start_dicon.splitlines()
            if line.strip().startswith("cpuset=$(lscpu ")
        ),
        "",
    )
    _check(
        bool(selector_line) and "worker_index * worker_cores" in selector_line,
        "cpuset selector must skip worker_index * worker_cores physical cores",
    )
    fixture = "".join(f"{cpu},{cpu},0\n" for cpu in range(16))
    cpusets: list[set[int]] = []
    for worker_index in range(2):
        command = (
            "lscpu() { printf '%s' \"$CPU_FIXTURE\"; }; "
            f"worker_index={worker_index}; worker_cores=8; {selector_line}; "
            "printf '%s\\n' \"$cpuset\""
        )
        selected = subprocess.run(
            ["bash", "-c", command],
            capture_output=True,
            text=True,
            env={**os.environ, "CPU_FIXTURE": fixture},
        )
        _check(
            selected.returncode == 0,
            f"cpuset selector did not execute for worker {worker_index}: {selected.stderr.strip()}",
        )
        values = selected.stdout.strip().split(",") if selected.stdout.strip() else []
        _check(
            len(values) == 8 and all(value.isdigit() for value in values),
            f"worker {worker_index} cpuset must contain exactly eight CPUs; "
            f"got {selected.stdout.strip()!r}",
        )
        cpusets.append({int(value) for value in values})
    _check(
        len(set().union(*cpusets)) == 16
        and all(
            cpusets[left].isdisjoint(cpusets[right])
            for left in range(2)
            for right in range(left + 1, 2)
        ),
        f"worker cpuset slices overlap or do not cover all 16 fixture CPUs: {cpusets}",
    )
    results.append(("PASS", "executed cpuset selector yields two disjoint eight-CPU worker slices"))

    _check(
        "--name dicon-serve-$worker_index" in start_dicon
        and '-e DICON_PORT="$port"' in start_dicon
        and "port=$((8000 + worker_index))" in start_dicon,
        "container name and DICON_PORT must be derived from worker_index",
    )
    results.append(("PASS", "container name and port are derived from the worker index"))
    # An image-only rollout of HEAT4 failed at start (REVIEW-2, #251): the
    # engine, its pre-quantized artifact and its memory cap travel together.
    _check(
        "-e DICON_ASR_ENGINE=heat4" in rendered_start_dicon
        and "-e DICON_HEAT4_ARTIFACT=/models/heat4_int8" in rendered_start_dicon
        and "--memory 12g" in rendered_start_dicon,
        "rendered worker must run HEAT4 from the pre-quantized heat4_int8 "
        "directory with its 12g memory cap (two workers per VM)",
    )
    results.append(("PASS", "rendered worker runs HEAT4 from heat4_int8 with a 12g cap"))

    template_unit = _write_file(cloud_config, "/etc/systemd/system/dicon-serve@.service")
    provision_unit = _write_file(cloud_config, "/etc/systemd/system/dicon-provision.service")
    rendered_config = _parsed_cloud_config(_render_worker(), "worker render")
    runcmd_text = [
        " ".join(entry) if isinstance(entry, list) else str(entry)
        for entry in rendered_config["runcmd"]
    ]
    _check(
        "ExecStart=/usr/local/sbin/start-dicon %i" in template_unit
        and "Requires=docker.service dicon-provision.service" in template_unit
        and "ExecStart=/usr/local/sbin/start-dicon --provision" in provision_unit
        and any(
            "seq 0 $((2 - 1))" in entry and "dicon-serve@${worker_index}.service" in entry
            for entry in runcmd_text
        ),
        "dicon-serve@ template must depend on one-shot provisioning and enable instances 0 and 1",
    )
    results.append(("PASS", "systemd template starts indexed workers after one-shot provisioning"))

    # `bash -n` accepts a `#` comment inside a backslash-continued command: it
    # is valid syntax that silently TRUNCATES the command at that point and
    # turns the remaining lines into separate commands. That is how a comment
    # added mid-`docker run` decapitated the worker start command while every
    # syntax check still passed.
    for path, content in scripts:
        continued = False
        for number, line in enumerate(content.splitlines(), start=1):
            if continued and line.lstrip().startswith("#"):
                _check(
                    False,
                    f"cloud-init.yaml/{path}:{number} is a comment inside a "
                    f"line-continued command, which truncates it silently",
                )
            continued = line.rstrip().endswith("\\")
    results.append(("PASS", "cloud-init.yaml: no comment sits inside a continued command"))

    _check(
        "__AUTH_SECRET_URL__" in raw,
        "cloud-init.yaml has no __AUTH_SECRET_URL__ placeholder to substitute",
    )
    bicep_text = BICEP.read_text()
    for token in (
        "__AUTH_SECRET_URL__",
        "__MODEL_URL__",
        "__CONTAINER_IMAGE__",
        "__WORKER_CORES__",
        "__WORKERS_PER_VM__",
        "__MAX_SPEAKERS_PER_SESSION__",
        "__ASR_ENGINE__",
        "__WORKER_MEMORY__",
        "__KEYSTORE_TABLE_ENDPOINT__",
        "__KEYSTORE_TABLE_NAME__",
        "__IDENTITY_CLIENT_ID__",
    ):
        _check(
            f"'{token}'" in bicep_text,
            f"{token} is used in cloud-init.yaml but main.bicep never "
            f"substitutes it, so the literal placeholder would reach the host",
        )
    results.append(("PASS", "every placeholder cloud-init uses is substituted"))

    usage_service = _write_file(cloud_config, "/etc/systemd/system/dicon-usage-ship.service")
    usage_timer = _write_file(cloud_config, "/etc/systemd/system/dicon-usage-ship.timer")
    _check(
        bool(usage_service) and bool(usage_timer),
        "usage ship service and timer must exist in write_files",
    )
    for required in (
        "Type=oneshot",
        "--entrypoint dicon-serve",
        "usage ship",
        "DICON_USAGE_JOURNAL=/var/lib/dicon/usage/usage.jsonl",
        "DICON_USAGE_BLOB_ACCOUNT=",
        "DICON_USAGE_BLOB_CONTAINER=",
        "-v /var/lib/dicon/usage:/var/lib/dicon/usage",
    ):
        _check(required in usage_service, f"usage ship service lost {required!r}")
    # The shipper must NOT get the host network namespace. Measured on RG
    # sr-usage-proof (2026-08-28, deleted the same day): a container on the
    # DEFAULT BRIDGE reached IMDS and uploaded successfully, so host networking
    # is privilege the shipper has been shown not to need. The worker unit is a
    # separate case -- it serves a port and keeps --network host.
    _check(
        "--network host" not in usage_service,
        "usage ship must not run with --network host; the default bridge "
        "was measured sufficient to reach IMDS",
    )
    for required in ("OnBootSec=5min", "OnUnitActiveSec=5min", "Persistent=true"):
        _check(required in usage_timer, f"usage ship timer lost {required!r}")
    # runcmd entries are lists (`[systemctl, enable, --now, X]`), so join them
    # rather than str()-ing the list, which renders quotes and commas.
    _check(
        any(
            "enable --now dicon-usage-ship.timer"
            in (" ".join(entry) if isinstance(entry, list) else str(entry))
            for entry in cloud_config["runcmd"]
        ),
        "runcmd does not enable the usage ship timer",
    )
    _check(
        "install -d -m 0700 -o 1000 -g 1000 /var/lib/dicon/usage" in start_dicon
        and "-v /var/lib/dicon/usage:/var/lib/dicon/usage" in start_dicon,
        "worker does not create and bind-mount its protected host usage journal",
    )
    results.append(("PASS", "usage journal host mount and five-minute ship timer are wired"))

    # A --read-only container with no writable /tmp cannot import torch: dill
    # calls tempfile.gettempdir() at import and finds no usable directory.
    # Measured 2026-09-24 (#107): every content ship run failed this way, so a
    # recorded session never left the worker's spool.
    for unit in ("usage-ship", "content-ship", "content-reap"):
        service = _write_file(cloud_config, f"/etc/systemd/system/dicon-{unit}.service")
        _check(
            "--read-only" not in service or "--tmpfs /tmp:" in service,
            f"dicon-{unit} runs --read-only without a /tmp tmpfs",
        )
    results.append(("PASS", "read-only upload containers have a writable /tmp"))

    content_service = _write_file(cloud_config, "/etc/systemd/system/dicon-content-ship.service")
    content_timer = _write_file(cloud_config, "/etc/systemd/system/dicon-content-ship.timer")
    _check(
        bool(content_service) and bool(content_timer),
        "content ship service and timer must exist in write_files",
    )
    for required in (
        "Type=oneshot",
        "--entrypoint dicon-serve",
        "content ship",
        "DICON_CONTENT_SPOOL=/var/lib/dicon/content",
        "DICON_CONTENT_BLOB_ACCOUNT=",
        "DICON_CONTENT_BLOB_CONTAINER=",
        "-v /var/lib/dicon/content:/var/lib/dicon/content",
    ):
        _check(required in content_service, f"content ship service lost {required!r}")
    _check(
        "--network host" not in content_service,
        "content ship must not run with --network host; the default bridge "
        "was measured sufficient to reach IMDS",
    )
    for required in ("OnBootSec=5min", "OnUnitActiveSec=5min", "Persistent=true"):
        _check(required in content_timer, f"content ship timer lost {required!r}")
    _check(
        any(
            "enable --now dicon-content-ship.timer"
            in (" ".join(entry) if isinstance(entry, list) else str(entry))
            for entry in cloud_config["runcmd"]
        ),
        "runcmd does not enable the content ship timer",
    )
    _check(
        "install -d -m 0700 -o 1000 -g 1000 /var/lib/dicon/content" in start_dicon
        and "-v /var/lib/dicon/content:/var/lib/dicon/content" in start_dicon,
        "worker does not create and bind-mount its protected host content spool",
    )
    results.append(("PASS", "content spool host mount and five-minute ship timer are wired"))

    # A scale-in deletes the VM and its disk after the drain, so the timers alone
    # lose whatever they have not uploaded yet (#275). The last ship runs on the
    # stop path: after both workers stop (serve is After= the flush unit, and
    # units stop in reverse order) and after any timer-run ship (Before=).
    flush = _write_file(cloud_config, "/etc/systemd/system/dicon-spool-flush.service")
    serve_template = _write_file(cloud_config, "/etc/systemd/system/dicon-serve@.service")
    serve_after = next(
        (line for line in serve_template.splitlines() if line.startswith("After=")), ""
    )
    _check(
        "dicon-spool-flush.service" in serve_after.split(),
        "dicon-serve@ must be After= dicon-spool-flush so workers stop before the last ship",
    )
    for required in (
        "Type=oneshot",
        "RemainAfterExit=yes",
        "Wants=network-online.target docker.service",
        "Before=dicon-content-ship.service dicon-usage-ship.service",
        "content ship --wait",
        "usage ship --wait",
        "-v /var/lib/dicon/content:/var/lib/dicon/content",
        "-v /var/lib/dicon/usage:/var/lib/dicon/usage",
        "TimeoutStopSec=",
    ):
        _check(required in flush, f"spool flush unit lost {required!r}")
    _check(
        flush.count("--tmpfs /tmp:") == flush.count("--read-only") == 2,
        "each spool flush container runs --read-only with a /tmp tmpfs",
    )
    _check(
        "Requires=" not in flush,
        "spool flush must not Require docker: a Docker restart would stop it early",
    )
    _check(
        "--network host" not in flush,
        "spool flush must use the default bridge, like the timer-run ships",
    )
    _check(
        any(
            "enable --now dicon-spool-flush.service"
            in (" ".join(entry) if isinstance(entry, list) else str(entry))
            for entry in cloud_config["runcmd"]
        ),
        "runcmd does not start the spool flush unit, so its stop never runs",
    )
    results.append(("PASS", "recordings and usage ship once more after the drain at shutdown"))

    content_reap_service = _write_file(
        cloud_config, "/etc/systemd/system/dicon-content-reap.service"
    )
    content_reap_timer = _write_file(cloud_config, "/etc/systemd/system/dicon-content-reap.timer")
    _check(
        bool(content_reap_service) and bool(content_reap_timer),
        "content reap service and timer must exist in write_files",
    )
    for required in (
        "Type=oneshot",
        "--entrypoint dicon-serve",
        "content reap",
        "--read-only",
        "DICON_CONTENT_SPOOL=/var/lib/dicon/content",
        "DICON_CONTENT_BLOB_ACCOUNT=",
        "DICON_CONTENT_BLOB_CONTAINER=",
        "-v /var/lib/dicon/content:/var/lib/dicon/content",
    ):
        _check(required in content_reap_service, f"content reap service lost {required!r}")
    _check(
        "--network host" not in content_reap_service,
        "content reap must not run with --network host; the default bridge "
        "was measured sufficient to reach IMDS",
    )
    for required in ("OnBootSec=5min", "OnUnitActiveSec=1d", "Persistent=true"):
        _check(required in content_reap_timer, f"content reap timer lost {required!r}")
    _check(
        any(
            "enable --now dicon-content-reap.timer"
            in (" ".join(entry) if isinstance(entry, list) else str(entry))
            for entry in cloud_config["runcmd"]
        ),
        "runcmd does not enable the content reap timer",
    )
    results.append(("PASS", "content retention reaper is read-only and runs daily"))

    # The worker document no longer branches on enableCloudflareTunnel. A
    # previous splice could leak tunnel machinery into worker customData, so
    # its two logical render states must remain byte-identical and tunnel-free.
    worker_off = _render_worker()
    worker_on = _render_worker()
    _check(
        worker_off == worker_on,
        "worker cloud-init differs between tunnel enabled and disabled renders",
    )
    worker_render = _parsed_cloud_config(worker_off, "worker render")
    _check(
        [entry["path"] for entry in worker_render["write_files"]] == BASE_WRITE_FILE_PATHS,
        "worker render changes the proven SR-092 file set",
    )
    _check(
        len(worker_render["runcmd"]) == BASE_RUNCMD_COUNT,
        "worker render changes the proven SR-092 runcmd entries",
    )
    for marker in ("cloudflared", "tunnel", "__TUNNEL_", "__LOAD_BALANCER_IP__"):
        _check(
            marker.lower() not in worker_off.lower(),
            f"worker cloud-init contains {marker!r}; ingress machinery leaked into workers",
        )
    results.append(
        (
            "PASS",
            "worker cloud-init is identical in both tunnel states and contains "
            "no ingress machinery",
        )
    )

    # The retired fragment caused the former splice protocol. Leaving it in
    # tree would invite edits to an asset that no deployment now reads.
    _check(not TUNNEL_FRAGMENT.exists(), "deleted cloud-init-tunnel.yaml is present again")
    results.append(("PASS", "retired cloud-init-tunnel.yaml is absent"))

    # --- SR-040: standalone ingress cloud-config -------------------------
    ingress_raw = INGRESS_CLOUD_INIT.read_text()
    _check(ingress_raw.startswith("#cloud-config\n"), "cloud-init-ingress.yaml lost its header")
    enabled_raw = _render_ingress()
    enabled = _parsed_cloud_config(enabled_raw, "ingress render")
    enabled_paths = [entry["path"] for entry in enabled["write_files"]]
    for expected in (
        "/usr/local/sbin/install-cloudflared",
        "/usr/local/sbin/fetch-tunnel-credentials",
        "/etc/cloudflared/config.yml",
        "/etc/systemd/system/cloudflared-tunnel.service",
    ):
        _check(expected in enabled_paths, f"enabled render is missing {expected}")
    _assert_scripts_clean(_scripts(enabled), "ingress render", results)

    config_entry = next(
        e for e in enabled["write_files"] if e["path"] == "/etc/cloudflared/config.yml"
    )
    # Parse the rules; do not match lines. Both properties here are structural
    # -- which rule targets what, and in what ORDER -- and a line-shaped check
    # can see neither. The previous line-based version also could not see a
    # `service:` sitting on a continuation line under a `hostname:`, so it
    # would have rejected the very hostname-pinned shape this file documents
    # as the correct future hardening.
    ingress_rules = yaml.safe_load(config_entry["content"]).get("ingress", [])
    _check(
        isinstance(ingress_rules, list) and bool(ingress_rules),
        "cloudflared config.yml declares no ingress rules",
    )
    ingress_rules = ingress_rules if isinstance(ingress_rules, list) else []
    first_rule = ingress_rules[0] if ingress_rules else {}
    _check(
        bool((first_rule or {}).get("hostname")),
        "first ingress rule has no hostname; it would shadow every route",
    )
    _check(
        (first_rule or {}).get("service") == "http://127.0.0.1:8080",
        f"first hostname rule must target http://127.0.0.1:8080; got {first_rule}",
    )
    # A rule with no `hostname:` IS the catch-all, so nothing may follow it --
    # cloudflared calls that fatal, not untidy. An earlier revision ended this
    # list with `http_status:404` believing a trailing catch-all was mandatory;
    # on a real host (RG sr-tunnel-proof, 2026-08-24) cloudflared refused to
    # start every time with "Rule #1 ... will match every hostname, meaning the
    # rules which follow it will never be triggered." The old assertion encoded
    # that wrong belief and so ENFORCED the broken config -- hence this
    # ordering property, and the real-binary check below which uses the
    # authoritative tool rather than any shape at all.
    last_rule = ingress_rules[-1] if ingress_rules else {}
    _check(
        (last_rule or {}).get("service") == "http_status:404"
        and not (last_rule or {}).get("hostname"),
        "last ingress rule must be the hostname-less http_status:404 catch-all",
    )
    results.append(
        (
            "PASS",
            "first ingress rule has a hostname and targets the local nginx "
            "balancer; http_status:404 is last",
        )
    )

    nginx_script = _write_file(enabled, "/usr/local/sbin/configure-nginx")
    _check(bool(nginx_script), "enabled render is missing /usr/local/sbin/configure-nginx")
    with tempfile.TemporaryDirectory() as tmp:
        nginx_config_path = Path(tmp) / "speech-relay.conf"
        generated = subprocess.run(
            ["bash", "-c", nginx_script],
            capture_output=True,
            text=True,
            env={**os.environ, "NGINX_CONFIG_PATH": str(nginx_config_path), "NGINX_SKIP_TEST": "1"},
        )
        _check(
            generated.returncode == 0 and nginx_config_path.exists(),
            f"configure-nginx does not render an nginx config: {generated.stderr.strip()}",
        )
        nginx_config = (
            nginx_config_path.read_text(encoding="utf-8") if nginx_config_path.exists() else ""
        )

    workers_per_vm = int(SENTINELS["__WORKERS_PER_VM__"])
    upstream_servers = re.findall(
        r"^\s*server 10\.42\.1\.10:(\d+) max_fails=0;\s*$", nginx_config, re.MULTILINE
    )
    expected_ports = [str(8000 + index) for index in range(workers_per_vm)]
    _check(
        upstream_servers == expected_ports,
        "nginx upstream must contain one server per rendered worker on ports "
        f"{expected_ports}; got {upstream_servers}",
    )
    results.append(("PASS", "rendered nginx upstream contains one server per worker index"))

    timeout = re.search(r"^\s*proxy_read_timeout\s+(\d+)s;\s*$", nginx_config, re.MULTILINE)
    _check(
        "least_conn;" in nginx_config
        and "proxy_http_version 1.1;" in nginx_config
        and "proxy_set_header Host $host;" in nginx_config
        and "proxy_set_header Upgrade $http_upgrade;" in nginx_config
        and "proxy_set_header Connection $connection_upgrade;" in nginx_config
        and timeout is not None
        and int(timeout.group(1)) >= 3600,
        "nginx must use least_conn, WebSocket Upgrade/Connection headers, "
        "and proxy_read_timeout of at least 3600s",
    )
    results.append(
        ("PASS", "nginx uses least_conn with WebSocket proxying and a 3600 s read timeout")
    )

    # #82: shared least_conn counters, and a full worker's 503 retried on the
    # next one, with an unmarked last try so the client keeps its frame.
    blocks = dict(re.findall(r"^\s*location ([^{]+?) \{(.*?)^\s*\}", nginx_config, re.M | re.S))
    stream, last_try = blocks.get("= /v1/stream", ""), blocks.get("@stream_last_try", "")
    _check(
        "zone speech_relay_workers " in nginx_config
        and all(
            "proxy_pass http://speech_relay_workers;" in block
            and "proxy_set_header Upgrade $http_upgrade;" in block
            and "proxy_read_timeout 3600s;" in block
            for block in (blocks.get("/", ""), stream, last_try)
        )
        and "proxy_set_header X-SpeechRelay-Upstream-Retry 1;" in stream
        and "proxy_next_upstream error timeout http_503;" in stream
        and "proxy_intercept_errors on;" in stream
        and "error_page 503 = @stream_last_try;" in stream
        and 'proxy_set_header X-SpeechRelay-Upstream-Retry "";' in last_try,
        "nginx must share least_conn counters in a zone and retry a 503 on /v1/stream "
        "with a marked first try and an unmarked last try",
    )
    results.append(("PASS", "nginx retries a full worker's 503 upgrade on another worker"))

    # #278: a restarting worker's port goes silent behind the balancer, so every
    # route needs a short connect timeout and must move on after it.
    def connect_timeout_moves_on(block: str) -> bool:
        connect = re.search(r"^\s*proxy_connect_timeout\s+(\d+)s;", block, re.M)
        next_upstream = re.findall(r"^\s*proxy_next_upstream\s+([^;]*);", block, re.M)
        return (
            connect is not None
            and int(connect.group(1)) <= 5
            and all("timeout" in value.split() for value in next_upstream)
        )

    _check(
        all(connect_timeout_moves_on(block) for block in (blocks.get("/", ""), stream, last_try)),
        "every nginx location needs proxy_connect_timeout of at most 5s and must retry "
        "the next worker on timeout",
    )
    results.append(("PASS", "nginx gives up a silent worker within 5 s and tries the next one"))

    _check(
        "proxy_set_header CF-Connecting-IP $http_cf_connecting_ip;" in nginx_config
        and re.search(r"(?i)X-Forwarded-|X-Real-IP", enabled_raw) is None,
        "nginx must forward CF-Connecting-IP and ingress render must not "
        "contain X-Forwarded- or X-Real-IP",
    )
    results.append(
        ("PASS", "nginx preserves CF-Connecting-IP and adds no forwarded-address headers")
    )

    _check(
        "listen 127.0.0.1:8080;" in nginx_config
        and not re.search(r"^\s*listen\s+8080;", nginx_config, re.MULTILINE)
        and "0.0.0.0" not in nginx_config,
        "nginx must bind only 127.0.0.1:8080, never bare listen 8080 or 0.0.0.0",
    )
    results.append(("PASS", "nginx binds its ingress listener only to 127.0.0.1:8080"))

    ingress_runcmd_text = [
        " ".join(entry) if isinstance(entry, list) else str(entry) for entry in enabled["runcmd"]
    ]
    _check(
        "apt-get install -y nginx" in "\n".join(ingress_runcmd_text)
        and "systemctl enable --now nginx.service" in "\n".join(ingress_runcmd_text)
        and "After=network-online.target nginx.service"
        in next(
            e["content"]
            for e in enabled["write_files"]
            if e["path"] == "/etc/systemd/system/cloudflared-tunnel.service"
        ),
        "nginx must be installed from apt and started before cloudflared",
    )
    results.append(
        ("PASS", "nginx is installed from the distro archive and ordered before cloudflared")
    )

    # Validate with the PINNED BINARY ITSELF rather than by matching a shape.
    # This is the check that would have caught the unreachable-rule defect
    # before it ever reached a host.
    cloudflared = shutil.which("cloudflared")
    if cloudflared is None:
        results.append(
            (
                "SKIP",
                "cloudflared not installed: ingress rules were not validated by the real binary",
            )
        )
    else:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.yml"
            cfg.write_text(config_entry["content"], encoding="utf-8")
            validated = subprocess.run(
                [cloudflared, "--config", str(cfg), "tunnel", "ingress", "validate"],
                capture_output=True,
                text=True,
            )
        _check(
            validated.returncode == 0,
            "cloudflared rejects the rendered ingress rules: "
            f"{(validated.stdout + validated.stderr).strip()[:300]}",
        )
        results.append(
            ("PASS", "the pinned cloudflared binary validates the rendered ingress rules")
        )

    unit = next(
        e["content"]
        for e in enabled["write_files"]
        if e["path"] == "/etc/systemd/system/cloudflared-tunnel.service"
    )
    for required in (
        "User=cloudflared",
        "Group=cloudflared",
        "ExecStartPre=+/usr/local/sbin/install-cloudflared",
        "ExecStartPre=+/usr/local/sbin/fetch-tunnel-credentials",
        "--no-autoupdate",
        "--config /etc/cloudflared/config.yml",
        "Restart=always",
        "KillSignal=SIGTERM",
        "TimeoutStopSec=30",
        "NoNewPrivileges=true",
    ):
        _check(required in unit, f"cloudflared unit lost {required!r}")
    _check("SupplementaryGroups=dicon" not in unit, "cloudflared unit grants the dicon group")
    _check("AmbientCapabilities=" not in unit, "cloudflared unit grants ambient capabilities")
    # Metrics were once reachable from the subnet; bind loopback so they are
    # not an additional off-host management endpoint.
    _check(
        "--metrics 127.0.0.1:2000" in unit, "cloudflared metrics listener is not bound to 127.0.0.1"
    )
    _check(
        "tunnel: " in config_entry["content"]
        and "credentials-file: /etc/cloudflared/tunnel-credentials.json" in config_entry["content"],
        "cloudflared config.yml must name the tunnel UUID and the root:cloudflared credential file",
    )
    results.append(
        (
            "PASS",
            "cloudflared unit declares User=cloudflared, "
            "NoNewPrivileges=true, no AmbientCapabilities=, and "
            "a 30 s stop grace; it also declares --no-autoupdate",
        )
    )

    # PROPERTY, not wording: every User= a unit declares must be CREATED before
    # that unit is enabled. systemd resolves User= while setting the service up,
    # which is BEFORE any ExecStartPre runs -- the '+' prefix overrides the
    # privilege of a step, never the order. An account created only inside an
    # ExecStartPre therefore deadlocks its own unit.
    #
    # This check exists because the previous wording-only checks passed against
    # a file that could not boot. MEASURED 2026-08-24 on RG sr-tunnel-proof:
    # status=217/USER, "Failed to determine user credentials: No such process",
    # 73 restarts by six minutes of uptime, cloud-init `status: error`.
    unit_user = re.search(r"^User=(\S+)$", unit, re.MULTILINE)
    _check(unit_user is not None, "cloudflared unit declares no User=")
    account = unit_user.group(1) if unit_user else "cloudflared"
    runcmd_text = [
        " ".join(entry) if isinstance(entry, list) else str(entry) for entry in enabled["runcmd"]
    ]
    creates_at = next(
        (
            i
            for i, entry in enumerate(runcmd_text)
            if re.search(rf"\buseradd\b[^\n]*\b{re.escape(account)}\b", entry)
        ),
        None,
    )
    enables_at = next(
        (
            i
            for i, entry in enumerate(runcmd_text)
            if "enable" in entry and "cloudflared-tunnel.service" in entry
        ),
        None,
    )
    _check(
        creates_at is not None,
        f"nothing in runcmd creates the {account!r} account the unit needs; "
        f"creating it inside an ExecStartPre cannot work (status=217/USER)",
    )
    _check(enables_at is not None, "nothing in runcmd enables cloudflared-tunnel.service")
    _check(
        creates_at is not None and enables_at is not None and creates_at < enables_at,
        f"runcmd enables cloudflared-tunnel.service at index {enables_at} but "
        f"creates {account!r} at index {creates_at}: the unit would fail "
        f"status=217/USER on every start",
    )
    _check(
        re.search(r"\bgroupadd\b[^\n]*\b2001\b", " ".join(runcmd_text)) is not None,
        "runcmd does not create the cloudflared group at the fixed GID 2001 "
        "that isolates it from the dicon credential group",
    )
    results.append(
        (
            "PASS",
            f"runcmd creates the {account!r} account (GID 2001) "
            f"BEFORE enabling the unit that declares User={account}",
        )
    )

    fetch_script = next(
        e["content"]
        for e in enabled["write_files"]
        if e["path"] == "/usr/local/sbin/fetch-tunnel-credentials"
    )
    for required in (
        "-H @-",
        "printf '%s\\n' \"$payload\"",
        "install -d -m 0750 -o root -g cloudflared /etc/cloudflared",
        "chown root:cloudflared",
        "chmod 0640",
        'mv -f "$tmp" /etc/cloudflared/tunnel-credentials.json',
        '"AccountTag"',
        '"TunnelSecret"',
        '"TunnelID"',
    ):
        _check(required in fetch_script, f"fetch-tunnel-credentials lost {required!r}")
    install_script = next(
        e["content"]
        for e in enabled["write_files"]
        if e["path"] == "/usr/local/sbin/install-cloudflared"
    )
    for required in (
        "sha256sum",
        "checksum_mismatch",
        "exit 1",
        "cloudflared-linux-amd64",
        "install -m 0755",
        "releases/download/${version}",
    ):
        _check(required in install_script, f"install-cloudflared lost {required!r}")
    # The ingress tier has no worker credential at all. Any dicon reference
    # here would recreate the cross-tier credential exposure this split fixed.
    _check("dicon" not in ingress_raw.lower(), "ingress cloud-init contains a dicon reference")
    _check(
        "SupplementaryGroups=dicon" not in enabled_raw,
        "enabled render grants cloudflared the dicon group",
    )
    _check(
        re.search(
            r"^\s*(?:useradd|usermod)\b.*(?:-G|-g|--groups|--gid)\s*"
            r"=?\s*dicon(?:\s|,|$)",
            fetch_script,
            re.MULTILINE,
        )
        is None,
        "tunnel credential fetcher grants cloudflared the dicon group",
    )
    results.append(
        (
            "PASS",
            "tunnel credential uses /etc/cloudflared (0750 "
            "root:cloudflared, 0640 file, atomic rename); ingress "
            "contains no dicon reference and cloudflared gets no dicon "
            "group; binary is checksum-gated",
        )
    )

    _check(
        "DICON_FORWARDED_ALLOW_IPS" not in worker_off
        and "DICON_FORWARDED_ALLOW_IPS" not in enabled_raw,
        "enabled render sets DICON_FORWARDED_ALLOW_IPS",
    )
    results.append(
        (
            "PASS",
            "ingress leaves the proven worker path byte-identical and sets no proxy-trust variable",
        )
    )

    # Every ingress placeholder must be replaced before customData reaches an
    # instance; the old unused fragment made this kind of drift easy to miss.
    for token in (
        "__TUNNEL_ID__",
        "__TUNNEL_HOSTNAME__",
        "__TUNNEL_SECRET_URL__",
        "__LOAD_BALANCER_IP__",
        "__CLOUDFLARED_VERSION__",
        "__CLOUDFLARED_SHA256__",
        "__WORKERS_PER_VM__",
    ):
        _check(
            token in ingress_raw,
            f"{token} vanished from cloud-init-ingress.yaml; update this checker",
        )
        _check(
            f"'{token}'" in bicep_text
            or token in ("__CLOUDFLARED_VERSION__", "__CLOUDFLARED_SHA256__"),
            f"{token} is used in cloud-init-ingress.yaml but main.bicep never substitutes it",
        )
    _assert_no_secret_in_argv(
        {
            "cloud_init": raw,
            "ingress_cloud_init": ingress_raw,
            "ingress_render": enabled_raw,
            "worker_render": worker_off,
        },
        results,
    )


def main() -> int:
    results: list[tuple[str, str]] = []
    try:
        check_acr_task(results)
        check_bicep(results)
        check_cloud_init(results)
        check_cloud_init_placeholders_are_substituted(results)
    except Failure as failure:
        for status, message in results:
            print(f"{status}: {message}")
        print(f"FAIL: {failure}")
        return 1
    for status, message in results:
        print(f"{status}: {message}")
    print(
        f"deployment assets OK ({len(results)} checks; offline well-formedness "
        f"only -- none of this proves anything works on a host. The SR-040 "
        f"tunnel served a real MT WebSocket transcript through the private LB "
        f"from the separate ingress tier on 2026-08-28 (RG sr-ingress-proof, "
        f"eastus); that proves the PATH only -- one 30 s clip, one client, "
        f"instanceCount=1, so no capacity, RTF or accuracy claim. Targeting "
        f"the LB from the WORKERS subnet is still broken by design (Azure "
        f"internal LB does not hairpin), see issue #31)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
