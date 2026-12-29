"""Rewrites first-party modules when they are imported.

Test files and `conftest.py` belong to pytest, which rewrites them to explain failed
asserts. For those, both rewrites happen in one pass.
"""

import ast
import importlib
import inspect
import os
import sys
import sysconfig
from _thread import _local
from collections.abc import Iterator, Sequence
from functools import cache
from importlib.machinery import ModuleSpec, SourceFileLoader
from pathlib import Path
from types import CodeType, FunctionType, ModuleType, SimpleNamespace
from typing import Any, cast

import pytest

from frayed import runtime
from frayed.core.events import Core, Starts
from frayed.rewrite.transform import compile_rewritten, rewrite

# pytest's module that rewrites asserts. It is private, so it may be gone: import it
# only where it is needed.
PYTEST_REWRITE = "_pytest.assertion.rewrite"

# An import during a test must not call what that test has put in the place of a
# function, so what an import calls is taken now. `os.path.realpath` looks up more of
# `os` while it runs, so its copy sees `os` as it is now.
_parse = ast.parse
_stat = os.stat
_normcase = os.path.normcase
_SEPARATOR = os.sep
_SHIPPED = cast(FunctionType, os.path.realpath)
_realpath = FunctionType(
    _SHIPPED.__code__, {**vars(os.path), "os": SimpleNamespace(**vars(os))}
)
_realpath.__defaults__ = _SHIPPED.__defaults__
_realpath.__kwdefaults__ = _SHIPPED.__kwdefaults__
_STDLIB = _realpath(sysconfig.get_path("stdlib"))


class Scope:
    """Decides which modules are analysed."""

    def __init__(self, root: Path, packages: Sequence[str]) -> None:
        # What the path of every file under the root starts with.
        self.inside = _normcase(os.path.join(root.resolve(), ""))
        self.packages = packages

    def includes(self, name: str, file: str) -> bool:
        if name.partition(".")[0] == "frayed":
            return False
        if self.packages:
            return any(name == p or name.startswith(f"{p}.") for p in self.packages)
        path = _realpath(file)
        if not _normcase(path).startswith(self.inside):
            return False
        return not _is_installed(path.rpartition(_SEPARATOR)[0])


def _exists(path: str) -> bool:
    try:
        _stat(path)
    except OSError, ValueError:
        return False
    return True


@cache
def _is_installed(folder: str) -> bool:
    """Whether `folder` is in a virtual environment or the standard library."""
    parent, _, name = folder.rpartition(_SEPARATOR)
    if name == "site-packages" or folder == _STDLIB:
        return True
    if _exists(f"{folder}{_SEPARATOR}pyvenv.cfg"):
        return True
    return bool(parent) and _is_installed(parent)


def _names(module: object) -> dict[str, object] | None:
    """The names that `module` has now. Asking it would load a lazy module."""
    # Anything can be in `sys.modules`. A class can provide its own `__dict__`, which
    # loads all of a lazy module, so the one that every module has is read.
    if not issubclass(type(module), ModuleType):
        return None
    names: dict[str, object] = vars(ModuleType)["__dict__"].__get__(module)
    return names


def _origin(names: dict[str, object]) -> object:
    """The file that a module was loaded from. It can change its `__file__` itself."""
    spec = names.get("__spec__")
    if type(spec) is ModuleSpec and type(spec.origin) is str:
        return spec.origin
    return names.get("__file__")


def _unreadable(path: str, error: OSError) -> str:
    """What the summary says about a file that frayed couldn't read.

    Python may not need to, if it has a compiled copy.
    """
    return f"frayed could not read {path}, so it didn't analyse it: {error}\n"


class Loader(SourceFileLoader):
    core: Core
    # The files that frayed was asked to compile.
    asked: set[str]

    # The core can't be pickled or copied, and whoever does that with a spec wants the
    # loader that the module would have without frayed.
    def __reduce__(self) -> tuple[type[SourceFileLoader], tuple[str, str]]:
        return SourceFileLoader, (self.name, self.path)

    # So that a spec still equals what pickling it makes of it.
    def __eq__(self, other: object) -> bool:
        if type(other) not in (SourceFileLoader, Loader, TestFileLoader):
            return NotImplemented
        loader = cast(SourceFileLoader, other)
        return (loader.name, loader.path) == (self.name, self.path)

    __hash__ = SourceFileLoader.__hash__

    # The import system runs what this returns, in frames that warnings and tracebacks
    # leave out, so this is all that is overridden. `runpy` gets the same code.
    def get_code(self, fullname: str) -> CodeType | None:
        __tracebackhide__ = True
        try:
            return self.compiled(self.get_filename(fullname))
        except OSError as error:
            # Any other `OSError` than that of reading the source isn't frayed's.
            if error.filename != self.path:
                raise
            fault = _unreadable(self.path, error)
        except Exception:
            fault = runtime.describe_fault()
        # Outside the handler, so that an error of the file is shown as it always is.
        # For a syntax error in it, this raises, and there is no fault of frayed's.
        code = super().get_code(fullname)
        runtime.record_fault(fault)
        return code

    def compiled(self, path: str) -> CodeType:
        """Compile the file with its accesses rewritten, and register its sequences."""
        self.asked.add(path)
        # From source every time, so rewritten code never gets into a cache.
        tree, sequences = self.rewritten(path)
        code = compile_rewritten(tree, path)
        self.core.register(sequences)
        return code

    def rewritten(self, path: str) -> tuple[ast.Module, dict[int, Starts]]:
        tree = _parse(self.get_data(path), path)
        return tree, rewrite(tree, path)


def can_rewrite_test_files() -> bool:
    """Whether pytest's assert rewriter, which is private, is as frayed knows it."""
    try:
        pytest_rewrite = importlib.import_module(PYTEST_REWRITE)
        signature = inspect.signature(pytest_rewrite.rewrite_asserts)
    except ImportError, AttributeError, TypeError, ValueError:
        return False
    return [(p.name, p.kind.name) for p in signature.parameters.values()] == [
        (name, "POSITIONAL_OR_KEYWORD")
        for name in ("mod", "source", "module_path", "config")
    ]


class TestFileLoader(Loader):
    """Loads a module that pytest would rewrite. Takes the place of pytest's loader."""

    pytest_loader: Any
    config: pytest.Config

    def rewritten(self, path: str) -> tuple[ast.Module, dict[int, Starts]]:
        from _pytest.assertion import rewrite as pytest_rewrite

        source = self.get_data(path)
        tree = _parse(source, path)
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

    # pytest's loader runs a module itself, so this one does too. It hands the module
    # to pytest's if frayed can't compile it.
    def exec_module(self, module: ModuleType) -> None:
        __tracebackhide__ = True
        path = self.get_filename(module.__name__)
        try:
            code = self.compiled(path)
        except OSError as error:
            if error.filename != path:
                raise
            runtime.record_fault(_unreadable(path, error))
        except Exception:
            fault = runtime.describe_fault()
            # Before the module runs, which may fail or skip itself. A file that Python
            # can't compile either is not a fault of frayed's.
            if self.compiles(path):
                runtime.record_fault(fault)
        else:
            exec(code, module.__dict__)
            return
        self.pytest_loader.exec_module(module)

    def compiles(self, path: str) -> bool:
        try:
            compile(self.get_data(path), path, "exec", dont_inherit=True)
        except Exception:
            return False
        return True


class Finder:
    """Asks the other finders, then swaps the loader of modules in scope."""

    def __init__(self, scope: Scope, core: Core, config: pytest.Config) -> None:
        self.scope = scope
        self.core = core
        self.config = config
        self.analysed: set[str] = set()
        self.asked: set[str] = set()
        self.can_rewrite_test_files = can_rewrite_test_files()
        # Test files in scope that are left to pytest.
        self.skipped: set[str] = set()
        # For each name that a thread is looking up here, the finders left to ask.
        self.looking = _local()

    def find_spec(
        self,
        name: str,
        path: Sequence[str] | None = None,
        target: ModuleType | None = None,
    ) -> ModuleSpec | None:
        looking: dict[str, list[Any]] = self.looking.__dict__.setdefault("names", {})
        # Asked again by a finder that this one is asking, as a tracing tool does to
        # wrap the loader: go on behind that finder, and take over what it gets.
        outer = looking.get(name)
        finders = self.behind() if outer is None else outer
        try:
            for index, finder in enumerate(finders):
                find = getattr(finder, "find_spec", None)
                if find is None:
                    continue
                looking[name] = finders[index + 1 :]
                spec: ModuleSpec | None = find(name, path, target)
                if spec is not None:
                    self.take_over(name, spec)
                    return spec
            return None
        finally:
            if outer is None:
                looking.pop(name, None)
            else:
                looking[name] = outer

    def behind(self) -> list[Any]:
        """The finders that haven't been asked: those after this one."""
        finders: list[Any] = list(sys.meta_path)
        for index, finder in enumerate(finders):
            if finder is self:
                return finders[index + 1 :]
        # Something stands in for this one there, and asks it.
        return finders

    def take_over(self, name: str, spec: ModuleSpec) -> None:
        try:
            if loader := self.loader(name, spec):
                loader.core, loader.asked = self.core, self.asked
                spec.loader = loader
                # By file: every `conftest.py` can be a module called `conftest`.
                self.analysed.add(spec.origin or name)
        except Exception:
            runtime.record_fault()

    def loader(self, name: str, spec: ModuleSpec) -> Loader | None:
        """Return the loader that should import the module instead, if any."""
        found: Any = spec.loader
        # The loaders of a run around this one, such as one that calls `pytest.main`,
        # stand for what they replaced.
        if type(found) is TestFileLoader:
            found = found.pytest_loader
        if type(found) is SourceFileLoader or type(found) is Loader:
            if self.scope.includes(name, found.path):
                return Loader(found.name, found.path)
        # pytest's loader, whatever its class and module are called.
        elif type(found).__module__.startswith("_pytest.") and spec.origin:
            if not self.scope.includes(name, spec.origin):
                return None
            if not self.can_rewrite_test_files:
                self.skipped.add(name)
                return None
            loader = TestFileLoader(name, spec.origin)
            loader.pytest_loader, loader.config = found, self.config
            return loader
        return None

    def imported(self) -> Iterator[tuple[str, str, dict[str, object]]]:
        """The name, the file and the names of each imported module in scope."""
        for name, module in list(sys.modules.items()):
            if (
                name != "__main__"
                and (names := _names(module)) is not None
                and isinstance(file := _origin(names), str)
                and file.endswith(".py")
                and self.scope.includes(name, file)
            ):
                yield name, file, names

    def imported_too_early(self) -> list[str]:
        """Modules in scope that can't be rewritten any more."""
        return sorted(name for name, _, _ in self.imported())

    def left_out(self, too_early: Sequence[str]) -> list[str]:
        """Modules in scope that ran without frayed.

        Such as those that a tool loads with a loader of its own.
        """
        named = {*too_early, *self.skipped}
        return sorted(
            name
            for name, file, names in self.imported()
            # Running code puts this there. A module made by hand lacks it, and so does
            # a lazy one that was never loaded.
            if "__builtins__" in names and file not in self.asked and name not in named
        )
