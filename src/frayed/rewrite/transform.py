"""Replaces tracked attribute accesses in a module with `Place(...).value`."""

import ast
from dataclasses import dataclass

from frayed.core.events import SequenceInfo, SequenceKind
from frayed.rewrite import sites
from frayed.rewrite.sequences import Scope, find_updates
from frayed.rewrite.sites import Site

# The name of `Place` in rewritten modules. User code can't clash with it.
PLACE = "@frayed_place"
UNUSED = -1


def rewrite(tree: ast.Module, file: str) -> dict[int, SequenceInfo]:
    """Rewrite `tree` in place and return its sequences, by the site of their write."""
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
        self.sequences: dict[int, SequenceInfo] = {}
        self.frames: list[_Frame] = []
        self.updates: dict[ast.Attribute, frozenset[ast.Attribute]] = {}
        self.read_sites: dict[ast.Attribute, int] = {}

    def scope(self, node: Scope) -> None:
        found = find_updates(node)
        self.updates.update(found)
        for reads in found.values():
            for read in reads:
                if read not in self.read_sites:
                    self.read_sites[read] = self.site(read)

    def site(self, node: ast.expr) -> int:
        names = [frame.name for frame in self.frames]
        return sites.add(Site(self.file, node.lineno, ".".join(names) or "<module>"))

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
        if not isinstance(target, ast.Attribute) or self.under_construction(target):
            return self.generic_visit(node)
        read, write = self.site(target), self.site(target)
        self.sequences[write] = SequenceInfo(
            SequenceKind.READ_MODIFY_WRITE, frozenset([read])
        )
        node.target = self.place(target, read, write)
        node.value = self.visit(node.value)
        return node

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        if isinstance(node.ctx, ast.Load):
            read = self.read_sites.get(node)
            if read is None:
                return self.generic_visit(node)
            return self.place(node, read, UNUSED)
        if self.under_construction(node):
            return node
        write = self.site(node)
        if reads := self.updates.get(node):
            self.sequences[write] = SequenceInfo(
                SequenceKind.READ_MODIFY_WRITE,
                frozenset(self.read_sites[read] for read in reads),
            )
        return self.place(node, UNUSED, write)

    def under_construction(self, node: ast.Attribute) -> bool:
        """Whether this sets an attribute of `self` in `__init__`.

        No other thread normally has the object yet.
        """
        return (
            bool(self.frames)
            and isinstance(node.value, ast.Name)
            and node.value.id == self.frames[-1].constructing
        )

    def place(self, node: ast.Attribute, read: int, write: int) -> ast.Attribute:
        call = ast.Call(
            ast.Name(PLACE, ast.Load()),
            [
                self.visit(node.value),
                ast.Constant(self.mangled(node.attr)),
                ast.Constant(read),
                ast.Constant(write),
            ],
            [],
        )
        ast.copy_location(call, node)
        return ast.copy_location(ast.Attribute(call, "value", node.ctx), node)

    def mangled(self, name: str) -> str:
        """Apply Python's renaming of private attributes such as `self.__n`."""
        if name.startswith("__") and not name.endswith("__"):
            for frame in reversed(self.frames):
                if isinstance(frame.node, ast.ClassDef):
                    owner = frame.name.lstrip("_")
                    return f"_{owner}{name}" if owner else name
        return name
