"""Rewrites first-party modules when they are imported."""

import ast
import sys
import sysconfig
from collections.abc import Sequence
from functools import cache
from importlib.machinery import ModuleSpec, SourceFileLoader
from pathlib import Path
from types import CodeType, ModuleType

from frayed import runtime
from frayed.core.events import Core
from frayed.rewrite.transform import PLACE, rewrite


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
            tree = ast.parse(self.get_data(path), path)
            sequences = rewrite(tree, path)
            code: CodeType = compile(tree, path, "exec", dont_inherit=True)
            self.core.register(sequences)
        except Exception:
            # For a syntax error in user code, this raises the usual exception.
            super().exec_module(module)
            runtime.record_fault()
            return
        module.__dict__[PLACE] = runtime.Place
        exec(code, module.__dict__)


class Finder:
    """Asks the other finders, then swaps the loader of modules in scope.

    Test files belong to pytest's own loader and are left alone.
    """

    def __init__(self, scope: Scope, core: Core) -> None:
        self.scope = scope
        self.core = core
        self.analysed: set[str] = set()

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
        loader = spec.loader
        if type(loader) is not SourceFileLoader:
            return
        try:
            if self.scope.includes(name, loader.path):
                spec.loader = Loader(loader.name, loader.path)
                spec.loader.core = self.core
                self.analysed.add(name)
        except Exception:
            runtime.record_fault()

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
