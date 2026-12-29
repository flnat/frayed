"""Finds the sequences in a function: a read, and an access that depends on it.

A write can depend on a read in two ways. Its value comes from the read, or the read
decided whether the write runs. A use such as `cache[key]` depends on the check that the
key is there.

The analysis follows values through local variables. It pairs a read with a later access
only if the read has run on *every* path there. Otherwise a read left over from an
earlier call could be taken for the start of the sequence.

Accesses are paired by the text of the attribute name or item key. Whether both used the
same object is checked at run time, so `d = self.cache` in between does no harm.

A global or `nonlocal` variable is a shared location like an attribute, and not a local
variable that values are followed through.
"""

import ast
from collections.abc import Callable, Iterable, Mapping, Sequence

from frayed.core.events import SequenceKind
from frayed.rewrite.scopes import Variable, captures

# attribute name, item key or variable -> the reads a value can come from
type Origins = dict[str, frozenset[ast.expr]]
# local variable -> where its value comes from. None after a return, raise or break.
type State = dict[str, Origins] | None

type Scope = ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef

# The entry of a state for the reads that decided that this code runs. No variable can
# have this name.
CONTROL = "if"


# What ends a sequence -> the reads that can start it. An end is an access, or a
# statement that assigns a shared variable, such as `import`.
type Found = dict[ast.AST, dict[ast.expr, SequenceKind]]


def find_sequences(
    scope: Scope,
    shared: Callable[[str], Variable | None],
    initialising: Mapping[ast.AST, set[str]],
    elsewhere: Callable[[str], bool],
) -> Found:
    """Map each dependent access directly in `scope` to the reads that can start it.

    `initialising` has, for each statement of a function, the variables that nothing
    else has yet. `elsewhere` says whether another function assigns a variable.
    """
    analysis = _Analysis(shared, initialising, elsewhere)
    analysis.block(scope.body, {})
    return analysis.found


def _key(node: ast.expr) -> str | None:
    if any(isinstance(part, ast.Slice) for part in ast.walk(node)):
        return None
    return f"[{ast.unparse(node)}]"


def item_key(node: ast.expr) -> str | None:
    """Return the key of `x[key]`, `key in x`, `x.get(key)` or `x.pop(key)`."""
    match node:
        case ast.Subscript():
            return _key(node.slice)
        case ast.Compare(ops=[ast.In() | ast.NotIn()]):
            return _key(node.left)
        case (
            ast.Call(func=ast.Attribute(attr="get"), args=[key] | [key, _], keywords=[])
            | ast.Call(func=ast.Attribute(attr="pop"), args=[key], keywords=[])
        ):
            # `pop` with a default is safe without a check.
            return None if isinstance(key, ast.Starred) else _key(key)
    return None


def _catches_key_error(handler: ast.ExceptHandler) -> bool:
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(
        isinstance(kind, ast.Name) and kind.id in ("KeyError", "LookupError")
        for kind in kinds
    )


def _add(into: Origins, origins: Origins) -> None:
    for name, reads in origins.items():
        into[name] = into.get(name, frozenset()) | reads


def _owner(node: ast.expr) -> str:
    match node:
        case ast.Name():
            return ""
        case (
            ast.Attribute(value=owner)
            | ast.Subscript(value=owner)
            | ast.Compare(comparators=[owner, *_])
            | ast.Call(func=ast.Attribute(value=owner))
        ):
            return ast.unparse(owner)
    raise TypeError(node)


def _either(a: Origins, b: Origins) -> Origins:
    """Return what is read on both of two paths, with the reads of either."""
    both = {}
    for name in a.keys() & b.keys():
        reads = a[name]
        if reads != b[name]:
            # `x[k]` on one path and `y[k]` on the other have nothing in common.
            owners = {_owner(read) for read in a[name]}
            owners &= {_owner(read) for read in b[name]}
            reads = frozenset(r for r in a[name] | b[name] if _owner(r) in owners)
        if reads:
            both[name] = reads
    return both


def _under(state: dict[str, Origins], checks: Origins) -> dict[str, Origins]:
    """Return a copy of `state` for code that runs only because of `checks`."""
    control = dict(state.get(CONTROL, {}))
    _add(control, checks)
    return {**state, CONTROL: control}


def _join(a: State, b: State) -> State:
    if a is None or b is None:
        return b if a is None else a
    return {name: _either(a[name], b[name]) for name in a.keys() & b.keys()}


def _after(before: dict[str, Origins], a: State, b: State) -> State:
    """Join two branches. If both go on, the check no longer matters after them."""
    joined = _join(a, b)
    if a is None or b is None or joined is None:
        return joined
    return {**joined, CONTROL: before.get(CONTROL, {})}


def _assigned(nodes: Iterable[ast.AST]) -> set[str]:
    return {
        node.id
        for root in nodes
        for node in ast.walk(root)
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load)
    }


def _forget_checks(key: str, state: dict[str, Origins]) -> None:
    """Forget that the code runs because of a check of `key`."""
    if CONTROL in state:
        checks = {name: found for name, found in state[CONTROL].items() if name != key}
        state[CONTROL] = checks


class _Loop:
    def __init__(self) -> None:
        self.at_break: State = None
        self.at_continue: State = None


class _Analysis:
    def __init__(
        self,
        shared: Callable[[str], Variable | None],
        initialising: Mapping[ast.AST, set[str]],
        elsewhere: Callable[[str], bool],
    ) -> None:
        self.shared = shared
        self.initialising = initialising
        self.elsewhere = elsewhere
        self.unshared: set[str] = set()
        self.found: Found = {}
        self.loops: list[_Loop] = []
        self.recording = True

    def variable(self, name: str) -> str | None:
        """The key of a shared variable, which no attribute or item can have."""
        variable = self.shared(name)
        return None if variable is None else f"={variable.name}"

    def bind(
        self,
        node: ast.AST,
        name: str,
        origins: Origins,
        state: dict[str, Origins],
    ) -> None:
        """Assign `name`, which is either a shared variable or a local one."""
        if not self.write_variable(node, name, origins, state):
            state[name] = origins

    def write_variable(
        self,
        node: ast.AST,
        name: str,
        origins: Origins,
        state: dict[str, Origins],
    ) -> bool:
        """Note a write of `name`, if it is a shared variable."""
        variable = self.shared(name)
        if variable is None:
            return False
        key = f"={variable.name}"
        if variable.name not in self.unshared:
            self.end(node, key, origins, state)
        self.follow(name, key, origins, state)
        return True

    def follow(
        self, name: str, key: str, origins: Origins, state: dict[str, Origins]
    ) -> None:
        """Keep where the value of the shared variable `name` comes from.

        What the function reads there next is what it has put there, so that the value
        can be followed through the variable. Not if another function assigns it too: a
        call from here could run that one.
        """
        if self.elsewhere(name):
            state.pop(key, None)
        else:
            state[key] = origins

    def followed(self, names: set[str]) -> set[str]:
        """Every entry of a state that stands for the value of one of `names`."""
        # A variable's entry has the name that Python gives it, such as `_C__last`.
        return names | {key for name in names if (key := self.variable(name))}

    def without(self, state: State, names: set[str]) -> State:
        if state is None:
            return None
        forgotten = self.followed(names)
        return {
            name: origins for name, origins in state.items() if name not in forgotten
        }

    def end(
        self, node: ast.AST, name: str, origins: Origins, state: dict[str, Origins]
    ) -> None:
        """Record the sequences that end with the write `node`."""
        checks = dict.fromkeys(
            state.get(CONTROL, {}).get(name, ()), SequenceKind.CHECK_THEN_ACT
        )
        reads = dict.fromkeys(origins.get(name, ()), SequenceKind.READ_MODIFY_WRITE)
        self._record(node, {**checks, **reads})

    def use(self, node: ast.expr, name: str, state: dict[str, Origins]) -> None:
        """Record the sequences that end with reading the item `node`."""
        checks = state.get(CONTROL, {}).get(name, frozenset())
        # `d[k]` doesn't ask whether the key is there.
        starts = {
            check: SequenceKind.CHECK_THEN_USE
            for check in checks
            if not isinstance(check, ast.Subscript)
        }
        self._record(node, starts)

    def _record(self, node: ast.AST, starts: dict[ast.expr, SequenceKind]) -> None:
        if starts and self.recording:
            self.found.setdefault(node, {}).update(starts)

    # Expressions

    def value(self, node: ast.AST | None, state: dict[str, Origins]) -> Origins:
        """Return the reads that surely run when `node` is evaluated."""
        origins: Origins = {}
        match node:
            case None | ast.Lambda():
                pass
            case ast.Name(id=name, ctx=ast.Load()):
                if key := self.variable(name):
                    origins = dict(state.get(key, {}))
                    _add(origins, {key: frozenset([node])})
                else:
                    origins = state.get(name, {})
            case ast.Attribute(ctx=ast.Load()):
                _add(origins, self.value(node.value, state))
                _add(origins, {node.attr: frozenset([node])})
            case ast.Subscript(ctx=ast.Load()) if key := item_key(node):
                _add(origins, self.value(node.value, state))
                _add(origins, self.value(node.slice, state))
                self.use(node, key, state)
                _add(origins, {key: frozenset([node])})
            case ast.Call() if key := item_key(node):
                for child in ast.iter_child_nodes(node):
                    _add(origins, self.value(child, state))
                if isinstance(node.func, ast.Attribute) and node.func.attr == "pop":
                    self.end(node, key, {}, state)
                else:
                    _add(origins, {key: frozenset([node])})
            case ast.NamedExpr():
                origins = self.value(node.value, state)
                self.bind(node.target, node.target.id, origins, state)
            case ast.IfExp():
                if_true, if_false = self.test(node.test, state)
                _add(origins, _either(if_true, if_false))
                yes, no = _under(state, if_true), _under(state, if_false)
                _add(
                    origins,
                    _either(self.value(node.body, yes), self.value(node.orelse, no)),
                )
                self._replace(state, _after(state, yes, no))
            case ast.BoolOp():
                _add(origins, _either(*self.test(node, state)))
            case ast.Compare():
                _add(origins, self.value(node.left, state))
                _add(origins, self.value(node.comparators[0], state))
                self._maybe(node.comparators[1:], state)
                if key := item_key(node):
                    _add(origins, {key: frozenset([node])})
            case ast.ListComp() | ast.SetComp() | ast.DictComp() | ast.GeneratorExp():
                _add(origins, self.value(node.generators[0].iter, state))
                self._maybe([node], state)
            case _:
                for child in ast.iter_child_nodes(node):
                    _add(origins, self.value(child, state))
        return origins

    def test(
        self, node: ast.expr, state: dict[str, Origins]
    ) -> tuple[Origins, Origins]:
        """Return the reads that surely ran if `node` is true, and if it is false."""
        match node:
            case ast.UnaryOp(op=ast.Not()):
                if_true, if_false = self.test(node.operand, state)
                return if_false, if_true
            case ast.BoolOp():
                first, *rest = node.values
                if_true, if_false = self.test(first, state)
                goes_on = isinstance(node.op, ast.And)
                inner = dict(state)
                for operand in rest:
                    # It runs only if the operands before it did not settle the result.
                    checks = if_true if goes_on else if_false
                    more = self.test(operand, inner := _under(inner, checks))
                    if goes_on:
                        _add(if_true, more[0])
                    else:
                        _add(if_false, more[1])
                self._maybe(rest, state)
                return if_true, if_false
        origins = self.value(node, state)
        return dict(origins), dict(origins)

    @staticmethod
    def _replace(state: dict[str, Origins], new: State) -> None:
        state.clear()
        state.update(new or {})

    def _maybe(self, nodes: Sequence[ast.AST], state: dict[str, Origins]) -> None:
        """Forget variables that `nodes`, which may not run, can assign."""
        for name in self.followed(_assigned(nodes)):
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
                self.bind(target, name, origins, state)
            case ast.Attribute():
                self.value(target.value, state)
                self.end(target, target.attr, origins, state)
            case ast.Subscript():
                self.value(target.value, state)
                self.value(target.slice, state)
                if key := item_key(target):
                    self.end(target, key, origins, state)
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
            state = dict(state)
            unshared = self.initialising.get(statement, self.unshared)
            # A check from before other functions had a variable doesn't count.
            for name in self.unshared - unshared:
                _forget_checks(f"={name}", state)
            self.unshared = unshared
            state = self.statement(statement, state)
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
                variable = self.shared(name)
                key = name if variable is None else f"={variable.name}"
                combined = dict(state.get(key, {}))
                _add(combined, self.value(node.value, state))
                if variable is None:
                    state[key] = combined
                else:
                    self.follow(name, key, combined, state)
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
                if_true, if_false = self.test(node.test, state)
                return _after(
                    state,
                    self.block(node.body, _under(state, if_true)),
                    self.block(node.orelse, _under(state, if_false)),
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
                    name = alias.asname or alias.name.partition(".")[0]
                    state.pop(name, None)
                    # Imports are not reported: they can't lose an update.
                    if imported := self.variable(name):
                        state.pop(imported, None)
                        # The core isn't told of this write, so it can't know that the
                        # thread has moved on from what it had checked.
                        _forget_checks(imported, state)
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                state.pop(node.name, None)
                self.write_variable(node, node.name, {}, state)
            case ast.TypeAlias(name=ast.Name(id=name) as target):
                self.bind(target, name, {}, state)
            case ast.Delete():
                for target in node.targets:
                    self.store(target, {}, state)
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
            if_true, _ = self.test(node.test, top)
            body = _under(top, if_true)
        else:
            body = dict(top)
            self.store(node.target, items, body)
        after = self.block(node.body, body)
        self.loops.pop()
        return top, after, loop

    def try_(self, node: ast.Try | ast.TryStar, state: dict[str, Origins]) -> State:
        # An exception can come from any point of the body.
        interrupted = self.without(state, _assigned(node.body))
        lookups = self.first_lookups(node.body, state)
        end = self.block(node.orelse, self.block(node.body, state))
        for handler in node.handlers:
            names = {handler.name} if handler.name else set()
            caught = self.without(interrupted, names)
            if caught is not None and _catches_key_error(handler):
                caught = _under(caught, lookups)
            end = _join(end, self.block(handler.body, caught))
        if node.finalbody:
            parts = [*node.body, *node.orelse, *node.handlers]
            anywhere = self.without(state, _assigned(parts))
            self.block(node.finalbody, anywhere)
            # What was found above holds on every path into `finally`. This pass only
            # works out the state after it.
            recording, self.recording = self.recording, False
            end = self.block(node.finalbody, end)
            self.recording = recording
        return end

    def first_lookups(
        self, body: Sequence[ast.stmt], state: dict[str, Origins]
    ) -> Origins:
        """Return the reads of `x[key]` that a `KeyError` from `body` can come from.

        Only the first statement counts. Later ones may not have run.
        """
        first = body[0]
        while isinstance(first, ast.With):
            first = first.body[0]
        if not isinstance(first, ast.Assign | ast.AnnAssign | ast.Return | ast.Expr):
            return {}
        recording, self.recording = self.recording, False
        origins = self.value(first.value, dict(state))
        self.recording = recording
        inside = set(ast.walk(first))
        return {
            name: found
            for name, reads in origins.items()
            if (
                found := frozenset(
                    read
                    for read in reads
                    if isinstance(read, ast.Subscript) and read in inside
                )
            )
        }

    def match(self, node: ast.Match, state: dict[str, Origins]) -> State:
        self.value(node.subject, state)
        captured = set()
        for case in node.cases:
            for part, name in captures(case.pattern):
                captured.add(name)
                self.write_variable(part, name, {}, state)
        entry = self.without(
            state, captured | _assigned(c.guard for c in node.cases if c.guard)
        )
        end = entry
        for case in node.cases:
            end = _join(end, self.block(case.body, entry))
        return end
