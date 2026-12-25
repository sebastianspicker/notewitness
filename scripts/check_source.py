#!/usr/bin/env python3
"""Compile every package module in memory and check the documented import rules."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src"
PACKAGE = "notewitness"
# A package may import itself and every package before it.
ORDER = ("core", "projects", "analysis", "lessons", "workbench", "interfaces")
ROOT_MODULES = {
    "__init__": frozenset(),
    "__main__": frozenset({"interfaces"}),
    "evidence": frozenset({"core", "projects"}),
}
CORE_FORBIDDEN = frozenset(
    {"http", "io", "os", "pathlib", "shutil", "socket", "sqlite3", "subprocess", "tempfile", "urllib"}
)
LAUNCHER = "notewitness.analysis.local_tools.launcher"


def imported_names(tree: ast.AST, package: str) -> list[tuple[int, str]]:
    names: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = importlib.util.resolve_name("." * node.level + base, package)
            names.extend((node.lineno, f"{base}.{alias.name}") for alias in node.names)
    return names


def allowed_packages(parts: tuple[str, ...]) -> frozenset[str]:
    if parts[0] in ORDER:
        return frozenset(ORDER[: ORDER.index(parts[0]) + 1])
    return ROOT_MODULES.get(parts[0], frozenset())


def _is_module(parts: list[str]) -> bool:
    path = SOURCE.joinpath(*parts)
    return path.is_dir() or path.with_suffix(".py").is_file()


def problems_in(module: str, package: str, text: str) -> list[str]:
    """Return ``line: problem`` texts for one module of the package."""
    tree = ast.parse(text)
    parts = tuple(module.split(".")[1:]) or ("__init__",)
    allowed = allowed_packages(parts)
    problems: list[str] = []
    for line, name in imported_names(tree, package):
        target = name.split(".")
        if target[0] != PACKAGE:
            if parts[0] == "core" and target[0] in CORE_FORBIDDEN:
                problems.append(f"{line}: core must not import {target[0]}")
            continue
        if module == LAUNCHER:
            problems.append(f"{line}: the launcher must not import {PACKAGE}")
        if len(target) > 1 and target[1] in ORDER and target[1] not in allowed:
            problems.append(f"{line}: {parts[0]} must not import {target[1]}")
        for index, component in enumerate(target[1:], start=1):
            owner = ".".join(target[:index])
            is_module = index < len(target) - 1 or _is_module(target)
            if is_module and component.startswith("_") and package != owner and not package.startswith(owner + "."):
                problems.append(f"{line}: {'.'.join(target[: index + 1])} is private to {owner}")
    if parts[0] == "core":
        problems.extend(
            f"{node.lineno}: core must not call open()"
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "open"
        )
    return problems


def main() -> int:
    failures: list[str] = []
    paths = sorted((SOURCE / PACKAGE).rglob("*.py"))
    for path in paths:
        relative = path.relative_to(SOURCE)
        dotted = ".".join(relative.with_suffix("").parts)
        package = ".".join(relative.parts[:-1])
        text = path.read_text(encoding="utf-8")
        try:
            compile(text, str(relative), "exec", dont_inherit=True)
            if dotted == LAUNCHER:
                # An older system Python may run this file.
                ast.parse(text, feature_version=(3, 9))
        except SyntaxError as exc:
            failures.append(f"{relative}:{exc.lineno}: {exc.msg}")
            continue
        module = dotted.removesuffix(".__init__")
        failures.extend(f"{relative}:{problem}" for problem in problems_in(module, package, text))
    if failures or not paths:
        print("Source check failed:", *failures, sep="\n- ", file=sys.stderr)
        return 1
    print(f"Source check passed: {len(paths)} modules.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
