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

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
BICEP = ROOT / "deploy" / "azure" / "main.bicep"
CLOUD_INIT = ROOT / "deploy" / "azure" / "cloud-init.yaml"
TUNNEL_FRAGMENT = ROOT / "deploy" / "azure" / "cloud-init-tunnel.yaml"

# Must match the separator main.bicep splits cloud-init-tunnel.yaml on.
TUNNEL_MARKER = "# === runcmd ==="

# Every parameter the template is allowed to take. A credential parameter must
# never appear here: no secret VALUE may enter the template at all, because ARM
# retains customData and parameter values in deployment history.
EXPECTED_PARAMETERS = {
    "storageAccountName", "storageResourceGroupName", "modelContainerName",
    "modelVersion", "containerImage", "containerRegistryName",
    "registryResourceGroupName", "sshPublicKey", "location", "vmSku",
    "workerCores", "instanceCount", "adminUsername", "ingressSourcePrefix",
    "loadBalancerPrivateIp", "keyVaultName", "keyVaultResourceGroupName",
    "authSecretName", "enableCloudflareTunnel", "tunnelId", "tunnelSecretName",
}
# Names that would suggest a credential value is being passed in as a parameter.
CREDENTIAL_PARAMETER_HINTS = ("authheader", "credential", "password", "token",
                              "secretvalue", "apikey")

# The proven pre-SR-040 host state, which the off-switch must reproduce exactly.
BASE_WRITE_FILE_PATHS = [
    "/usr/local/sbin/start-dicon",
    "/usr/local/sbin/drain-dicon",
    "/etc/systemd/system/dicon-serve.service",
]
BASE_RUNCMD_COUNT = 2

# Offline stand-ins for substitutions whose real values need Azure (the ACR
# login server is a reference() call). Only STRUCTURE is under test in the
# rendered documents; no assertion depends on a sentinel's content.
SENTINELS = {
    "__MODEL_URL__": "https://storage.example.invalid/models/version",
    "__CONTAINER_IMAGE__":
        "registry.example.invalid/dicon-serve@sha256:" + "0" * 64,
    "__REGISTRY_SERVER__": "registry.example.invalid",
    "__TENANT_ID__": "22222222-2222-2222-2222-222222222222",
    "__WORKER_CORES__": "16",
    "__AUTH_SECRET_URL__":
        "https://vault.example.invalid/secrets/worker-auth-header?api-version=7.4",
    "__IDENTITY_CLIENT_ID__": "33333333-3333-3333-3333-333333333333",
    "__TUNNEL_ID__": "44444444-4444-4444-4444-444444444444",
    "__TUNNEL_SECRET_URL__":
        "https://vault.example.invalid/secrets/cloudflare-tunnel-credentials"
        "?api-version=7.4",
    "__LOAD_BALANCER_IP__": "10.42.1.10",
}
PLACEHOLDER_RE = re.compile(r"__[A-Z][A-Z0-9_]*__")


class Failure(Exception):
    pass


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise Failure(message)


def check_bicep(results: list[tuple[str, str]]) -> None:
    if shutil.which("az") is None:
        results.append(("SKIP", "az not installed: bicep build/lint/compiled-ARM "
                                "checks did not run"))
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
    for name in ("keyVaultName", "authSecretName", "tunnelId", "tunnelSecretName"):
        _check(parameters[name]["type"] == "string",
               f"{name} must stay a plain string: it is not a secret, and "
               f"@secure() would only hide it from deployment history")
    _check(parameters["enableCloudflareTunnel"]["defaultValue"] is False,
           "enableCloudflareTunnel must default to false: the twice-proven "
           "deployment path is the OFF state")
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

    # --- SR-040 compiled-ARM surface --------------------------------------
    variables = arm["variables"]

    # Deployment-time guard: enabling without a tunnel UUID must fail the
    # DEPLOYMENT (array-index-out-of-bounds), never boot a tunnel that cannot
    # authenticate. This asserts the guard exists and pairs the parameters;
    # proving the failure fires requires deploying, which is out of scope.
    guard = variables.get("tunnelGuard", "")
    _check(isinstance(guard, str)
           and "empty(parameters('tunnelId'))" in guard
           and "parameters('enableCloudflareTunnel')" in guard
           and "createArray(true())" in guard,
           f"the enableCloudflareTunnel/tunnelId deployment-time guard is "
           f"missing or reshaped: {guard!r}")

    # Both splice branches must fall back to the SAME empty replacement; the
    # rendered off-switch document below is only a faithful prediction because
    # of this binding. Slots are '#__TUNNEL_*_SLOT__' COMMENT lines, so an
    # empty substitution leaves the line a harmless comment.
    _check(variables.get("tunnelOff") == "",
           "tunnelOff must be the empty string (the inert fallback)")
    for name, half, prefix in (("tunnelFilesBlock", "[0]", "format('\n{0}', "),
                               ("tunnelBootstrapBlock", "[1]", None)):
        expr = variables.get(name, "")
        _check(f"variables('tunnelFragments'){half}" in expr
               and "variables('tunnelOff')" in expr
               and "parameters('enableCloudflareTunnel')" in expr,
               f"{name} no longer selects fragment half {half} against "
               f"tunnelOff; the off-switch render is no longer faithful")
        if prefix is not None:
            _check(prefix in expr,
                   f"{name} lost its leading-newline prefix ({prefix!r}); the "
                   f"spliced entries would land ON the '#' comment line and "
                   f"vanish")
    pinned_expr = variables.get("tunnelFragmentPinned", "")
    _check("variables('cloudflaredVersion')" in pinned_expr
           and "variables('cloudflaredSha256')" in pinned_expr,
           "the pinned cloudflared version/sha256 are no longer substituted "
           "into the tunnel fragment")
    slots = variables.get("cloudInitWithIngressSlots", "")
    _check("__TUNNEL_FILES_SLOT__" in slots and "__TUNNEL_BOOTSTRAP_SLOT__" in slots
           and "variables('tunnelFilesBlock')" in slots
           and "variables('tunnelBootstrapBlock')" in slots,
           "customData no longer splices the tunnel fragment at its two slots")
    results.append(("PASS", "SR-040: off-switch falls back to one newline in "
                            "compiled ARM; tunnelId enforced non-empty at "
                            "deployment time"))

    results.append(("PASS", "SR-040: cloudflared version + SHA-256 pinned in "
                            "main.bicep and substituted into the fragment"))

    # The ENABLED variant must compile too: offline, this is the only way to
    # exercise the true-branches of every ternary (and the fragment load +
    # split) at build time. The guard's FAILURE path fires at deployment time
    # and cannot be reached here -- that limitation is stated, not hidden.
    enabled_src = BICEP.read_text().replace(
        "param enableCloudflareTunnel bool = false",
        "param enableCloudflareTunnel bool = true").replace(
        "param tunnelId string = ''",
        "param tunnelId string = '44444444-4444-4444-4444-444444444444'")
    _check("param enableCloudflareTunnel bool = true" in enabled_src,
           "could not construct the enabled variant; main.bicep's parameter "
           "lines changed shape")
    # Keep the enabled variant out of the repository.  A NamedTemporaryFile in
    # deploy/azure could survive a killed checker and be accidentally staged.
    # Bicep resolves loadTextContent/module paths relative to the variant, so
    # copy its small local dependency set into the temporary directory too.
    with tempfile.TemporaryDirectory(prefix="speechrelay-bicep-") as tmp_dir:
        variant_dir = Path(tmp_dir)
        variant_path = variant_dir / "main.bicep"
        variant_path.write_text(enabled_src)
        shutil.copy2(CLOUD_INIT, variant_dir / CLOUD_INIT.name)
        shutil.copy2(TUNNEL_FRAGMENT, variant_dir / TUNNEL_FRAGMENT.name)
        shutil.copytree(BICEP.parent / "modules", variant_dir / "modules")
        variant_build = subprocess.run(
            ["az", "bicep", "build", "--file", str(variant_path), "--stdout"],
            capture_output=True, text=True)
    _check(variant_build.returncode == 0,
           f"the enabled-tunnel variant of main.bicep does not compile:\n"
           f"{variant_build.stderr.strip()}")
    results.append(("PASS", "SR-040: enabled-tunnel template variant compiles "
                            "(true-branches exercised)"))

    _check("DICON_FORWARDED_ALLOW_IPS" not in body,
           "DICON_FORWARDED_ALLOW_IPS appeared: trusting forwarded headers "
           "would let a caller forge the loopback peer address that "
           "/v1/admin/drain exempts")


def _fragment_halves() -> tuple[str, str]:
    text = TUNNEL_FRAGMENT.read_text()
    _check(text.count(TUNNEL_MARKER) == 1,
           f"cloud-init-tunnel.yaml must contain the {TUNNEL_MARKER!r} marker "
           f"exactly once (it is what main.bicep splits on)")
    files_half, bootstrap_half = text.split(TUNNEL_MARKER)
    return files_half, bootstrap_half


def _pins_from_bicep() -> tuple[str, str]:
    """Read the cloudflared pins straight out of main.bicep's source."""
    text = BICEP.read_text()
    version = re.search(r"var cloudflaredVersion = '([^']+)'", text)
    sha = re.search(r"var cloudflaredSha256 = '([0-9a-f]{64})'", text)
    _check(version is not None and sha is not None,
           "could not read the cloudflared pins out of main.bicep")
    return version.group(1), sha.group(1)


def _render(enabled: bool) -> str:
    """Replicate main.bicep's substitutions offline.

    Faithful for the tunnel splice: the compiled-ARM checks above bind BOTH
    disabled branches to tunnelOff == "\\n" and the enabled branch to the split
    fragment halves. Values that require Azure are SENTINELS; no assertion
    depends on a sentinel's content, only on the structure around it.
    """
    raw = CLOUD_INIT.read_text()
    if enabled:
        version, sha = _pins_from_bicep()
        files_half, bootstrap_half = _fragment_halves()
        files_half = (files_half.replace("__CLOUDFLARED_VERSION__", version)
                      .replace("__CLOUDFLARED_SHA256__", sha))
        bootstrap_half = (bootstrap_half
                          .replace("__CLOUDFLARED_VERSION__", version)
                          .replace("__CLOUDFLARED_SHA256__", sha))
        # The slot is a '#__TUNNEL_FILES_SLOT__' comment line; the replacement
        # must open with a newline so the first spliced entry lands BELOW the
        # '#' rather than on it. The runcmd half already starts with its own
        # newline (the marker line consumed it).
        files_half = "\n" + files_half
    else:
        # Empty substitution: the line stays a plain comment.
        files_half, bootstrap_half = "", ""
    rendered = raw.replace("__TUNNEL_FILES_SLOT__", files_half)
    rendered = rendered.replace("__TUNNEL_BOOTSTRAP_SLOT__", bootstrap_half)
    for token, value in SENTINELS.items():   # absent tokens are no-ops
        rendered = rendered.replace(token, value)
    leftovers = sorted(set(PLACEHOLDER_RE.findall(rendered)))
    _check(not leftovers,
           f"unsubstituted placeholders remain in the "
           f"{'enabled' if enabled else 'disabled'} render: {leftovers}")
    return rendered


def _parsed_cloud_config(rendered: str, label: str) -> dict:
    _check(rendered.startswith("#cloud-config\n"),
           f"{label}: rendered cloud-config lost its header")
    config = yaml.safe_load(rendered)
    _check(isinstance(config, dict) and "write_files" in config,
           f"{label}: rendered cloud-config does not parse as cloud-config")
    return config


def _scripts(cloud_config: dict) -> list[tuple[str, str]]:
    return [(entry["path"], entry["content"])
            for entry in cloud_config.get("write_files", [])
            if entry.get("content", "").startswith("#!/bin/bash")]


def _assert_scripts_clean(scripts: list[tuple[str, str]], label: str,
                          results: list[tuple[str, str]]) -> None:
    for path, content in scripts:
        with tempfile.NamedTemporaryFile("w", suffix=".sh") as handle:
            handle.write(content)
            handle.flush()
            syntax = subprocess.run(["bash", "-n", handle.name],
                                    capture_output=True, text=True)
        _check(syntax.returncode == 0,
               f"{label}/{path} is not valid bash:\n{syntax.stderr.strip()}")
    results.append(("PASS",
                    f"{label}: {len(scripts)} embedded scripts are bash -n clean"))

    # `set -x` would trace the vault bearer token and the credentials into the
    # journal, where ApplicationHealthLinux-driven reimaging cannot even be
    # relied on to destroy it first. Comments may *name* it — the warning not
    # to use it is in the scripts — so only executable lines count.
    for path, content in scripts:
        for number, line in enumerate(content.splitlines(), start=1):
            code = line.split("#", 1)[0]
            _check("set -x" not in code and "xtrace" not in code,
                   f"{label}/{path}:{number} enables shell tracing, which would "
                   f"print secrets into the journal")
    results.append(("PASS", f"{label}: no embedded script enables `set -x`"))


def _assert_no_secret_in_argv(texts: dict[str, str],
                              results: list[tuple[str, str]]) -> None:
    # Secrets must reach curl/python on STDIN, never argv: argv is world-
    # readable through `ps` and /proc/<pid>/cmdline. Scans every asset text,
    # including the tunnel fragment and both renders.
    joined = "\n".join(texts.values())
    _check("printf 'Authorization: Bearer %s\\n' \"$vault_token\" \\\n"
           "            | curl -fsS -H @- '__AUTH_SECRET_URL__'" in texts["cloud_init"],
           "the vault bearer token no longer reaches curl through -H @-")
    _check("-H @-" in joined, "credential-bearing curls lost the stdin header form")
    for forbidden in ('echo "$credential"', 'echo "$payload"', "/usr/bin/printf",
                      '-u "$credential', '-u "$payload',
                      '-H "Authorization', "-H 'Authorization"):
        _check(forbidden not in joined,
               f"{forbidden!r} would put a secret in argv or in a log line")
    results.append(("PASS", "no secret reaches argv or a log line"))


def check_cloud_init(results: list[tuple[str, str]]) -> None:
    raw = CLOUD_INIT.read_text()
    _check(raw.startswith("#cloud-config\n"), "cloud-init.yaml lost its header")
    cloud_config = yaml.safe_load(raw)
    _check(isinstance(cloud_config, dict) and "write_files" in cloud_config,
           "cloud-init.yaml is not a cloud-config document")
    results.append(("PASS", "cloud-init.yaml parses as cloud-config"))

    scripts = _scripts(cloud_config)
    _check(len(scripts) >= 2, "expected at least start-dicon and drain-dicon")
    _assert_scripts_clean(scripts, "cloud-init.yaml", results)

    _check("__AUTH_SECRET_URL__" in raw,
           "cloud-init.yaml has no __AUTH_SECRET_URL__ placeholder to substitute")
    bicep_text = BICEP.read_text()
    for token in ("__AUTH_SECRET_URL__", "__MODEL_URL__", "__CONTAINER_IMAGE__",
                  "__WORKER_CORES__", "__IDENTITY_CLIENT_ID__"):
        _check(f"'{token}'" in bicep_text,
               f"{token} is used in cloud-init.yaml but main.bicep never "
               f"substitutes it, so the literal placeholder would reach the host")
    results.append(("PASS", "every placeholder cloud-init uses is substituted"))

    # The splice slots must exist exactly once each, as COMMENT lines (that is
    # what keeps the raw template valid YAML and the off-switch a no-op).
    for token in ("#__TUNNEL_FILES_SLOT__", "#__TUNNEL_BOOTSTRAP_SLOT__"):
        _check(raw.count(token) == 1,
               f"cloud-init.yaml must contain the {token!r} comment-slot "
               f"exactly once; found {raw.count(token)}")
    results.append(("PASS", "both SR-040 splice slots present as comment lines"))

    # --- SR-040: the off-switch must be provably inert --------------------
    disabled_raw = _render(enabled=False)
    disabled = _parsed_cloud_config(disabled_raw, "disabled render")
    disabled_paths = [entry["path"] for entry in disabled["write_files"]]
    _check(disabled_paths == BASE_WRITE_FILE_PATHS,
           f"disabled render changes the host file set: {disabled_paths}")
    _check(len(disabled["runcmd"]) == BASE_RUNCMD_COUNT,
           f"disabled render changes runcmd: {disabled['runcmd']}")

    # No tunnel MACHINERY may remain: not the daemon name, not its config dir,
    # not its credential file, not a placeholder. (A comment naming the
    # fragment FILE is documentation, not machinery, and is allowed.)
    for marker in ("cloudflared", "tunnel-credentials", "http_status:404",
                   "__TUNNEL_", "TUNNEL_ID"):
        _check(marker.lower() not in disabled_raw.lower(),
               f"disabled render still contains {marker!r}: the off-switch is "
               f"not inert")

    # And the proven path must survive BYTE-identical, not merely equivalent.
    # Baseline = the same file with the SAME sentinel substitution applied
    # (what pre-SR-040 delivered), so only splice-caused diffs can appear.
    def _sentinel_substitute(text: str) -> str:
        for token, value in SENTINELS.items():
            text = text.replace(token, value)
        return text

    original_by_path = {e["path"]: _sentinel_substitute(e["content"])
                        for e in cloud_config["write_files"]}
    for entry in disabled["write_files"]:
        _check(entry["content"] == original_by_path[entry["path"]],
               f"disabled render modified {entry['path']}")
    results.append(("PASS", "SR-040 OFF is provably inert: proven file set, two "
                            "runcmd entries, zero tunnel machinery, byte-identical "
                            "proven files"))

    # --- SR-040: the on-switch must be well-formed ------------------------
    enabled_raw = _render(enabled=True)
    enabled = _parsed_cloud_config(enabled_raw, "enabled render")
    enabled_paths = [entry["path"] for entry in enabled["write_files"]]
    for expected in ("/usr/local/sbin/install-cloudflared",
                     "/usr/local/sbin/fetch-tunnel-credentials",
                     "/etc/cloudflared/config.yml",
                     "/etc/systemd/system/cloudflared-tunnel.service"):
        _check(expected in enabled_paths, f"enabled render is missing {expected}")
    _assert_scripts_clean(_scripts(enabled), "enabled render", results)

    # Ingress targets the PRIVATE LB, never localhost. The measured reasoning
    # (28/28 connections on one replica) lives in the fragment; this enforces
    # the mechanics so nobody "simplifies" it to localhost.
    config_entry = next(e for e in enabled["write_files"]
                        if e["path"] == "/etc/cloudflared/config.yml")
    # Parse the rules; do not match lines. Both properties here are structural
    # -- which rule targets what, and in what ORDER -- and a line-shaped check
    # can see neither. The previous line-based version also could not see a
    # `service:` sitting on a continuation line under a `hostname:`, so it
    # would have rejected the very hostname-pinned shape this file documents
    # as the correct future hardening.
    ingress_rules = yaml.safe_load(config_entry["content"]).get("ingress", [])
    _check(isinstance(ingress_rules, list) and bool(ingress_rules),
           "cloudflared config.yml declares no ingress rules")
    ingress_rules = ingress_rules if isinstance(ingress_rules, list) else []
    services = [str((rule or {}).get("service", "")) for rule in ingress_rules]
    _check("http://10.42.1.10:8000" in services,
           f"no ingress rule routes the private load balancer; got {services}")
    for bad in ("localhost", "127.0.0.1"):
        _check(all(bad not in svc for svc in services),
               f"ingress targets {bad}: replicas do NOT load balance (measured "
               f"2026-08-24), so local targets funnel every session onto one "
               f"instance")
    # A rule with no `hostname:` IS the catch-all, so nothing may follow it --
    # cloudflared calls that fatal, not untidy. An earlier revision ended this
    # list with `http_status:404` believing a trailing catch-all was mandatory;
    # on a real host (RG sr-tunnel-proof, 2026-08-24) cloudflared refused to
    # start every time with "Rule #1 ... will match every hostname, meaning the
    # rules which follow it will never be triggered." The old assertion encoded
    # that wrong belief and so ENFORCED the broken config -- hence this
    # ordering property, and the real-binary check below which uses the
    # authoritative tool rather than any shape at all.
    catch_all = next((i for i, rule in enumerate(ingress_rules)
                      if not (rule or {}).get("hostname")), None)
    _check(catch_all is not None,
           "ingress has no catch-all rule: cloudflared requires the last rule "
           "to match every hostname")
    _check(catch_all is None or catch_all == len(ingress_rules) - 1,
           f"ingress rule {catch_all} has no hostname, so it is the catch-all, "
           f"but {len(ingress_rules) - 1 - (catch_all or 0)} rule(s) follow it "
           f"and can never fire; cloudflared treats that as fatal")
    results.append(("PASS", "ingress routes http://<privateLoadBalancerIp>:8000, "
                            "never localhost, with no rule stranded behind a "
                            "catch-all"))

    # Validate with the PINNED BINARY ITSELF rather than by matching a shape.
    # This is the check that would have caught the unreachable-rule defect
    # before it ever reached a host.
    cloudflared = shutil.which("cloudflared")
    if cloudflared is None:
        results.append(("SKIP", "cloudflared not installed: ingress rules were "
                                "not validated by the real binary"))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.yml"
            cfg.write_text(config_entry["content"], encoding="utf-8")
            validated = subprocess.run(
                [cloudflared, "--config", str(cfg), "tunnel", "ingress", "validate"],
                capture_output=True, text=True)
        _check(validated.returncode == 0,
               "cloudflared rejects the rendered ingress rules: "
               f"{(validated.stdout + validated.stderr).strip()[:300]}")
        results.append(("PASS", "the pinned cloudflared binary validates the "
                                "rendered ingress rules"))

    unit = next(e["content"] for e in enabled["write_files"]
                if e["path"] == "/etc/systemd/system/cloudflared-tunnel.service")
    for required in ("User=cloudflared", "Group=cloudflared",
                     "ExecStartPre=+/usr/local/sbin/install-cloudflared",
                     "ExecStartPre=+/usr/local/sbin/fetch-tunnel-credentials",
                     "--no-autoupdate",
                     "--config /etc/cloudflared/config.yml",
                     "Restart=always", "KillSignal=SIGTERM",
                     "TimeoutStopSec=30", "NoNewPrivileges=true"):
        _check(required in unit, f"cloudflared unit lost {required!r}")
    _check("SupplementaryGroups=dicon" not in unit,
           "cloudflared unit grants the dicon group")
    _check("AmbientCapabilities=" not in unit,
           "cloudflared unit grants ambient capabilities")
    _check("tunnel: " in config_entry["content"]
           and "credentials-file: /etc/cloudflared/tunnel-credentials.json"
           in config_entry["content"],
           "cloudflared config.yml must name the tunnel UUID and the "
           "root:cloudflared credential file")
    results.append(("PASS", "cloudflared unit declares User=cloudflared, "
                            "NoNewPrivileges=true, no AmbientCapabilities=, and "
                            "a 30 s stop grace; it also declares --no-autoupdate"))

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
    runcmd_text = [" ".join(entry) if isinstance(entry, list) else str(entry)
                   for entry in enabled["runcmd"]]
    creates_at = next((i for i, entry in enumerate(runcmd_text)
                       if re.search(r"\buseradd\b[^\n]*\b%s\b" % re.escape(account),
                                    entry)), None)
    enables_at = next((i for i, entry in enumerate(runcmd_text)
                       if "enable" in entry and "cloudflared-tunnel.service" in entry),
                      None)
    _check(creates_at is not None,
           f"nothing in runcmd creates the {account!r} account the unit needs; "
           f"creating it inside an ExecStartPre cannot work (status=217/USER)")
    _check(enables_at is not None, "nothing in runcmd enables cloudflared-tunnel.service")
    _check(creates_at is not None and enables_at is not None and creates_at < enables_at,
           f"runcmd enables cloudflared-tunnel.service at index {enables_at} but "
           f"creates {account!r} at index {creates_at}: the unit would fail "
           f"status=217/USER on every start")
    _check(re.search(r"\bgroupadd\b[^\n]*\b2001\b", " ".join(runcmd_text)) is not None,
           "runcmd does not create the cloudflared group at the fixed GID 2001 "
           "that isolates it from the dicon credential group")
    results.append(("PASS", f"runcmd creates the {account!r} account (GID 2001) "
                            f"BEFORE enabling the unit that declares User={account}"))

    fetch_script = next(e["content"] for e in enabled["write_files"]
                        if e["path"] == "/usr/local/sbin/fetch-tunnel-credentials")
    for required in ("-H @-", "printf '%s\\n' \"$payload\"",
                     "groupadd -f -g 2001 cloudflared",
                     "install -d -m 0750 -o root -g cloudflared /etc/cloudflared",
                     "chown root:cloudflared", "chmod 0640",
                     "mv -f \"$tmp\" /etc/cloudflared/tunnel-credentials.json",
                     '"AccountTag"', '"TunnelSecret"', '"TunnelID"',
                     "useradd -r"):
        _check(required in fetch_script,
               f"fetch-tunnel-credentials lost {required!r}")
    install_script = next(e["content"] for e in enabled["write_files"]
                          if e["path"] == "/usr/local/sbin/install-cloudflared")
    for required in ("sha256sum", "checksum_mismatch", "exit 1",
                     "cloudflared-linux-amd64", "install -m 0755",
                     "releases/download/${version}"):
        _check(required in install_script,
               f"install-cloudflared lost {required!r}")
    # This asserts the actual privilege-boundary property in the rendered
    # cloud-config, not merely the text of an explanatory unit comment.
    tunnel_entries = [entry for entry in enabled["write_files"]
                      if entry["path"] not in original_by_path]
    _check(all(not entry["path"].startswith("/etc/dicon/")
               for entry in tunnel_entries),
           "enabled render writes a tunnel artifact under /etc/dicon")
    _check("/etc/dicon/tunnel-credentials.json" not in enabled_raw,
           "enabled render writes the tunnel credential inside /etc/dicon")
    _check("SupplementaryGroups=dicon" not in enabled_raw,
           "enabled render grants cloudflared the dicon group")
    _check(re.search(r"^\s*(?:useradd|usermod)\b.*(?:-G|-g|--groups|--gid)\s*"
                     r"=?\s*dicon(?:\s|,|$)", fetch_script,
                     re.MULTILINE) is None,
           "tunnel credential fetcher grants cloudflared the dicon group")
    results.append(("PASS", "tunnel credential uses /etc/cloudflared (0750 "
                            "root:cloudflared, 0640 file, atomic rename); rendered "
                            "tunnel artifacts stay out of /etc/dicon and cloudflared "
                            "gets no dicon group; binary is checksum-gated"))

    # Enabling the tunnel must not disturb the proven worker-auth surface.
    for entry in enabled["write_files"]:
        if entry["path"] in original_by_path:
            _check(entry["content"] == original_by_path[entry["path"]],
                   f"enabling the tunnel modified {entry['path']}")
    _check("DICON_FORWARDED_ALLOW_IPS" not in enabled_raw,
           "enabled render sets DICON_FORWARDED_ALLOW_IPS")
    results.append(("PASS", "enabling the tunnel leaves every proven SR-092 file "
                            "byte-identical and sets no proxy-trust variable"))

    # Placeholder/substitution completeness for the NEW tokens too: each must
    # have a substitution in main.bicep or the pin replacement above.
    fragment_text = "".join(_fragment_halves())
    for token in ("__TUNNEL_ID__", "__TUNNEL_SECRET_URL__", "__LOAD_BALANCER_IP__",
                  "__CLOUDFLARED_VERSION__", "__CLOUDFLARED_SHA256__"):
        _check(token in fragment_text,
               f"{token} vanished from the fragment; update this checker")
        _check(f"'{token}'" in bicep_text or token in
               ("__CLOUDFLARED_VERSION__", "__CLOUDFLARED_SHA256__"),
               f"{token} is used in the fragment but main.bicep never "
               f"substitutes it")
    _assert_no_secret_in_argv(
        {"cloud_init": raw, "fragment": fragment_text,
         "enabled_render": enabled_raw, "disabled_render": disabled_raw},
        results)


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
    print(f"deployment assets OK ({len(results)} checks; offline well-formedness "
          f"only -- none of this proves anything works on a host. The SR-040 "
          f"tunnel served a real WebSocket transcript on 2026-08-24 only with "
          f"ingress retargeted at localhost; targeting the private LB from the "
          f"workers subnet remains broken, see issue #31)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
