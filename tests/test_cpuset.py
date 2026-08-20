"""Whole-core selection and the pin-before-torch entry point (SR-014).

Fast tier: no model, no network, no sleeps. CPU topology is supplied as sysfs
*fixture directories* under `tmp_path`, so the SMT and dual-socket branches are
exercised on a machine that has neither. That substitution is the whole reason
`cpuset.py` takes a `sysfs_root` parameter.

Honest limit, recorded here because it is easy to forget: the SMT-collapsing
branch is exercised by nothing but these unit tests. Every cluster `defq` node
is SMT-off and the AMD `Fasv6`/`Fasv7` SKUs ship SMT-disabled, so no real run in
this project has ever taken that path.
"""

import os
import subprocess
import sys
import textwrap

import pytest

from dicon_serve.service.cpuset import (
    MIN_WHOLE_CORES,
    CoreSelection,
    CpuSelectionError,
    available_cores,
    select_cores,
)


def make_sysfs(root, layout):
    """Write a fake `/sys/devices/system/cpu` tree.

    `layout` maps cpu id -> (physical_package_id, core_id).
    """
    for cpu, (package, core) in layout.items():
        topology = root / f"cpu{cpu}" / "topology"
        topology.mkdir(parents=True)
        (topology / "physical_package_id").write_text(f"{package}\n")
        (topology / "core_id").write_text(f"{core}\n")
    return str(root)


# One socket, SMT off: cpu N is core N.
SMT_OFF_8 = {cpu: (0, cpu) for cpu in range(8)}

# One socket, SMT on: cpus 0..3 are cores 0..3, cpus 4..7 are their siblings.
SMT_ON_8 = {**{cpu: (0, cpu) for cpu in range(4)},
            **{cpu + 4: (0, cpu) for cpu in range(4)}}

# Two sockets, SMT off, and core_id RESTARTS at 0 on the second package. This
# is the case that `core_id` alone gets wrong.
DUAL_SOCKET_8 = {**{cpu: (0, cpu) for cpu in range(4)},
                 **{cpu + 4: (1, cpu) for cpu in range(4)}}


def test_smt_off_single_socket_picks_requested_width(tmp_path):
    sysfs = make_sysfs(tmp_path, SMT_OFF_8)
    selection = select_cores(4, allowed=set(range(8)), sysfs_root=sysfs)
    assert selection.cpus == (0, 1, 2, 3)
    assert selection.width == 4
    assert selection.available == 8
    assert selection.requested is True


def test_smt_on_collapses_siblings_to_one_core(tmp_path):
    sysfs = make_sysfs(tmp_path, SMT_ON_8)
    # Eight allowed CPUs, but only four physical cores exist.
    selection = select_cores(4, allowed=set(range(8)), sysfs_root=sysfs)
    assert selection.available == 4
    assert selection.cpus == (0, 1, 2, 3)          # never a sibling pair
    assert selection.cores == ((0, 0), (0, 1), (0, 2), (0, 3))


def test_smt_on_two_sibling_cpus_are_one_core_not_two(tmp_path):
    sysfs = make_sysfs(tmp_path, SMT_ON_8)
    # cpus 0 and 4 are the two threads of core 0. That is ONE whole core, which
    # is below the floor, so asking for two threads there must fail closed.
    with pytest.raises(CpuSelectionError) as excinfo:
        select_cores(2, allowed={0, 4}, sysfs_root=sysfs)
    assert "1 whole core" in str(excinfo.value)


def test_dual_socket_duplicate_core_ids_stay_distinct(tmp_path):
    sysfs = make_sysfs(tmp_path, DUAL_SOCKET_8)
    # cpu 0 is (package 0, core 0); cpu 4 is (package 1, core 0). Keying on
    # core_id alone would fold these into one core and hand back a 1-core
    # worker. The pair keeps them separate.
    selection = select_cores(2, allowed={0, 4}, sysfs_root=sysfs)
    assert selection.available == 2
    assert selection.cpus == (0, 4)
    assert selection.cores == ((0, 0), (1, 0))


def test_dual_socket_orders_by_package_then_core(tmp_path):
    sysfs = make_sysfs(tmp_path, DUAL_SOCKET_8)
    selection = select_cores(4, allowed=set(range(8)), sysfs_root=sysfs)
    # No NUMA policy: plain (package, core, cpu) order, which fills package 0
    # first purely because it sorts first.
    assert selection.cpus == (0, 1, 2, 3)
    assert selection.cores == ((0, 0), (0, 1), (0, 2), (0, 3))


def test_allowance_narrower_than_requested_raises(tmp_path):
    sysfs = make_sysfs(tmp_path, SMT_OFF_8)
    with pytest.raises(CpuSelectionError) as excinfo:
        select_cores(16, allowed={0, 1, 2, 3}, sysfs_root=sysfs)
    message = str(excinfo.value)
    assert "16" in message and "only 4" in message      # names both numbers


def test_fewer_than_two_whole_cores_raises(tmp_path):
    sysfs = make_sysfs(tmp_path, SMT_OFF_8)
    with pytest.raises(CpuSelectionError) as excinfo:
        select_cores(allowed={3}, sysfs_root=sysfs)
    message = str(excinfo.value)
    assert "28.36" in message                            # cites the measurement
    assert "DICON_CPU_PIN=off" in message                # names the bypass


def test_width_below_floor_raises(tmp_path):
    sysfs = make_sysfs(tmp_path, SMT_OFF_8)
    with pytest.raises(CpuSelectionError):
        select_cores(1, allowed=set(range(8)), sysfs_root=sysfs)


def test_empty_allowance_raises(tmp_path):
    sysfs = make_sysfs(tmp_path, SMT_OFF_8)
    with pytest.raises(CpuSelectionError):
        select_cores(2, allowed=set(), sysfs_root=sysfs)


def test_missing_topology_directory_raises(tmp_path):
    sysfs = make_sysfs(tmp_path, SMT_OFF_8)
    # A kernel or container without topology exported at all.
    with pytest.raises(CpuSelectionError) as excinfo:
        select_cores(2, allowed={0, 1}, sysfs_root=str(tmp_path / "absent"))
    message = str(excinfo.value)
    assert "topology" in message                          # names the path
    assert "DICON_CPU_PIN=off" in message
    assert sysfs                                          # fixture really built


def test_unparsable_topology_raises(tmp_path):
    sysfs = make_sysfs(tmp_path, SMT_OFF_8)
    (tmp_path / "cpu1" / "topology" / "core_id").write_text("banana\n")
    with pytest.raises(CpuSelectionError) as excinfo:
        select_cores(2, allowed={0, 1}, sysfs_root=sysfs)
    assert "banana" in str(excinfo.value)


def test_non_contiguous_allowance(tmp_path):
    sysfs = make_sysfs(tmp_path, SMT_OFF_8)
    # What `--cpuset-cpus 1,3,5,7` looks like from inside the container.
    selection = select_cores(3, allowed={1, 3, 5, 7}, sysfs_root=sysfs)
    assert selection.cpus == (1, 3, 5)
    assert selection.available == 4


def test_width_unset_is_derived_from_the_allowance(tmp_path):
    sysfs = make_sysfs(tmp_path, SMT_OFF_8)
    selection = select_cores(None, allowed={2, 3, 4}, sysfs_root=sysfs)
    assert selection.cpus == (2, 3, 4)
    assert selection.width == 3
    assert selection.requested is False


def test_width_unset_on_smt_derives_cores_not_threads(tmp_path):
    sysfs = make_sysfs(tmp_path, SMT_ON_8)
    selection = select_cores(None, allowed=set(range(8)), sysfs_root=sysfs)
    # Eight allowed CPUs, four physical cores: the derived width is 4, not 8.
    # Deriving 8 would oversubscribe every core two-to-one.
    assert selection.width == 4


def test_available_cores_reports_first_cpu_per_core(tmp_path):
    sysfs = make_sysfs(tmp_path, SMT_ON_8)
    cores = available_cores({4, 5, 6, 7}, sysfs_root=sysfs)
    # Only the sibling half is allowed; each core's first ALLOWED cpu is used.
    assert cores == [((0, 0), 4), ((0, 1), 5), ((0, 2), 6), ((0, 3), 7)]


def test_selection_is_a_frozen_record(tmp_path):
    sysfs = make_sysfs(tmp_path, SMT_OFF_8)
    selection = select_cores(2, allowed={0, 1}, sysfs_root=sysfs)
    assert isinstance(selection, CoreSelection)
    with pytest.raises(Exception):
        selection.cpus = (0,)


def test_min_whole_cores_is_two():
    # Guards the measured floor against a well-meaning edit: 1-core workers were
    # measured at 28.36 s lag p99 with dropped connections.
    assert MIN_WHOLE_CORES == 2


# --------------------------------------------------------------------------
# entrypoint
# --------------------------------------------------------------------------


def test_entrypoint_does_not_import_torch():
    """The pinning path must be torch-free.

    `import torch` under the image's baked OMP_PROC_BIND=close collapses the
    affinity mask to one CPU and it cannot be widened again. If either module
    ever grows a torch import, pinning would run against an allowance of one
    core and silently configure a 1-core worker.
    """
    program = textwrap.dedent(
        """
        import sys
        import dicon_serve.service.cpuset
        import dicon_serve.service.entrypoint
        assert "torch" not in sys.modules, sorted(
            m for m in sys.modules if m.startswith("torch")
        )
        print("clean")
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", program],
        capture_output=True,
        text=True,
        # -S is not used: the venv's site-packages must stay importable.
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "clean" in result.stdout


def test_configure_cpu_affinity_off_is_a_no_op(monkeypatch, capsys):
    from dicon_serve.service.entrypoint import configure_cpu_affinity

    before = os.sched_getaffinity(0)
    env = {"DICON_CPU_PIN": "off", "DICON_THREADS": "16"}
    assert configure_cpu_affinity(env) is None
    assert env["DICON_THREADS"] == "16"          # untouched
    assert os.sched_getaffinity(0) == before     # nothing pinned
    assert "cpu_pin_disabled" in capsys.readouterr().out


def test_configure_cpu_affinity_rejects_unknown_mode():
    from dicon_serve.service.entrypoint import configure_cpu_affinity

    with pytest.raises(CpuSelectionError):
        configure_cpu_affinity({"DICON_CPU_PIN": "yes-please"})


def test_configure_cpu_affinity_rejects_non_integer_threads():
    from dicon_serve.service.entrypoint import configure_cpu_affinity

    with pytest.raises(CpuSelectionError) as excinfo:
        configure_cpu_affinity({"DICON_THREADS": "sixteen"})
    assert "DICON_THREADS" in str(excinfo.value)


def test_configure_cpu_affinity_pins_and_aligns_thread_vars(capsys):
    """Real pinning, on whatever this host actually allows.

    Narrowed to MIN_WHOLE_CORES so it works on a 2-core CI box and a 56-core
    node alike, and the original mask is restored afterwards.
    """
    from dicon_serve.service.entrypoint import configure_cpu_affinity

    original = os.sched_getaffinity(0)
    try:
        available = len(available_cores(set(original)))
    except CpuSelectionError:
        pytest.skip("host topology is not readable from sysfs")
    if available < MIN_WHOLE_CORES:
        pytest.skip(f"host allows only {available} whole core(s)")

    env = {"DICON_THREADS": str(MIN_WHOLE_CORES)}
    try:
        selection = configure_cpu_affinity(env)
        assert selection is not None
        assert selection.width == MIN_WHOLE_CORES
        assert os.sched_getaffinity(0) == set(selection.cpus)
        # One number, three variables: the DEPLOYMENT.md rule that threads,
        # OMP_NUM_THREADS and MKL_NUM_THREADS must agree becomes enforced
        # rather than merely documented.
        assert env["DICON_THREADS"] == str(MIN_WHOLE_CORES)
        assert env["OMP_NUM_THREADS"] == str(MIN_WHOLE_CORES)
        assert env["MKL_NUM_THREADS"] == str(MIN_WHOLE_CORES)
    finally:
        os.sched_setaffinity(0, original)

    logged = capsys.readouterr().out
    assert "cpu_pin_applied" in logged
    assert '"width_source":"DICON_THREADS"' in logged


def test_configure_cpu_affinity_derives_width_when_unset(capsys):
    from dicon_serve.service.entrypoint import configure_cpu_affinity

    original = os.sched_getaffinity(0)
    try:
        available = len(available_cores(set(original)))
    except CpuSelectionError:
        pytest.skip("host topology is not readable from sysfs")
    if available < MIN_WHOLE_CORES:
        pytest.skip(f"host allows only {available} whole core(s)")

    env: dict = {}
    try:
        selection = configure_cpu_affinity(env)
        assert selection is not None
        # Derived from the ALLOWANCE, not from server.py's hard-coded 16.
        assert selection.width == available
        assert env["DICON_THREADS"] == str(available)
    finally:
        os.sched_setaffinity(0, original)

    assert '"width_source":"derived"' in capsys.readouterr().out


def test_console_script_points_at_the_entrypoint():
    """The pin must not be bypassable by the image's ENTRYPOINT.

    docker/Dockerfile runs `dicon-serve-api`, so that console script is the
    only thing standing between the container and an unpinned worker.
    """
    import pathlib

    pyproject = pathlib.Path(__file__).resolve().parents[1] / "pyproject.toml"
    text = pyproject.read_text()
    assert 'dicon-serve-api = "dicon_serve.service.entrypoint:main"' in text


def test_server_main_is_still_callable_directly():
    """`python -m dicon_serve.service.server` must keep working."""
    from dicon_serve.service import server

    assert callable(server.main)
