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
   value: the two new parameters are plain strings, neither is a credential,
   and the cloud-init text embedded in ``customData`` sets
   ``DICON_AUTH_HEADER_FILE`` rather than ``DICON_AUTH_HEADER``.
4. ``cloud-init.yaml`` is valid YAML and valid cloud-config.
5. Every embedded ``#!/bin/bash`` script parses (``bash -n``), no script enables
   ``set -x``, and no secret is passed through argv.

What it does NOT prove: that any of it works on a host. ``cloud-init.yaml`` did
run end to end on a real VM on 2026-08-22, but these checks did not establish
that and could not have — all nine passed while three deployment-blocking
defects were live (resource-group scope, health-extension version, and an
RBAC ordering deadlock that is still open). See ``docs/OPEN_ITEMS.md``.

    python3 scripts/check_deploy_assets.py       # needs PyYAML, bash, az bicep

Checks 1-3 are skipped with a loud note when the Bicep CLI is absent, so the
script stays useful on a host without ``az``. Exit status is 0 only when every
check that ran passed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
BICEP = ROOT / "deploy" / "azure" / "main.bicep"
CLOUD_INIT = ROOT / "deploy" / "azure" / "cloud-init.yaml"

# Every parameter the template is allowed to take. A credential parameter must
# never appear here: no secret VALUE may enter the template at all, because ARM
# retains customData and parameter values in deployment history.
EXPECTED_PARAMETERS = {
    "storageAccountName", "storageResourceGroupName", "modelContainerName",
    "modelVersion", "containerImage", "containerRegistryName",
    "registryResourceGroupName", "sshPublicKey", "location", "vmSku",
    "workerCores", "instanceCount", "adminUsername", "ingressSourcePrefix",
    "loadBalancerPrivateIp", "keyVaultName", "keyVaultResourceGroupName",
    "authSecretName",
}
# Names that would suggest a credential value is being passed in as a parameter.
CREDENTIAL_PARAMETER_HINTS = ("authheader", "credential", "password", "token",
                              "secretvalue", "apikey")


class Failure(Exception):
    pass


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise Failure(message)


def check_bicep(results: list[tuple[str, str]]) -> None:
    if shutil.which("az") is None:
        results.append(("SKIP", "az not installed: bicep build/lint/ARM checks"))
        return
    build = subprocess.run(["az", "bicep", "build", "--file", str(BICEP), "--stdout"],
                           capture_output=True, text=True)
    _check(build.returncode == 0, f"az bicep build failed:\n{build.stderr.strip()}")
    results.append(("PASS", "az bicep build exits 0"))

    lint = subprocess.run(["az", "bicep", "lint", "--file", str(BICEP)],
                          capture_output=True, text=True)
    noise = (lint.stdout + lint.stderr).strip()
    _check(lint.returncode == 0 and not noise, f"az bicep lint reported:\n{noise}")
    results.append(("PASS", "az bicep lint reports nothing"))

    arm = json.loads(build.stdout)
    parameters = arm["parameters"]
    _check(set(parameters) == EXPECTED_PARAMETERS,
           f"unexpected template parameters: "
           f"{sorted(set(parameters) ^ EXPECTED_PARAMETERS)}")
    for name in parameters:
        _check(not any(hint in name.lower() for hint in CREDENTIAL_PARAMETER_HINTS),
               f"parameter {name!r} looks like a credential value; the template "
               f"must carry the secret's ADDRESS, never its value")
    for name in ("keyVaultName", "authSecretName"):
        _check(parameters[name]["type"] == "string",
               f"{name} must stay a plain string: it is not a secret, and "
               f"@secure() would only hide it from deployment history")
    results.append(("PASS", "no template parameter carries a credential value"))

    body = json.dumps(arm)
    _check("keyvaultDns" in body and "/secrets/" in body and "api-version=7.4" in body,
           "the compiled template does not carry the Key Vault secret URL")
    _check("DICON_AUTH_HEADER_FILE=/etc/dicon/credential" in body,
           "customData does not point the container at the credential file")
    _check("DICON_AUTH_HEADER=" not in body,
           "customData sets DICON_AUTH_HEADER: a value would land in deployment "
           "history and in `docker inspect`")
    results.append(("PASS", "compiled ARM carries the secret URL, no secret value"))


def _scripts(cloud_config: dict) -> list[tuple[str, str]]:
    return [(entry["path"], entry["content"])
            for entry in cloud_config.get("write_files", [])
            if entry.get("content", "").startswith("#!/bin/bash")]


def check_cloud_init(results: list[tuple[str, str]]) -> None:
    raw = CLOUD_INIT.read_text()
    _check(raw.startswith("#cloud-config\n"), "cloud-init.yaml lost its header")
    cloud_config = yaml.safe_load(raw)
    _check(isinstance(cloud_config, dict) and "write_files" in cloud_config,
           "cloud-init.yaml is not a cloud-config document")
    results.append(("PASS", "cloud-init.yaml parses as cloud-config"))

    scripts = _scripts(cloud_config)
    _check(len(scripts) >= 2, "expected at least start-dicon and drain-dicon")
    for path, content in scripts:
        with tempfile.NamedTemporaryFile("w", suffix=".sh") as handle:
            handle.write(content)
            handle.flush()
            syntax = subprocess.run(["bash", "-n", handle.name],
                                    capture_output=True, text=True)
        _check(syntax.returncode == 0,
               f"{path} is not valid bash:\n{syntax.stderr.strip()}")
    results.append(("PASS", f"{len(scripts)} embedded scripts are bash -n clean"))

    # `set -x` would trace the vault bearer token and the credential itself into
    # the journal, where ApplicationHealthLinux-driven reimaging cannot even be
    # relied on to destroy it first. Comments may *name* it — the warning not to
    # use it is in the script — so only executable lines count.
    for path, content in scripts:
        for number, line in enumerate(content.splitlines(), start=1):
            code = line.split("#", 1)[0]
            _check("set -x" not in code and "xtrace" not in code,
                   f"{path}:{number} enables shell tracing, which would print "
                   f"the vault token and the credential into the journal")
    results.append(("PASS", "no embedded script enables `set -x`"))

    # The credential and the vault token must reach curl on STDIN, never argv:
    # argv is world-readable through `ps` and /proc/<pid>/cmdline.
    _check("printf 'Authorization: Bearer %s\\n' \"$vault_token\" \\\n"
           "            | curl -fsS -H @- '__AUTH_SECRET_URL__'" in raw,
           "the vault bearer token no longer reaches curl through -H @-")
    _check("-H @-" in raw and "-H @/etc/dicon" not in raw,
           "drain-dicon must build the header on stdin from the bare value file")
    for forbidden in ('echo "$credential"', "/usr/bin/printf", "-u \"$credential",
                      '-H "Authorization'):
        _check(forbidden not in raw, f"{forbidden!r} would put a secret in argv "
                                     f"or in the journal")
    results.append(("PASS", "no secret reaches argv or a log line"))

    _check("__AUTH_SECRET_URL__" in raw,
           "cloud-init.yaml has no __AUTH_SECRET_URL__ placeholder to substitute")
    bicep_text = BICEP.read_text()
    for token in ("__AUTH_SECRET_URL__", "__MODEL_URL__", "__CONTAINER_IMAGE__",
                  "__WORKER_CORES__", "__IDENTITY_CLIENT_ID__"):
        _check(f"'{token}'" in bicep_text,
               f"{token} is used in cloud-init.yaml but main.bicep never "
               f"substitutes it, so the literal placeholder would reach the host")
    results.append(("PASS", "every placeholder cloud-init uses is substituted"))


def main() -> int:
    results: list[tuple[str, str]] = []
    try:
        check_bicep(results)
        check_cloud_init(results)
    except Failure as failure:
        for status, message in results:
            print(f"{status}: {message}")
        print(f"FAIL: {failure}")
        return 1
    for status, message in results:
        print(f"{status}: {message}")
    print("deployment assets OK (offline checks only; these nine checks all "
          "passed while three deployment-blocking defects were live, 2026-08-22)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
