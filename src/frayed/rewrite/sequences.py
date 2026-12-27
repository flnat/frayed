"""Finds the writes in a function that depend on an earlier read of the same attribute.

The analysis follows values through local variables. It pairs a read with a write only
if the read has run on *every* path to the write. Otherwise a read left over from an
earlier call could be taken for the start of the sequence.

Reads and writes are paired by attribute name. Whether both used the same object is
checked at run time.
"""

import ast
from collections.abc import Iterable, Sequence

# attribute name -> the reads the value can come from
type Origins = dict[str, frozenset[ast.Attribute]]
# local variable -> where its value comes from. None after a return, raise or break.
type State = dict[str, Origins] | None

type Scope = ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef

_NEW_SCOPE = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def find_updates(scope: Scope) -> dict[ast.Attribute, frozenset[ast.Attribute]]:
    """Map each dependent write directly in `scope` to the reads that can start it."""
    analysis = _Analysis()
    analysis.block(scope.body, {})
    return analysis.found


def _add(into: Origins, origins: Origins) -> None:
    for name, reads in origins.items():
        into[name] = into.get(name, frozenset()) | reads


def _either(a: Origins, b: Origins) -> Origins:
    return {name: a[name] | b[name] for name in a.keys() & b.keys()}


def _join(a: State, b: State) -> State:
    if a is None or b is None:
        return b if a is None else a
    return {name: _either(a[name], b[name]) for name in a.keys() & b.keys()}


def _assigned(nodes: Iterable[ast.AST]) -> set[str]:
    return {
        node.id
        for root in nodes
        for node in ast.walk(root)
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)
    }


def _without(state: State, names: set[str]) -> State:
    if state is None:
        return None
    return {name: origins for name, origins in state.items() if name not in names}


class _Loop:
    def __init__(self) -> None:
        self.at_break: State = None
        self.at_continue: State = None


class _Analysis:
    def __init__(self) -> None:
        self.found: dict[ast.Attribute, frozenset[ast.Attribute]] = {}
        self.loops: list[_Loop] = []
        self.recording = True

    # Expressions

    def value(self, node: ast.AST | None, state: dict[str, Origins]) -> Origins:
        """Return the reads that surely run when `node` is evaluated."""
        origins: Origins = {}
        match node:
            case None | ast.Lambda():
                pass
            case ast.Name(id=name, ctx=ast.Load()):
                origins = state.get(name, {})
            case ast.Attribute(ctx=ast.Load()):
                _add(origins, self.value(node.value, state))
                _add(origins, {node.attr: frozenset([node])})
            case ast.NamedExpr():
                origins = self.value(node.value, state)
                state[node.target.id] = origins
            case ast.IfExp():
                _add(origins, self.value(node.test, state))
                yes, no = dict(state), dict(state)
                _add(
                    origins,
                    _either(self.value(node.body, yes), self.value(node.orelse, no)),
                )
                self._replace(state, _join(yes, no))
            case ast.BoolOp():
                _add(origins, self.value(node.values[0], state))
                self._maybe(node.values[1:], state)
            case ast.Compare():
                _add(origins, self.value(node.left, state))
                _add(origins, self.value(node.comparators[0], state))
                self._maybe(node.comparators[1:], state)
            case ast.ListComp() | ast.SetComp() | ast.DictComp() | ast.GeneratorExp():
                _add(origins, self.value(node.generators[0].iter, state))
                self._maybe([node], state)
            case _:
                for child in ast.iter_child_nodes(node):
                    _add(origins, self.value(child, state))
        return origins

    @staticmethod
    def _replace(state: dict[str, Origins], new: State) -> None:
        state.clear()
        state.update(new or {})

    @staticmethod
    def _maybe(nodes: Sequence[ast.AST], state: dict[str, Origins]) -> None:
        """Forget variables that `nodes`, which may not run, can assign."""
        for name in _assigned(nodes):
            state.pop(name, None)

    def store(
        self,
        target: ast.expr,
        origins: Origins,
        state: dict[str, Origins],
        value: ast.expr | None = None,
    ) -> None:
        match target:
            case ast.Name(id=name):
                state[name] = origins
            case ast.Attribute():
                self.value(target.value, state)
                reads = origins.get(target.attr)
                if reads and self.recording:
                    known = self.found.get(target, frozenset())
                    self.found[target] = known | reads
            case ast.Tuple(elts=targets) | ast.List(elts=targets):
                parts: list[tuple[Origins, ast.expr | None]]
                if (
                    isinstance(value, ast.Tuple | ast.List)
                    and len(value.elts) == len(targets)
                    and not any(
                        isinstance(part, ast.Starred)
                        for part in (*targets, *value.elts)
                    )
                ):
                    before = dict(state)
                    parts = [(self.value(v, before), v) for v in value.elts]
                else:
                    parts = [(origins, None)] * len(targets)
                for part, (part_origins, part_value) in zip(
                    targets, parts, strict=True
                ):
                    self.store(part, part_origins, state, part_value)
            case ast.Starred():
                self.store(target.value, origins, state)
            case _:
                self.value(target, state)

    # Statements

    def block(self, body: Sequence[ast.stmt], state: State) -> State:
        for statement in body:
            if state is None:
                # Unreachable, or the analysis lost track. Nested functions are
                # handled as scopes of their own.
                return None
            state = self.statement(statement, dict(state))
        return state

    def statement(self, node: ast.stmt, state: dict[str, Origins]) -> State:
        match node:
            case ast.Assign():
                origins = self.value(node.value, state)
                for target in node.targets:
                    self.store(target, origins, state, node.value)
            case ast.AnnAssign():
                if node.value is not None:
                    origins = self.value(node.value, state)
                    self.store(node.target, origins, state, node.value)
            case ast.AugAssign(target=ast.Name(id=name)):
                combined = dict(state.get(name, {}))
                _add(combined, self.value(node.value, state))
                state[name] = combined
            case ast.AugAssign():
                self.value(node.target, state)
                self.value(node.value, state)
            case ast.Return() | ast.Raise():
                for child in ast.iter_child_nodes(node):
                    self.value(child, state)
                return None
            case ast.Break():
                loop = self.loops[-1]
                loop.at_break = _join(loop.at_break, state)
                return None
            case ast.Continue():
                loop = self.loops[-1]
                loop.at_continue = _join(loop.at_continue, state)
                return None
            case ast.If():
                self.value(node.test, state)
                return _join(
                    self.block(node.body, state), self.block(node.orelse, state)
                )
            case ast.While() | ast.For() | ast.AsyncFor():
                return self.loop(node, state)
            case ast.With() | ast.AsyncWith():
                for item in node.items:
                    origins = self.value(item.context_expr, state)
                    if item.optional_vars is not None:
                        self.store(item.optional_vars, origins, state)
                return self.block(node.body, state)
            case ast.Try() | ast.TryStar():
                return self.try_(node, state)
            case ast.Match():
                return self.match(node, state)
            case ast.Import() | ast.ImportFrom():
                for alias in node.names:
                    state.pop(alias.asname or alias.name.partition(".")[0], None)
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                state.pop(node.name, None)
            case ast.Delete():
                self._maybe(node.targets, state)
            case _:
                for child in ast.iter_child_nodes(node):
                    self.value(child, state)
        return state

    def loop(
        self, node: ast.While | ast.For | ast.AsyncFor, state: dict[str, Origins]
    ) -> State:
        items: Origins = {}
        if not isinstance(node, ast.While):
            items = self.value(node.iter, state)
        entry = state
        recording, self.recording = self.recording, False
        while True:
            # What holds at the top of every round, not only the first.
            top, after, loop = self._round(node, items, entry)
            new = _join(entry, _join(after, loop.at_continue)) or {}
            if new == entry:
                break
            entry = new
        self.recording = recording
        top, after, loop = self._round(node, items, entry)
        forever = isinstance(node, ast.While) and (
            isinstance(node.test, ast.Constant) and bool(node.test.value)
        )
        end = None if forever else self.block(node.orelse, top)
        return _join(end, loop.at_break)

    def _round(
        self,
        node: ast.While | ast.For | ast.AsyncFor,
        items: Origins,
        entry: dict[str, Origins],
    ) -> tuple[State, State, _Loop]:
        top = dict(entry)
        loop = _Loop()
        self.loops.append(loop)
        if isinstance(node, ast.While):
            self.value(node.test, top)
            body = dict(top)
        else:
            body = dict(top)
            self.store(node.target, items, body)
        after = self.block(node.body, body)
        self.loops.pop()
        return top, after, loop

    def try_(self, node: ast.Try | ast.TryStar, state: dict[str, Origins]) -> State:
        # An exception can come from any point of the body.
        interrupted = _without(state, _assigned(node.body))
        end = self.block(node.orelse, self.block(node.body, state))
        for handler in node.handlers:
            caught = _without(interrupted, {handler.name} if handler.name else set())
            end = _join(end, self.block(handler.body, caught))
        if node.finalbody:
            parts = [*node.body, *node.orelse, *node.handlers]
            anywhere = _without(state, _assigned(parts))
            self.block(node.finalbody, anywhere)
            # What was found above holds on every path into `finally`. This pass only
            # works out the state after it.
            recording, self.recording = self.recording, False
            end = self.block(node.finalbody, end)
            self.recording = recording
        return end

    def match(self, node: ast.Match, state: dict[str, Origins]) -> State:
        self.value(node.subject, state)
        captured = {
            name
            for case in node.cases
            for part in ast.walk(case.pattern)
            if isinstance(part, ast.MatchAs | ast.MatchStar | ast.MatchMapping)
            and (name := part.rest if isinstance(part, ast.MatchMapping) else part.name)
        }
        entry = _without(
            state, captured | _assigned(c.guard for c in node.cases if c.guard)
        )
        end = entry
        for case in node.cases:
            end = _join(end, self.block(case.body, entry))
        return end
