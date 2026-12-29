"""Which functions did a fix change or add?

    python3t changed.py REPOSITORY BEFORE AFTER

check.py runs this inside the image of an entry, on the checkout made there, so that the
project's code stays in the machine. The source is read as text: nothing of the project
is imported or run. Comments and docstrings do not count.
"""

import ast
import copy
import json
import subprocess
import sys
from pathlib import Path

# Code that no user of the project runs.
SKIPPED_FOLDERS = {"benchmarks", "docs", "examples", "test", "tests", "testing"}


def is_source(path: str) -> bool:
    *folders, file = path.split("/")
    return (
        file.endswith(".py")
        and not SKIPPED_FOLDERS.intersection(folders)
        and not file.startswith("test_")
        and not file.endswith("_test.py")
        and file != "conftest.py"
    )


class Emptied(ast.NodeTransformer):
    """Empty nested definitions, so that a change counts for the innermost one."""

    def empty(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    ) -> ast.AST:
        node.body = [ast.Pass()]
        return node

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = empty


def shape(function: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    own = copy.deepcopy(function)
    body = own.body[1:] if ast.get_docstring(own) is not None else own.body
    own.body = [Emptied().visit(statement) for statement in body]
    return ast.dump(own)


def functions(source: str) -> dict[str, list[str]]:
    """The shape of every function, under the name Python gives it (co_qualname)."""
    found: dict[str, list[str]] = {}

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                name = prefix + child.name
                # A property's getter and setter share a name.
                found.setdefault(name, []).append(shape(child))
                walk(child, name + ".<locals>.")
            elif isinstance(child, ast.ClassDef):
                walk(child, prefix + child.name + ".")
            else:
                walk(child, prefix)

    walk(ast.parse(source), "")
    return found


def git(repository: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repository), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def read(repository: Path, commit: str, path: str) -> str:
    if git(repository, "ls-tree", "--name-only", commit, "--", path):
        return git(repository, "show", f"{commit}:{path}")
    return ""


def changed_files(repository: Path, before: str, after: str) -> list[str]:
    names = git(repository, "diff", "--name-only", "--no-renames", before, after)
    return names.splitlines()


def changed_functions(repository: Path, before: str, after: str) -> list[str]:
    changed = []
    for path in filter(is_source, changed_files(repository, before, after)):
        old = functions(read(repository, before, path))
        new = functions(read(repository, after, path))
        changed += [f"{path}::{name}" for name in new if old.get(name) != new[name]]
    return sorted(changed)


def main() -> None:
    repository, before, after = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    found = {
        "files": changed_files(repository, before, after),
        "functions": changed_functions(repository, before, after),
    }
    print(json.dumps(found))


if __name__ == "__main__":
    main()
