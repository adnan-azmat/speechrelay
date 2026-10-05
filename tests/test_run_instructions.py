"""The documented ways to start the service must configure a worker that starts (#289).

README's commands and compose.yaml once set only the old engine's artifacts after
HEAT4 became the default, so a new operator's worker refused to start. The
benchmark and smoke harnesses had the same gap (#318).
"""

import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

pytestmark = pytest.mark.requires_repo_checkout

ROOT = Path(__file__).resolve().parents[1]


def _readme_run_blocks() -> list[dict[str, str]]:
    readme = (ROOT / "README.md").read_text()
    section = readme.split("## Run the service", 1)[1].split("\n## ", 1)[0]
    blocks = re.findall(r"```bash\n(.*?)```", section, re.S)
    return [
        dict(re.findall(r"^export (\w+)=(\S+)", block, re.M))
        for block in blocks
        if "dicon-serve-api" in block
    ]


def _compose_env(overrides: dict[str, str]) -> tuple[dict[str, str], str]:
    service = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["dicon"]

    def interpolate(value: str) -> str:
        # Compose's ${NAME:-default} and ${NAME:?error}, with the operator's values.
        return re.sub(
            r"\$\{(\w+):[-?]([^}]*)\}",
            lambda m: overrides.get(m.group(1), m.group(2)),
            str(value),
        )

    env = {name: interpolate(value) for name, value in service["environment"].items()}
    return env, interpolate(service["cpuset"])


def _build(monkeypatch, env: dict[str, str]):
    from dicon_serve.service import heat_engine, server

    for name in list(os.environ):
        if name.startswith("DICON_"):
            monkeypatch.delenv(name)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(server, "create_app", lambda factory, cfg, store: (factory(), cfg))
    monkeypatch.setattr(server, "build_key_store_from_env", lambda _: None)
    monkeypatch.setattr(heat_engine, "HeatStreamingEngine", lambda cfg: ("heat4", cfg))
    monkeypatch.setattr(server, "RealStreamingEngine", lambda cfg: ("dicon", cfg))
    (engine_kind, engine), service = server.build_app_from_env()
    return engine_kind, engine, service


def test_readme_starts_heat4_by_default_and_names_the_rollback(monkeypatch):
    default, rollback = _readme_run_blocks()

    kind, engine, service = _build(monkeypatch, default)
    assert kind == "heat4" and service.max_sessions == 1
    assert engine.pipeline.prequant_artifact == default["DICON_HEAT4_ARTIFACT"]

    kind, engine, service = _build(monkeypatch, rollback)
    assert kind == "dicon" and rollback["DICON_ASR_ENGINE"] == "dicon"
    assert engine.pipeline.prequant_artifact == rollback["DICON_PREQUANT_ARTIFACT"]


@pytest.mark.parametrize("engine_name", ["heat4", "dicon"])
def test_compose_starts_the_selected_engine_on_its_cores(monkeypatch, engine_name):
    overrides = {"DICON_AUTH_HEADER": "Bearer " + "0" * 32}
    if engine_name == "dicon":
        overrides["DICON_ASR_ENGINE"] = "dicon"
    env, cpuset = _compose_env(overrides)

    kind, engine, service = _build(monkeypatch, env)

    assert kind == engine_name and service.max_sessions == 1
    artifact = "/models/heat4_int8" if kind == "heat4" else "/models/se_dicon_int8"
    assert engine.pipeline.prequant_artifact == artifact
    first, last = map(int, cpuset.split("-"))
    assert engine.pipeline.threads == last - first + 1


def _scripts():
    sys.path.insert(0, str(ROOT / "scripts"))
    import benchmark_overload
    import benchmark_service
    import reproduce_session_tail

    return benchmark_service, benchmark_overload, reproduce_session_tail


def _smoke_common_env() -> dict[str, str]:
    sbatch = (ROOT / "slurm" / "smoke_container.sbatch").read_text()
    block = sbatch.split("\nCOMMON_ENV=(\n", 1)[1].split("\n)\n", 1)[0]
    pairs = re.findall(r"^\s*-e (\w+)=(\S+)", block, re.M)
    return {name: value.replace('"$THREADS"', "8") for name, value in pairs}


def test_old_engine_harnesses_name_the_engine_they_measure(monkeypatch):
    # _build clears every DICON_ variable first, so a harness that inherited the
    # engine from the caller would get HEAT4 here and refuse to start.
    service, overload, tail = _scripts()
    args = SimpleNamespace(
        artifact="/models/se_dicon_int8",
        sortformer="/models/sortformer.nemo",
        threads=8,
        port=8765,
        max_sessions=4,
        max_rows=16,
        max_batch_rows=2,
    )
    harnesses = {
        "benchmark_service": (service.service_environment(args, args.port), 4),
        "benchmark_overload": (
            overload.arm_environment(args, {"threads": 8, "max_sessions": 3}),
            3,
        ),
        "reproduce_session_tail": (tail.live_environment(args, args.port), None),
        "smoke_container": (_smoke_common_env(), None),
    }
    for name, (env, sessions) in harnesses.items():
        kind, engine, built = _build(monkeypatch, env)
        assert kind == "dicon", name
        assert engine.pipeline.prequant_artifact == "/models/se_dicon_int8", name
        if sessions is not None:
            assert built.max_sessions == sessions, name
