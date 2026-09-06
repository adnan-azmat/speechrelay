"""The benchmark must pin the SERVICE, not the driver, to the model cores.

Regression test for the defect measured on Slurm job 5764 (2026-08-30, node01):
`benchmark_mt_layouts.sbatch` wrapped the DRIVER in `taskset -c <model cores>`
and started the service as an unpinned child, so the child inherited the
driver's mask and the eight CPUs the script reserved for drivers were measured
at 0.0% busy. Every driver then competed with a 97%-saturated service, and
sessions died with `1011 keepalive ping timeout` -- a signature that is
indistinguishable from a genuine worker collapse, which is why this must not
regress silently.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
_SLURM_DIR = Path(__file__).resolve().parents[1] / "slurm"
_SBATCH = _SLURM_DIR / "benchmark_mt_layouts.sbatch"

# slurm/ is excluded from the container build context (.dockerignore), while
# tests/ is COPY'd in, so these tests run in the image with no files to read.
# Skip on a MISSING DIRECTORY only: if it is present, a missing file is a real
# regression and must still fail.
requires_repo_slurm = pytest.mark.skipif(
    not _SLURM_DIR.is_dir(),
    reason="slurm/ is not present (packaged image, not a source checkout)",
)


def _load_benchmark_service():
    path = _SCRIPTS / "benchmark_service.py"
    spec = importlib.util.spec_from_file_location("benchmark_service_under_test", path)
    module = importlib.util.module_from_spec(spec)
    # Registering before exec is not optional: without it `@dataclass` inside
    # the module resolves against a module that is not in `sys.modules` yet and
    # breaks. This repo has been bitten by exactly that omission before.
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # pragma: no cover - dependency-driven skip
        sys.modules.pop(spec.name, None)
        pytest.skip(f"benchmark_service.py is not importable here: {exc!r}")
    return module


def test_service_command_pins_the_service_when_cpus_are_given():
    module = _load_benchmark_service()
    argv = module.service_command("28,29", executable="/usr/bin/python3")
    assert argv[:3] == ["taskset", "-c", "28,29"]
    assert argv[3:] == ["/usr/bin/python3", "-m", "dicon_serve.service.server"]


def test_service_command_inherits_when_no_cpus_are_given():
    module = _load_benchmark_service()
    for value in (None, ""):
        argv = module.service_command(value, executable="/usr/bin/python3")
        assert argv == ["/usr/bin/python3", "-m", "dicon_serve.service.server"], value


def test_benchmark_service_exposes_the_service_cpus_flag():
    source = (_SCRIPTS / "benchmark_service.py").read_text()
    assert '"--service-cpus"' in source


@requires_repo_slurm
def test_sbatch_pins_the_service_to_the_model_cores():
    """The real launch must pass the model mask through --service-cpus."""
    source = _SBATCH.read_text()
    launch = source.split("print_command() {", 1)[1].split("\n}\n", 1)[1]
    assert '--service-cpus "$mask"' in launch


@requires_repo_slurm
def test_sbatch_does_not_pin_the_driver_to_the_model_cores():
    """`taskset -c "$mask"` on the driver is the defect itself."""
    source = _SBATCH.read_text()
    assert 'taskset -c "$mask"' not in source
    assert "taskset -c %q env" not in source


@requires_repo_slurm
def test_sbatch_places_drivers_on_the_cpus_beyond_the_model_cores():
    source = _SBATCH.read_text()
    assert "driver_group() {" in source
    body = source.split("driver_group() {", 1)[1].split("}", 1)[0]
    # The reserved CPUs are exactly the allocation past MODEL_CORES.
    assert "MODEL_CORES" in body
    assert "ALLOCATED_CPUS" in body
    assert re.search(r"driver_mask=\$\(driver_group\)", source)
    assert re.search(r'driver_prefix=\(taskset -c "\$driver_mask"\)', source)


@requires_repo_slurm
def test_sbatch_tolerates_an_allocation_with_no_spare_cpus():
    """A fixed 16-core host has no driver cores; it must still launch."""
    source = _SBATCH.read_text()
    assert 'if [ -n "$driver_mask" ]; then driver_prefix=(taskset -c "$driver_mask"); fi' in source
    assert "driver_prefix=()" in source
