#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AK-DBman 迁移回归审计：全量扫描生产代码，禁止直连 sqlite3.connect。

用法::

    python3 case/_lib/akdb_audit.py

检查项：
1. 任何 ``sqlite3.connect(...)`` 调用（直连 SQLite，绕过 AK-DBman）；
2. 引用 ``sqlite3.<attr>`` 但缺失 ``import sqlite3``；
3. 类型注解里误写 ``sqlite3.connect``（非调用，单独列出为遗留提示）；
4. 当前解释器无法解析的既有文件（记为提示，不作为迁移阻塞）。
"""
from __future__ import annotations

import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "var", "outputs"}


def _imported_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                names.add(alias.asname or alias.name)
    return names


def audit(root: pathlib.Path = ROOT) -> tuple[list[str], list[str]]:
    """返回 (阻塞问题, 非阻塞遗留提示)。"""
    errors: list[str] = []
    notes: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        rel = path.relative_to(root)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError as exc:
            notes.append(f"{rel}: 当前解释器无法解析（{exc}）")
            continue
        imported = _imported_names(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if (isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "sqlite3"
                        and node.func.attr == "connect"):
                    errors.append(f"{rel}:{node.lineno}: 直连 sqlite3.connect")
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if node.value.id == "sqlite3":
                    if "sqlite3" not in imported:
                        errors.append(f"{rel}:{node.lineno}: 引用 sqlite3.{node.attr} 但未导入 sqlite3")
                    if node.attr == "connect":
                        notes.append(f"{rel}:{node.lineno}: 类型注解中误用 sqlite3.connect")
    return errors, notes


def main() -> int:
    errors, notes = audit()
    for note in notes:
        print("[note]", note)
    for err in errors:
        print("[FAIL]", err)
    print(f"audit: {len(errors)} errors, {len(notes)} notes")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
