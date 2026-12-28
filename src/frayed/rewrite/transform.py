"""Replaces tracked accesses in a module with calls to the helpers in `runtime`."""

import ast
from dataclasses import dataclass

from frayed.core.events import SequenceKind, Starts
from frayed.rewrite import sites
from frayed.rewrite.sequences import Scope, find_sequences, item_key
from frayed.rewrite.sites import Site
from frayed.runtime import CONTAINS, ITEM, METHOD, PLACE

UNUSED = -1

# The dict methods that write.
WRITING = frozenset({"clear", "pop", "popitem", "setdefault", "update"})


def rewrite(tree: ast.Module, file: str) -> dict[int, Starts]:
    """Rewrite `tree` in place and return its sequences, by the site they end at."""
    transformer = _Transformer(file)
    transformer.scope(tree)
    transformer.visit(tree)
    ast.fix_missing_locations(tree)
    return transformer.sequences


@dataclass
class _Frame:
    node: Scope
    name: str
    # The variable that holds the object under construction, in `__init__`.
    constructing: str | None = None


class _Transformer(ast.NodeTransformer):
    def __init__(self, file: str) -> None:
        self.file = file
        self.sequences: dict[int, Starts] = {}
        self.frames: list[_Frame] = []
        self.starts: dict[ast.expr, dict[ast.expr, SequenceKind]] = {}
        # The reads that belong to a sequence.
        self.read_sites: dict[ast.expr, int] = {}

    def scope(self, node: Scope) -> None:
        found = find_sequences(node)
        self.starts.update(found)
        for end, starts in found.items():
            # The end of a check-then-use sequence is a read as well.
            uses = SequenceKind.CHECK_THEN_USE in starts.values()
            for read in [*starts, *([end] if uses else [])]:
                if read not in self.read_sites:
                    self.read_sites[read] = self.site(read)

    def site(self, node: ast.expr) -> int:
        names = [frame.name for frame in self.frames]
        return sites.add(Site(self.file, node.lineno, ".".join(names) or "<module>"))

    def end(self, node: ast.expr, site: int) -> int:
        """Register the sequences that end at `node`, which has the given site."""
        if starts := self.starts.get(node):
            self.sequences[site] = {
                self.read_sites[read]: kind for read, kind in starts.items()
            }
        return site

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:
        return self.enter(node, _Frame(node, node.name))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        return self.enter(node, self.function(node))

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        return self.enter(node, self.function(node))

    def function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> _Frame:
        frame = _Frame(node, node.name)
        first = [*node.args.posonlyargs, *node.args.args][:1]
        if (
            node.name == "__init__"
            and first
            and self.frames
            and isinstance(self.frames[-1].node, ast.ClassDef)
        ):
            frame.constructing = first[0].arg
        return frame

    def enter(self, node: Scope, frame: _Frame) -> ast.AST:
        self.frames.append(frame)
        self.scope(node)
        self.generic_visit(node)
        self.frames.pop()
        return node

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST:
        # `x.n: int` alone writes nothing.
        return node if node.value is None else self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> ast.AST:
        target = node.target
        if isinstance(target, ast.Attribute):
            tracked = not self.under_construction(target)
        else:
            tracked = item_key(target) is not None
        if not tracked or isinstance(target, ast.Name):
            return self.generic_visit(node)
        read, write = self.site(target), self.site(target)
        self.sequences[write] = {read: SequenceKind.READ_MODIFY_WRITE}
        node.target = self.place(target, read, write)
        node.value = self.visit(node.value)
        return node

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        if not isinstance(node.ctx, ast.Load) and self.under_construction(node):
            return node
        return self.access(node)

    def visit_Subscript(self, node: ast.Subscript) -> ast.AST:
        if item_key(node) is None:
            return self.generic_visit(node)
        return self.access(node)

    def access(self, node: ast.Attribute | ast.Subscript) -> ast.AST:
        if isinstance(node.ctx, ast.Load):
            read = self.read_sites.get(node)
            if read is None:
                return self.generic_visit(node)
            return self.place(node, self.end(node, read), UNUSED)
        return self.place(node, UNUSED, self.end(node, self.site(node)))

    def visit_Compare(self, node: ast.Compare) -> ast.AST:
        read = self.read_sites.get(node)
        self.generic_visit(node)
        if read is None:
            return node
        call: ast.expr = self.call(
            CONTAINS, node, node.left, node.comparators[0], ast.Constant(read)
        )
        if isinstance(node.ops[0], ast.NotIn):
            call = ast.copy_location(ast.UnaryOp(ast.Not(), call), node)
        return call

    def visit_Call(self, node: ast.Call) -> ast.AST:
        site = self.read_sites.get(node)
        function = node.func
        if (
            site is None
            and isinstance(function, ast.Attribute)
            and function.attr in WRITING
            and function not in self.read_sites
        ):
            site = self.end(node, self.site(node))
        self.generic_visit(node)
        if site is not None and isinstance(function, ast.Attribute):
            node.func = self.call(
                METHOD,
                function,
                function.value,
                ast.Constant(function.attr),
                ast.Constant(site),
            )
        return node

    def under_construction(self, node: ast.Attribute) -> bool:
        """Whether this sets an attribute of `self` in `__init__`.

        No other thread normally has the object yet.
        """
        return (
            bool(self.frames)
            and isinstance(node.value, ast.Name)
            and node.value.id == self.frames[-1].constructing
        )

    def place(
        self, node: ast.Attribute | ast.Subscript, read: int, write: int
    ) -> ast.Attribute:
        helper, key = (
            (PLACE, ast.Constant(self.mangled(node.attr)))
            if isinstance(node, ast.Attribute)
            else (ITEM, self.visit(node.slice))
        )
        call = self.call(
            helper,
            node,
            self.visit(node.value),
            key,
            ast.Constant(read),
            ast.Constant(write),
        )
        return ast.copy_location(ast.Attribute(call, "value", node.ctx), node)

    @staticmethod
    def call(helper: str, place: ast.expr, *arguments: ast.expr) -> ast.Call:
        call = ast.Call(ast.Name(helper, ast.Load()), list(arguments), [])
        return ast.copy_location(call, place)

    def mangled(self, name: str) -> str:
        """Apply Python's renaming of private attributes such as `self.__n`."""
        if name.startswith("__") and not name.endswith("__"):
            for frame in reversed(self.frames):
                if isinstance(frame.node, ast.ClassDef):
                    owner = frame.name.lstrip("_")
                    return f"_{owner}{name}" if owner else name
        return name
