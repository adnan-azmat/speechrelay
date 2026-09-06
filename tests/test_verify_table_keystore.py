"""Guard rails for the real-Azure TableKeyStore verification harness (SR-102).

Fast tier only: no network and no Azure SDK, which is not installed in this
environment. What is under test is everything the harness must get right
BEFORE it is allowed to touch a real account: the refuse-by-default endpoint
guard, the production-table-name guard, the generated table name, credential
redaction, the gate accounting, and the property that importing the harness
never requires ``azure.*`` (the SDK import is lazy, inside ``main``).
"""

import builtins
import importlib.util
import sys
from pathlib import Path

import pytest

from dicon_serve.service.keystore import _ALPHABET

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "verify_table_keystore.py"
_SCRIPT_SPEC = importlib.util.spec_from_file_location("verify_table_keystore", _SCRIPT_PATH)
assert _SCRIPT_SPEC is not None and _SCRIPT_SPEC.loader is not None
harness = importlib.util.module_from_spec(_SCRIPT_SPEC)
sys.modules[_SCRIPT_SPEC.name] = harness
_SCRIPT_SPEC.loader.exec_module(harness)


def _block_azure_imports(monkeypatch):
    """Make every azure.* import fail, deterministically, in any environment."""
    real_import = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name == "azure" or name.startswith("azure."):
            raise ImportError(f"No module named {name!r}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked)


def test_importing_the_harness_requires_no_azure_sdk():
    # This file's module-level load already succeeded in an environment where
    # `import azure` itself fails, so the harness manifestly does not need the
    # SDK at import time; additionally assert nothing registered it.
    assert _SCRIPT_PATH.exists()
    assert not any(name == "azure" or name.startswith("azure.") for name in sys.modules)


def test_no_endpoint_exits_2_with_a_one_line_explanation(capsys):
    assert harness.main([], env={}) == 2
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert "--endpoint" in lines[0]
    assert "DICON_VERIFY_TABLE_ENDPOINT" in lines[0]


def test_refuses_the_production_table_name(capsys):
    rc = harness.main(
        ["--endpoint", "https://acct.table.core.windows.net", "--table-name", "apikeys"], env={}
    )
    out = capsys.readouterr().out
    assert rc == 2
    assert "apikeys" in out


def test_default_table_name_is_apikeysverify_plus_a_suffix():
    prefix = "apikeysverify"
    name = harness.default_table_name()
    assert name.startswith(prefix)
    suffix = name[len(prefix) :]
    assert len(suffix) == 8
    assert all(char in _ALPHABET for char in suffix)
    assert harness.default_table_name() != name


@pytest.mark.parametrize(
    "argv, env",
    [
        ([], {"DICON_VERIFY_TABLE_ENDPOINT": "https://acct.table.core.windows.net"}),
        (["--endpoint", "https://acct.table.core.windows.net"], {}),
    ],
)
def test_with_an_endpoint_the_run_reaches_the_sdk_gate_and_exits_3(monkeypatch, capsys, argv, env):
    # Both the flag and the env fallback must resolve the endpoint (exit 2 is
    # behind us), and a missing SDK must then be a clear exit 3, not a traceback.
    _block_azure_imports(monkeypatch)
    assert harness.main(argv, env=env) == 3
    out = capsys.readouterr().out
    assert "azure-data-tables" in out
    assert "THROWAWAY" in out


def test_redact_strips_credential_shaped_material_and_leaves_the_rest_readable():
    url = (
        "https://acct.table.core.windows.net/apikeysverifyabcd2345"
        "?sv=2024-08-04&se=2026-08-30T00%3A00Z&sr=t&sp=r"
        "&sig=AbC123xYzSecret%2Fmore"
    )
    token = "srk_" + "a" * 16 + "_" + "b" * 32
    guid = "01234567-89ab-cdef-0123-456789abcdef"
    text = (
        f"Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secret-part {url} "
        f"AccountKey=base64secret== tenant {guid} key {token}"
    )
    out = harness._redact(text)
    for sensitive in (
        "AbC123xYzSecret",
        "eyJhbGciOiJIUzI1NiJ9.secret-part",
        "base64secret",
        guid,
        "b" * 32,
        "2024-08-04",
    ):
        assert sensitive not in out
    assert "https://acct.table.core.windows.net/apikeysverifyabcd2345" in out
    assert "Authorization:" in out


def test_redact_leaves_innocent_text_untouched():
    text = "table apikeysverifyabcd2345 holds 12 entities for key abcd2345efgh67ij"
    assert harness._redact(text) == text


def test_gate_accounting_exits_zero_only_when_every_gate_passed():
    assert harness.exit_code([("PASS", "one"), ("PASS", "two")]) == 0
    assert harness.exit_code([("PASS", "one"), ("FAIL", "two")]) != 0
    assert harness.exit_code([("FAIL", "one")]) != 0
    assert harness.exit_code([("PASS", "one"), ("SKIP", "two")]) != 0
    assert harness.exit_code([]) != 0


def test_parse_args_defaults_and_flags():
    args = harness.parse_args([])
    assert args.endpoint is None
    assert args.table_name is None
    assert args.keep is False
    assert args.prove_race is False
    args = harness.parse_args(
        ["--endpoint", "https://e", "--table-name", "t", "--keep", "--prove-race"]
    )
    assert args.endpoint == "https://e"
    assert args.table_name == "t"
    assert args.keep is True
    assert args.prove_race is True
