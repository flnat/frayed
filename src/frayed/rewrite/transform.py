"""Replaces tracked accesses in a module with calls to the helpers in `runtime`.

A read stays the program's own: the owner of an attribute or item is passed through a
helper that reports it. A write goes to what a helper gives for the owner, so that the
helper can report it, and so does the call of a method. Variables stay what they are: a
read is passed through a helper, and a write is followed by a call that reports it.
Writes that run while the module is imported are left alone. The import lock orders them
before every use, and frayed doesn't see that lock.
"""

import ast
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from types import CodeType
from typing import Any, cast

from frayed import runtime
from frayed.core.events import CHECKED_VALUE, SequenceKind, Starts
from frayed.rewrite import scopes, sites
from frayed.rewrite.scopes import Variable
from frayed.rewrite.sequences import Scope, find_sequences, item_key
from frayed.rewrite.sites import Site
from frayed.runtime import (
    ASSIGNED,
    ATTRIBUTE,
    CONTAINS,
    DELETED,
    FORGET,
    GETITEM,
    HELD,
    ITEM,
    JUDGED,
    METHOD,
    READ,
    SEEN,
    SEEN_IN,
    SEEN_ITEM,
    STORED,
    UPDATED,
    WRITTEN,
)

UNUSED = -1

# The kinds of sequence that end with a read
_USES = (SequenceKind.CHECK_THEN_USE, *CHECKED_VALUE)

# The dict methods that write.
WRITING = frozenset({"clear", "pop", "popitem", "setdefault", "update"})
# A method of a deque that takes an object out of it, which matters to a task of a pool.
# `pop`, which does too, is in `WRITING`.
TAKING = frozenset({"popleft"})

# Decorators that compile a function or class from its bytecode, which then can't call
# frayed's helpers. These are numba's, and other libraries use some of the names.
COMPILING = frozenset(
    "cfunc generated_jit guvectorize jit jitclass njit stencil".split()
)
# Also numba's, under names that are used for what compiles nothing as well, such as
# numpy's `vectorize` and `typing.overload`. So the file has to import them from numba.
COMPILING_IN_NUMBA = frozenset(
    "intrinsic overload overload_attribute overload_classmethod overload_method"
    " register_jitable vectorize".split()
)

# Nodes that have a line.
type Located = ast.expr | ast.stmt | ast.alias | ast.pattern | ast.excepthandler
# Makes the replacement of an expression, from the expression.
type Build = Callable[[Any], ast.expr]
# Where an expression was, and what to rewrite in one `assert`, by that.
type Position = tuple[object, ...] | None
type Plan = dict[Position, Build]
type Comprehension = ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp


def rewrite(
    tree: ast.Module,
    file: str,
    assert_rewriter: Callable[[ast.Module], None] | None = None,
) -> dict[int, Starts]:
    """Rewrite `tree` in place and return its sequences, by the site they end at.

    `assert_rewriter` is pytest's, for the files it rewrites. It runs after frayed, in
    the same pass. Only the insides of `assert` statements are rewritten once it is
    done, because pytest makes its messages from the expressions as they are written.
    """
    transformer = _Transformer(file, tree, assert_rewriter is not None)
    transformer.scope(tree)
    transformer.visit(tree)
    ast.fix_missing_locations(tree)
    if assert_rewriter:
        assert_rewriter(tree)
        _rewrite_the_asserts(tree, file, transformer.later)
    return transformer.sequences


# Stands in the code for a helper until it is compiled. No source has a NUL in a name.
_PLACEHOLDERS = {f"\0{name}": helper for name, helper in runtime.HELPERS.items()}


def compile_rewritten(tree: ast.Module, file: str) -> CodeType:
    """Compile what `rewrite` made, with the helpers as constants of the code.

    Not as names that the code looks up: a module has no names but its own, a class
    body can be given any namespace, and a function can be run with other globals or
    sent to another process, as cloudpickle does.
    """
    _Placeholders().visit(tree)
    return _bind(compile(tree, file, "exec", dont_inherit=True))


class _Placeholders(ast.NodeTransformer):
    def visit_Name(self, node: ast.Name) -> ast.expr:
        if node.id not in runtime.HELPERS:
            return node
        # Calling a plain string draws a warning, so two are added, which is folded
        # into one later. A choice between two values is folded too, but 3.14 then
        # borrows no references in the rest of the function, and a reference count that
        # a program looks at is one higher.
        parts = ast.Constant("\0"), ast.Constant(node.id)
        for part in parts:
            ast.copy_location(part, node)
        return ast.copy_location(ast.BinOp(parts[0], ast.Add(), parts[1]), node)


def _bind(code: CodeType) -> CodeType:
    return code.replace(co_consts=tuple(map(_constant, code.co_consts)))


def _constant(value: object) -> object:
    if type(value) is CodeType:
        return _bind(value)
    if type(value) is str:
        return _PLACEHOLDERS.get(value, value)
    return value


def _imported(tree: ast.Module) -> dict[str, set[str]]:
    """What each imported name is where it comes from.

    After `from numba import njit as fast`, `fast` is `numba.njit`.
    """
    found: dict[str, set[str]] = {}
    for part in ast.walk(tree):
        match part:
            case ast.Import(names=aliases):
                for alias in aliases:
                    top = alias.name.partition(".")[0]
                    source = alias.name if alias.asname else top
                    found.setdefault(alias.asname or top, set()).add(source)
            case ast.ImportFrom(module=module, names=aliases):
                for alias in aliases:
                    # A star import can bring in any of numba's decorators.
                    star = alias.name == "*"
                    for name in COMPILING_IN_NUMBA if star else (alias.name,):
                        source = f"{module}.{name}" if module else name
                        found.setdefault(alias.asname or name, set()).add(source)
    return found


def _compiles(origin: str) -> bool:
    """Whether the decorator that comes from `origin` compiles what it decorates."""
    source, _, name = origin.rpartition(".")
    if name in COMPILING_IN_NUMBA:
        return source.partition(".")[0] == "numba"
    return name in COMPILING


def _position(node: ast.AST) -> Position:
    """What pytest keeps of an expression that it takes apart."""
    match node:
        case ast.Name(id=name) | ast.Attribute(attr=name):
            pass
        case ast.NamedExpr(target=ast.Name(id=name)):
            pass
        case ast.Subscript() | ast.Compare():
            name = ""
        case _:
            return None
    lines = (node.lineno, node.end_lineno)
    return (type(node), name, *lines, node.col_offset, node.end_col_offset)


def _parts(targets: Iterable[ast.expr]) -> Iterator[ast.expr]:
    """The single targets of an assignment or `del`."""
    for target in targets:
        match target:
            case ast.Tuple(elts=inner) | ast.List(elts=inner):
                yield from _parts(inner)
            case ast.Starred(value=inner_target):
                yield from _parts([inner_target])
            case _:
                yield target


def _rewrite_the_asserts(
    tree: ast.Module, file: str, asserts: list[tuple[int, Plan]]
) -> None:
    """Rewrite what pytest made of the expressions inside `assert` statements.

    An expression is found again by where it was. If pytest has not left exactly one
    node there, the whole `assert` is left as it is, and counted as not analysed.
    """
    found: dict[Position, set[ast.AST]] = {
        position: set() for _, plan in asserts for position in plan
    }
    if not found:
        return
    for node in ast.walk(tree):
        if (position := _position(node)) in found:
            found[position].add(node)
    builds: Plan = {}
    for line, plan in asserts:
        if all(len(found[position]) == 1 for position in plan):
            builds.update(plan)
        else:
            runtime.record_fault(
                f"{file}:{line}: this assert was not analysed, because its parts can't"
                " be found in what pytest's assert rewriter made of it.\n"
            )
    _Later(builds).visit(tree)


class _Later(ast.NodeTransformer):
    """Replaces the nodes that `builds` has a replacement for."""

    def __init__(self, builds: Plan) -> None:
        self.builds = builds
        # pytest uses some nodes twice.
        self.done: dict[ast.AST, ast.AST] = {}

    def visit(self, node: ast.AST) -> ast.AST:
        if node not in self.done:
            self.generic_visit(node)
            build = self.builds.get(_position(node))
            # Only what is new gets locations: pytest leaves some of its own nodes
            # without an end, and filling that in would make them invalid.
            self.done[node] = (
                node if build is None else ast.fix_missing_locations(build(node))
            )
        return self.done[node]


@dataclass
class _Frame:
    node: Scope
    name: str
    # The variable that holds the object under construction, in `__init__`.
    constructing: str | None = None


class _Transformer(ast.NodeTransformer):
    def __init__(self, file: str, tree: ast.Module, asserts_later: bool) -> None:
        self.file = file
        self.sequences: dict[int, Starts] = {}
        self.frames: list[_Frame] = []
        self.starts: dict[ast.AST, dict[ast.expr, SequenceKind]] = {}
        # The reads that belong to a sequence.
        self.read_sites: dict[ast.expr, int] = {}
        # Tests, and those of these reads that they can skip.
        self.skipped: dict[ast.expr, set[ast.expr]] = {}
        self.scopes = scopes.analyse(tree)
        self.imported = _imported(tree)
        self.current = self.scopes[tree]
        # The variables that only the current function has, at the statement visited.
        self.unshared: set[str] = set()
        self.asserts_later = asserts_later
        # The line and plan of each `assert` to rewrite after pytest.
        self.later: list[tuple[int, Plan]] = []
        # The plan of the `assert` being visited, if its rewriting has to wait.
        self.plan: Plan | None = None

    def scope(self, node: Scope) -> None:
        found, skipped = find_sequences(
            node,
            self.variable,
            self.current.initialising(),
            self.current.written_elsewhere,
        )
        self.starts.update(found)
        self.skipped.update(skipped)
        for end, starts in found.items():
            # The end of a check-then-use sequence is a read as well.
            uses = any(kind in _USES for kind in starts.values())
            for read in [*starts, *([end] if uses else [])]:
                assert isinstance(read, ast.expr)
                if read not in self.read_sites:
                    self.read_sites[read] = self.site(read)

    def site(self, node: Located) -> int:
        names = [frame.name for frame in self.frames]
        return sites.add(Site(self.file, node.lineno, ".".join(names) or "<module>"))

    def end(self, node: ast.AST, site: int) -> int:
        """Register the sequences that end at `node`, which has the given site."""
        if starts := self.starts.get(node):
            self.sequences[site] = {
                self.read_sites[read]: kind for read, kind in starts.items()
            }
        return site

    def variable(self, name: str) -> Variable | None:
        """The shared variable `name` is here. None while the module is imported."""
        return None if self.current.imports else self.current.variable(name)

    def written_variable(self, name: str) -> Variable | None:
        """Like `variable`, for a write that another thread could notice."""
        variable = self.variable(name)
        if variable is None or variable.name in self.unshared:
            return None
        return variable

    def visit_ClassDef(self, node: ast.ClassDef) -> list[ast.stmt]:
        return self.definition(node, _Frame(node, node.name))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> list[ast.stmt]:
        return self.definition(node, self.function(node))

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> list[ast.stmt]:
        return self.definition(node, self.function(node))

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

    def definition(
        self,
        node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
        frame: _Frame,
    ) -> list[ast.stmt]:
        # Decorators, default values and base classes run where the statement is.
        body, node.body = node.body, []
        self.generic_visit(node)
        if self.compiled(node):
            node.body = body
            return [node, *self.written(node, node.name)]
        outer = self.current, self.unshared
        self.frames.append(frame)
        self.current = self.scopes[node]
        node.body = body
        self.scope(node)
        initialising = self.current.initialising()
        self.unshared = set()
        node.body = []
        for statement in body:
            self.unshared = initialising.get(statement, self.unshared)
            new = self.visit(statement)
            node.body += new if isinstance(new, list) else [new]
        self.frames.pop()
        self.current, self.unshared = outer
        return [node, *self.written(node, node.name)]

    def compiled(
        self, node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
    ) -> bool:
        """Whether a known decorator compiles the body of `node`."""
        return any(
            _compiles(origin)
            for decorator in node.decorator_list
            for origin in self.origins(
                decorator.func if isinstance(decorator, ast.Call) else decorator
            )
        )

    def origins(self, node: ast.expr) -> set[str]:
        """What `node` can name, as far as the imports of the file tell."""
        match node:
            case ast.Name(id=name):
                return self.imported.get(name, {name})
            case ast.Attribute(value=owner, attr=name):
                return {f"{origin}.{name}" for origin in self.origins(owner) or {""}}
            case _:
                return set()

    def visit_Lambda(self, node: ast.Lambda) -> ast.AST:
        return self.within(node)

    def comprehension(self, node: Comprehension) -> ast.AST:
        # The first iterable is evaluated outside the comprehension.
        first = node.generators[0]
        iterable = self.visit(first.iter)
        first.iter = ast.Constant(None)
        self.within(node)
        first.iter = iterable
        return node

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = comprehension

    def within(self, node: ast.Lambda | Comprehension) -> ast.AST:
        outer, unshared = self.current, self.unshared
        self.current = self.scopes[node]
        if isinstance(node, ast.GeneratorExp):
            # It runs later, when other functions may have the variables.
            self.unshared = set()
        self.generic_visit(node)
        self.current, self.unshared = outer, unshared
        return node

    # Variables

    def cell(self, variable: Variable, source: str) -> ast.expr:
        """What the runtime gets a closure variable's cell from: a lambda's closure."""
        if not variable.closure:
            return ast.Constant(None)
        nothing = ast.arguments([], [], None, [], [], None, [])
        return ast.Lambda(nothing, ast.Name(source, ast.Load()))

    def report(
        self,
        helper: str,
        at: Located,
        variable: Variable,
        source: str,
        *sites: int,
    ) -> ast.stmt:
        arguments = [
            self.cell(variable, source),
            ast.Constant(variable.name),
            *map(ast.Constant, sites),
        ]
        # Around an augmented assignment, the helpers get the value as well.
        if helper in (HELD, UPDATED):
            arguments.insert(0, ast.Name(source, ast.Load()))
        return ast.copy_location(ast.Expr(self.call(helper, at, *arguments)), at)

    def written(self, at: Located, name: str, helper: str = WRITTEN) -> list[ast.stmt]:
        """The statements that report a write to `name`, if it is a shared variable."""
        variable = self.written_variable(name)
        if variable is None:
            return []
        site = self.end(at, self.site(at))
        return [self.report(helper, at, variable, name, site)]

    def stored(self, targets: Iterable[ast.expr]) -> list[ast.stmt]:
        return [
            statement
            for target in _parts(targets)
            if isinstance(target, ast.Name)
            for statement in self.written(target, target.id)
        ]

    def visit_Name(self, node: ast.Name) -> ast.expr:
        site = self.read_sites.get(node)
        variable = None if site is None else self.variable(node.id)
        if site is None or variable is None:
            return node
        read, source = self.end(node, site), node.id
        return self.replace(
            node,
            lambda name: self.call(
                READ,
                name,
                name,
                self.cell(variable, source),
                ast.Constant(variable.name),
                ast.Constant(read),
            ),
        )

    def visit_NamedExpr(self, node: ast.NamedExpr) -> ast.expr:
        self.generic_visit(node)
        source = node.target.id
        variable = self.written_variable(source)
        if variable is None:
            return node
        write = self.end(node.target, self.site(node.target))
        return self.replace(
            node,
            lambda walrus: self.call(
                ASSIGNED,
                walrus,
                walrus,
                self.cell(variable, source),
                ast.Constant(variable.name),
                ast.Constant(write),
            ),
        )

    def visit_Assign(self, node: ast.Assign) -> ast.stmt | list[ast.stmt]:
        self.generic_visit(node)
        match node.targets:
            case [ast.Name() as target] if variable := self.written_variable(target.id):
                return self.assign_variable(node, target, variable)
        return [node, *self.stored(node.targets)]

    def assign_variable(
        self, node: ast.Assign, target: ast.Name, variable: Variable
    ) -> ast.stmt:
        """`name = value` of one shared variable, through a walrus.

        A helper then gets the very object that was stored, and can tell what it
        leaves true. Another thread may have changed the variable by the time one that
        reads it back would look.
        """
        walrus = ast.copy_location(ast.NamedExpr(target, node.value), node)
        write = self.end(target, self.site(target))
        call = self.call(
            STORED,
            node,
            self.call(JUDGED, node, walrus),
            self.cell(variable, target.id),
            ast.Constant(variable.name),
            ast.Constant(write),
        )
        return ast.copy_location(ast.Expr(call), node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST | list[ast.stmt]:
        # `x.n: int` alone writes nothing.
        if node.value is None:
            return node
        self.generic_visit(node)
        return [node, *self.stored([node.target])]

    def visit_TypeAlias(self, node: ast.TypeAlias) -> list[ast.stmt]:
        self.generic_visit(node)
        return [node, *self.stored([node.name])]

    def visit_For(self, node: ast.For | ast.AsyncFor) -> ast.AST:
        self.generic_visit(node)
        node.body[:0] = self.stored([node.target])
        return node

    visit_AsyncFor = visit_For

    def visit_With(self, node: ast.With | ast.AsyncWith) -> ast.AST:
        self.generic_visit(node)
        node.body[:0] = self.stored(
            item.optional_vars for item in node.items if item.optional_vars
        )
        return node

    visit_AsyncWith = visit_With

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> ast.AST:
        self.generic_visit(node)
        if node.name:
            node.body[:0] = self.written(node, node.name)
        return node

    def visit_match_case(self, node: ast.match_case) -> ast.AST:
        self.generic_visit(node)
        reports = [
            statement
            for part, name in scopes.captures(node.pattern)
            for statement in self.written(part, name)
        ]
        guard = node.guard
        if guard is None:
            node.body[:0] = reports
        elif reports:
            # Python has assigned the names when the guard runs, whatever it says. A
            # report returns None, so the guard is as true as before.
            calls = [cast(ast.Expr, report).value for report in reports]
            tests = [ast.Compare(c, [ast.Is()], [ast.Constant(None)]) for c in calls]
            node.guard = ast.BoolOp(ast.And(), [*tests, guard])
            for new in (node.guard, *tests, *(t.comparators[0] for t in tests)):
                ast.copy_location(new, guard)
        return node

    def visit_Delete(self, node: ast.Delete) -> ast.AST | list[ast.stmt]:
        self.generic_visit(node)
        targets = list(_parts(node.targets))
        if not any(
            isinstance(target, ast.Name) and self.written_variable(target.id)
            for target in targets
        ):
            return node
        # One at a time, so that what is deleted before an error is still reported.
        statements: list[ast.stmt] = []
        for target in targets:
            statements.append(ast.copy_location(ast.Delete([target]), node))
            if isinstance(target, ast.Name):
                statements += self.written(target, target.id, DELETED)
        return statements

    def visit_AugAssign(self, node: ast.AugAssign) -> ast.AST | list[ast.stmt]:
        target = node.target
        if isinstance(target, ast.Name):
            return self.update_variable(node, target)
        if isinstance(target, ast.Attribute):
            tracked = not self.under_construction(target)
        else:
            tracked = item_key(target) is not None
        if not tracked:
            return self.generic_visit(node)
        assert isinstance(target, ast.Attribute | ast.Subscript)
        read, write, kept = self.augmented(target)
        # A target is not inside an `assert`, so it is replaced at once.
        node.target = cast(ast.Attribute, self.place(target, read, write, kept))
        node.value = self.visit(node.value)
        return node

    def update_variable(self, node: ast.AugAssign, target: ast.Name) -> list[ast.stmt]:
        self.generic_visit(node)
        source = target.id
        variable = self.written_variable(source)
        if variable is None:
            return [node]
        read, write, kept = self.augmented(target)
        return [
            self.report(HELD, target, variable, source, read, kept),
            node,
            self.report(UPDATED, target, variable, source, write, kept),
        ]

    def augmented(self, target: Located) -> tuple[int, int, int]:
        """The sites of an augmented assignment: its read, its write, and its write of
        the very object that it read, as `+=` on a list does. The last has a site of
        its own, so that it doesn't replace what the core knows of a write that changed
        the value there.
        """
        read, write, kept = self.site(target), self.site(target), self.site(target)
        starts = {read: SequenceKind.READ_MODIFY_WRITE}
        self.sequences[write] = self.sequences[kept] = starts
        return read, write, kept

    # Attributes, items and containers

    def visit_Assert(self, node: ast.Assert) -> ast.AST:
        if not self.asserts_later:
            return self.generic_visit(node)
        self.plan = {}
        self.generic_visit(node)
        if self.plan:
            self.later.append((node.lineno, self.plan))
        self.plan = None
        return node

    def replace(self, node: ast.expr, build: Build) -> ast.expr:
        """Replace `node` now, or note to do it once pytest has seen it as it is."""
        if self.plan is None:
            return build(node)
        self.plan[_position(node)] = build
        return node

    def visit_If(self, node: ast.If) -> ast.AST:
        node.test = self.afresh(node.test)
        return self.generic_visit(node)

    def visit_While(self, node: ast.While) -> ast.AST:
        node.test = self.afresh(node.test)
        return self.generic_visit(node)

    def visit_IfExp(self, node: ast.IfExp) -> ast.AST:
        # One in an `assert` has to stay as pytest will see it.
        if self.plan is None:
            node.test = self.afresh(node.test)
        return self.generic_visit(node)

    def afresh(self, test: ast.expr) -> ast.expr:
        """`test`, after forgetting what the reads that it can skip found before."""
        sites = [
            self.read_sites[read]
            for read in self.skipped.get(test, ())
            if read in self.read_sites
        ]
        if not sites:
            return test
        forget = self.call(FORGET, test, *map(ast.Constant, sorted(sites)))
        return ast.copy_location(ast.BoolOp(ast.Or(), [forget, test]), test)

    def visit_Attribute(self, node: ast.Attribute) -> ast.expr:
        if not isinstance(node.ctx, ast.Load) and self.under_construction(node):
            return node
        return self.access(node)

    def visit_Subscript(self, node: ast.Subscript) -> ast.AST:
        if item_key(node) is None:
            return self.generic_visit(node)
        return self.access(node)

    def access(self, node: ast.Attribute | ast.Subscript) -> ast.expr:
        if isinstance(node.ctx, ast.Load):
            read = self.read_sites.get(node)
            if read is None:
                self.generic_visit(node)
                return node
            return self.see(node, self.end(node, read))
        return self.place(node, UNUSED, self.end(node, self.site(node)))

    def see(self, node: ast.Attribute | ast.Subscript, read: int) -> ast.expr:
        """A read that can start a sequence: reported, then done as before."""
        self.generic_visit(node)
        name = self.current.mangle(node.attr) if isinstance(node, ast.Attribute) else ""

        def build(access: ast.Attribute | ast.Subscript) -> ast.expr:
            new: ast.expr
            if isinstance(access, ast.Attribute):
                owner = self.call(
                    SEEN, access, access.value, ast.Constant(name), ast.Constant(read)
                )
                new = ast.Attribute(owner, access.attr, access.ctx)
            else:
                parts = self.call(
                    SEEN_ITEM, access, access.value, access.slice, ast.Constant(read)
                )
                new = self.call(GETITEM, access, self.starred(parts))
            return ast.copy_location(new, access)

        return self.replace(node, build)

    @staticmethod
    def starred(parts: ast.expr) -> ast.expr:
        return ast.copy_location(ast.Starred(parts, ast.Load()), parts)

    def visit_Compare(self, node: ast.Compare) -> ast.expr:
        read = self.read_sites.get(node)
        self.generic_visit(node)
        if read is None:
            return node
        return self.replace(node, lambda compare: self.contains(compare, read))

    def contains(self, node: ast.Compare, read: int) -> ast.expr:
        parts = self.call(
            SEEN_IN, node, node.left, node.comparators[0], ast.Constant(read)
        )
        call: ast.expr = self.call(CONTAINS, node, self.starred(parts))
        if isinstance(node.ops[0], ast.NotIn):
            call = ast.copy_location(ast.UnaryOp(ast.Not(), call), node)
        return call

    def visit_Call(self, node: ast.Call) -> ast.AST:
        site = self.read_sites.get(node)
        function = node.func
        if (
            site is None
            and isinstance(function, ast.Attribute)
            and function not in self.read_sites
        ):
            if function.attr in WRITING:
                site = self.end(node, self.site(node))
            elif function.attr in TAKING:
                site = UNUSED
        self.generic_visit(node)
        if site is not None and isinstance(function, ast.Attribute):
            self.on_the_line_of(node, function)
            name, at = function.attr, site
            node.func = self.replace(
                function, lambda method: self.looked_up(method, name, at)
            )
        return node

    def looked_up(self, method: ast.expr, name: str, site: int) -> ast.expr:
        """`owner.name` of a call, still looked up by the program's own code."""
        assert isinstance(method, ast.Attribute)
        owner = self.call(
            METHOD, method, method.value, ast.Constant(name), ast.Constant(site)
        )
        return ast.copy_location(ast.Attribute(owner, method.attr, method.ctx), method)

    @staticmethod
    def on_the_line_of(node: ast.Call, method: ast.Attribute) -> None:
        """Python gives a call of a method the line of the method's name, not the one
        that the call starts on. The call that replaces it should fail on the same."""
        end, column = method.end_lineno, method.end_col_offset
        if end is not None and column is not None and end != node.lineno:
            node.lineno, node.col_offset = end, max(column - len(method.attr), 0)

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
        self,
        node: ast.Attribute | ast.Subscript,
        read: int,
        write: int,
        kept: int = UNUSED,
    ) -> ast.expr:
        """An access that writes. The helper gives it what to write to."""
        self.generic_visit(node)
        name = self.current.mangle(node.attr) if isinstance(node, ast.Attribute) else ""
        sites = [ast.Constant(read), ast.Constant(write)]
        if kept != UNUSED:
            sites.append(ast.Constant(kept))

        def build(access: ast.Attribute | ast.Subscript) -> ast.expr:
            new: ast.expr
            if isinstance(access, ast.Attribute):
                owner = self.call(
                    ATTRIBUTE, access, access.value, ast.Constant(name), *sites
                )
                new = ast.Attribute(owner, access.attr, access.ctx)
            else:
                deletes = isinstance(access.ctx, ast.Del)
                method = "__delitem__" if deletes else "__setitem__"
                owner = self.call(
                    ITEM, access, access.value, ast.Constant(method), *sites
                )
                new = ast.Subscript(owner, access.slice, access.ctx)
            return ast.copy_location(new, access)

        return self.replace(node, build)

    @staticmethod
    def call(helper: str, place: Located, *arguments: ast.expr) -> ast.Call:
        call = ast.Call(ast.Name(helper, ast.Load()), list(arguments), [])
        return ast.copy_location(call, place)
