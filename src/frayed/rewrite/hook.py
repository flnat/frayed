"""Rewrites first-party modules when they are imported.

Test files and `conftest.py` belong to pytest, which rewrites them to explain failed
asserts. For those, both rewrites happen in one pass.
"""

import ast
import inspect
import sys
import sysconfig
from collections.abc import Sequence
from functools import cache
from importlib.machinery import ModuleSpec, SourceFileLoader
from pathlib import Path
from types import CodeType, ModuleType
from typing import Any

import pytest
from _pytest.assertion import rewrite as pytest_rewrite

from frayed import runtime
from frayed.core.events import Core, Starts
from frayed.rewrite.transform import rewrite


class Scope:
    """Decides which modules are analysed."""

    def __init__(self, root: Path, packages: Sequence[str]) -> None:
        self.root = root.resolve()
        self.packages = packages

    def includes(self, name: str, file: str) -> bool:
        if name.partition(".")[0] == "frayed":
            return False
        if self.packages:
            return any(name == p or name.startswith(f"{p}.") for p in self.packages)
        path = Path(file).resolve()
        return path.is_relative_to(self.root) and not _is_installed(path.parent)


@cache
def _is_installed(folder: Path) -> bool:
    """Whether `folder` is in a virtual environment or the standard library."""
    if folder.name == "site-packages" or (folder / "pyvenv.cfg").exists():
        return True
    if folder == Path(sysconfig.get_path("stdlib")).resolve():
        return True
    return folder.parent != folder and _is_installed(folder.parent)


class Loader(SourceFileLoader):
    core: Core

    def exec_module(self, module: ModuleType) -> None:
        # Compiled from source every time, so rewritten code never gets into a cache.
        # `get_code` stays as it is, because `runpy` runs its result elsewhere.
        path = self.get_filename(module.__name__)
        try:
            tree, sequences = self.rewritten(path)
            code: CodeType = compile(tree, path, "exec", dont_inherit=True)
            self.core.register(sequences)
        except Exception:
            # For a syntax error in user code, this raises the usual exception.
            self.unchanged(module)
            runtime.record_fault()
            return
        module.__dict__.update(runtime.HELPERS)
        exec(code, module.__dict__)

    def rewritten(self, path: str) -> tuple[ast.Module, dict[int, Starts]]:
        tree = ast.parse(self.get_data(path), path)
        return tree, rewrite(tree, path)

    def unchanged(self, module: ModuleType) -> None:
        """Import the module as it would be without frayed."""
        super().exec_module(module)


def can_rewrite_test_files() -> bool:
    """Whether pytest's assert rewriter, which is private, is as frayed knows it."""
    try:
        signature = inspect.signature(pytest_rewrite.rewrite_asserts)
    except AttributeError, TypeError, ValueError:
        return False
    return [(p.name, p.kind.name) for p in signature.parameters.values()] == [
        (name, "POSITIONAL_OR_KEYWORD")
        for name in ("mod", "source", "module_path", "config")
    ]


class TestFileLoader(Loader):
    """Loads a module that pytest would rewrite. Takes the place of pytest's loader."""

    # Not a test class, although pytest may think so where it is imported.
    __test__ = False

    pytest_loader: Any
    config: pytest.Config

    def rewritten(self, path: str) -> tuple[ast.Module, dict[int, Starts]]:
        source = self.get_data(path)
        tree = ast.parse(source, path)
        sequences = rewrite(
            tree,
            path,
            lambda tree: pytest_rewrite.rewrite_asserts(
                tree, source, path, self.config
            ),
        )
        # pytest warns about modules that were imported without its loader.
        getattr(self.pytest_loader, "_rewritten_names", {})[self.name] = Path(path)
        return tree, sequences

    def unchanged(self, module: ModuleType) -> None:
        self.pytest_loader.exec_module(module)


class Finder:
    """Asks the other finders, then swaps the loader of modules in scope."""

    def __init__(self, scope: Scope, core: Core, config: pytest.Config) -> None:
        self.scope = scope
        self.core = core
        self.config = config
        self.analysed: set[str] = set()
        self.can_rewrite_test_files = can_rewrite_test_files()
        # Test files in scope that are left to pytest.
        self.skipped: set[str] = set()

    def find_spec(
        self,
        name: str,
        path: Sequence[str] | None = None,
        target: ModuleType | None = None,
    ) -> ModuleSpec | None:
        for finder in list(sys.meta_path):
            find = getattr(finder, "find_spec", None)
            if finder is self or find is None:
                continue
            spec: ModuleSpec | None = find(name, path, target)
            if spec is not None:
                self.take_over(name, spec)
                return spec
        return None

    def take_over(self, name: str, spec: ModuleSpec) -> None:
        try:
            if loader := self.loader(name, spec):
                loader.core = self.core
                spec.loader = loader
                self.analysed.add(name)
        except Exception:
            runtime.record_fault()

    def loader(self, name: str, spec: ModuleSpec) -> Loader | None:
        """Return the loader that should import the module instead, if any."""
        found = spec.loader
        if type(found) is SourceFileLoader:
            if self.scope.includes(name, found.path):
                return Loader(found.name, found.path)
        # pytest's loader, whatever its class is called.
        elif type(found).__module__ == pytest_rewrite.__name__ and spec.origin:
            if not self.scope.includes(name, spec.origin):
                return None
            if not self.can_rewrite_test_files:
                self.skipped.add(name)
                return None
            loader = TestFileLoader(name, spec.origin)
            loader.pytest_loader, loader.config = found, self.config
            return loader
        return None

    def imported_too_early(self) -> list[str]:
        """Modules in scope that can't be rewritten any more."""
        return sorted(
            name
            for name, module in list(sys.modules.items())
            if name != "__main__"
            and isinstance(file := getattr(module, "__file__", None), str)
            and file.endswith(".py")
            and self.scope.includes(name, file)
        )
