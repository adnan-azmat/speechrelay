"""Guard that every environment-config parser is wired or deliberately declared."""

from __future__ import annotations

import ast
from pathlib import Path

from dicon_serve.service import config


DELIBERATELY_UNWIRED = {
    "resume_config_from_env": (
        "Issue #81 defers session resume because detached sessions use worker slots."
    ),
    "content_config_from_env": (
        "Issue #83 keeps recording unwired while privacy issues #46/#47 remain open."
    ),
}


def _config_parser_names(source: str) -> set[str]:
    """Return module-level environment-config parser names from config source."""
    tree = ast.parse(source)
    return {
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name.endswith("_config_from_env")
    }


def _called_names(function: ast.FunctionDef) -> set[str]:
    """Return direct simple-name calls in one function, excluding nested functions."""
    # Deliberately exclude closures: calls only reachable through one are not counted, so the
    # guard errs toward a loud false alarm rather than silently accepting dead configuration.

    class CallVisitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.names: set[str] = set()

        def visit_Call(self, node: ast.Call) -> None:
            if isinstance(node.func, ast.Name):
                self.names.add(node.func.id)
            self.generic_visit(node)

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            return

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            return

        def visit_Lambda(self, node: ast.Lambda) -> None:
            return

    visitor = CallVisitor()
    for statement in function.body:
        visitor.visit(statement)
    return visitor.names


def _reachable_called_names(source: str, entrypoint: str = "build_app_from_env") -> set[str]:
    """Follow calls among module-level server functions from ``entrypoint``."""
    tree = ast.parse(source)
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    pending = [entrypoint]
    visited: set[str] = set()
    called: set[str] = set()

    while pending:
        name = pending.pop()
        if name in visited or name not in functions:
            continue
        visited.add(name)
        names = _called_names(functions[name])
        called.update(names)
        pending.extend(names & functions.keys())
    return called


def _assert_parser_reachability(
    config_source: str, server_source: str, deliberately_unwired: dict[str, str]
) -> None:
    parsers = _config_parser_names(config_source)
    reachable = _reachable_called_names(server_source)
    unwired = set(deliberately_unwired)

    undeclared = parsers - reachable - unwired
    assert not undeclared, (
        "Environment config parser(s) are neither reachable from build_app_from_env nor "
        "deliberately declared: "
        f"{sorted(undeclared)}. Wire them into build_app_from_env or declare them here "
        "with a reason."
    )

    stale_declarations = reachable & unwired
    assert not stale_declarations, (
        "Reachable environment config parser(s) are still listed in DELIBERATELY_UNWIRED: "
        f"{sorted(stale_declarations)}. Remove the stale declaration."
    )

    ghosts = unwired - parsers
    assert not ghosts, (
        "DELIBERATELY_UNWIRED names no parser in config.py: "
        f"{sorted(ghosts)}. Remove the ghost declaration."
    )


def _real_sources() -> tuple[str, str]:
    config_path = Path(config.__file__)
    return (
        config_path.read_text(encoding="utf-8"),
        config_path.with_name("server.py").read_text(encoding="utf-8"),
    )


def test_all_config_parsers_are_reachable_or_deliberately_unwired():
    config_source, server_source = _real_sources()

    _assert_parser_reachability(config_source, server_source, DELIBERATELY_UNWIRED)


def test_unreachable_undeclared_parser_fails_with_wiring_message():
    config_source, server_source = _real_sources()
    config_copy = config_source + "\n\ndef something_config_from_env(env):\n    return {}\n"

    try:
        _assert_parser_reachability(config_copy, server_source, DELIBERATELY_UNWIRED)
    except AssertionError as exc:
        assert str(exc).splitlines()[0] == (
            "Environment config parser(s) are neither reachable from build_app_from_env nor "
            "deliberately declared: ['something_config_from_env']. Wire them into "
            "build_app_from_env or declare them here with a reason."
        )
    else:
        raise AssertionError("Expected an unreachable undeclared parser to fail the guard.")


def test_removed_host_slot_call_fails_with_wiring_message():
    config_source, server_source = _real_sources()
    server_copy = server_source.replace(
        "host_slot_config_from_env(\n", "removed_host_slot_config_from_env(\n", 1
    )

    try:
        _assert_parser_reachability(config_source, server_copy, DELIBERATELY_UNWIRED)
    except AssertionError as exc:
        assert str(exc).splitlines()[0] == (
            "Environment config parser(s) are neither reachable from build_app_from_env nor "
            "deliberately declared: ['host_slot_config_from_env']. Wire them into "
            "build_app_from_env or declare them here with a reason."
        )
    else:
        raise AssertionError("Expected removing the host-slot call to fail the guard.")


def test_reachable_parser_with_stale_declaration_fails_with_stale_message():
    config_source, server_source = _real_sources()
    declarations = {**DELIBERATELY_UNWIRED, "host_slot_config_from_env": "Test stale."}

    try:
        _assert_parser_reachability(config_source, server_source, declarations)
    except AssertionError as exc:
        assert str(exc).splitlines()[0] == (
            "Reachable environment config parser(s) are still listed in DELIBERATELY_UNWIRED: "
            "['host_slot_config_from_env']. Remove the stale declaration."
        )
    else:
        raise AssertionError("Expected a stale declaration to fail the guard.")


def test_ghost_deliberately_unwired_parser_fails_with_ghost_message():
    config_source, server_source = _real_sources()
    declarations = {**DELIBERATELY_UNWIRED, "missing_config_from_env": "Test ghost."}

    try:
        _assert_parser_reachability(config_source, server_source, declarations)
    except AssertionError as exc:
        assert str(exc).splitlines()[0] == (
            "DELIBERATELY_UNWIRED names no parser in config.py: ['missing_config_from_env']. "
            "Remove the ghost declaration."
        )
    else:
        raise AssertionError("Expected a ghost declaration to fail the guard.")
