"""The documented ways to start the service must configure a worker that starts (#289).

README's commands and compose.yaml once set only the old engine's artifacts after
HEAT4 became the default, so a new operator's worker refused to start.
"""

import os
import re
from pathlib import Path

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
