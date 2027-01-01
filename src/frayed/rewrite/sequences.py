"""Finds the sequences in a function: a read, and an access that depends on it.

A write can depend on a read in two ways. Its value comes from the read, or the read
decided whether the write runs. A use such as `cache[key]` depends on the check that the
key is there. And a read of an attribute or a shared variable depends on an earlier test
that found it not to be `None`, or to be true, unless it only asks again: it is a use of
what was found, which a write that undoes the finding can interrupt.

The analysis follows values through local variables. It pairs a read with a later access
only if the read has run on *every* path there. Otherwise a read left over from an
earlier call could be taken for the start of the sequence. The one exception is a
second look at a place in an operand of `and` or `or` that a run can skip: it takes the
place of the first, and the run time tells whether it was made.

Accesses are paired by the text of the attribute name or item key. Whether both used the
same object is checked at run time, so `d = self.cache` in between does no harm.

A global or `nonlocal` variable is a shared location like an attribute, and not a local
variable that values are followed through.
"""

import ast
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from itertools import pairwise

from frayed.core.events import SequenceKind
from frayed.rewrite.scopes import Variable, captures

# attribute name, item key or variable -> the reads a value can come from
type Origins = dict[str, frozenset[ast.expr]]
# local variable -> where its value comes from. None after a return, raise or break.
type State = dict[str, Origins] | None

type Scope = ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
_COMPREHENSIONS = ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp

# The entry of a state for the reads that decided that this code runs. No variable can
# have this name, or one of the next two.
CONTROL = "if"
# Those for the reads that found an attribute or shared variable not to be `None`, or
# to be true, on every path here
NOT_NONE, TRUE = "not None", "is true"
# What each of them makes of a read that needs an item of the value. Any other read
# only needs a value at all, so that only `None` and `del` undo what was found.
KNOWN = {
    NOT_NONE: SequenceKind.NOT_NONE_THEN_USE,
    TRUE: SequenceKind.TRUE_THEN_USE,
}
# The builtins that only ask about their first argument, by how many more they get
_ASKING = {"bool": 0, "callable": 0, "type": 0, "isinstance": 1, "hasattr": 1}
_ASKING["getattr"] = 2
# The builtins and methods that make a value from their first argument or from their
# object, which therefore needs an item where that value does
_FROM_FIRST = frozenset(
    {"enumerate", "frozenset", "iter", "len", "list"}
    | {"reversed", "set", "sorted", "sum", "tuple"}
)
_VIEWS = frozenset({"copy", "items", "keys", "values"})
# What a `None` or a missing attribute raises where a value is needed, and what an empty
# value or a zero raises where an item is
_NO_VALUE = frozenset({"AttributeError", "TypeError"})
_NO_ITEM = frozenset(
    {"ArithmeticError", "IndexError", "KeyError", "LookupError", "StopIteration"}
    | {"ValueError", "ZeroDivisionError"}
)


# What ends a sequence -> the reads that can start it. An end is an access, or a
# statement that assigns a shared variable, such as `import`.
type Found = dict[ast.AST, dict[ast.expr, SequenceKind]]
# A test -> the reads in it that a run can skip and that can still start a sequence
type Skipped = dict[ast.expr, set[ast.expr]]


def find_sequences(
    scope: Scope,
    shared: Callable[[str], Variable | None],
    initialising: Mapping[ast.AST, set[str]],
    elsewhere: Callable[[str], bool],
) -> tuple[Found, Skipped]:
    """Map each dependent access directly in `scope` to the reads that can start it, and
    each test to those of its reads that have to be forgotten before it runs.

    `initialising` has, for each statement of a function, the variables that nothing
    else has yet. `elsewhere` says whether another function assigns a variable.
    """
    analysis = _Analysis(shared, initialising, elsewhere)
    analysis.block(scope.body, {})
    analysis.leave_out_checked_copies()
    return analysis.found, analysis.skipped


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


def _names(kinds: Iterable[ast.expr | None]) -> set[str]:
    return {kind.id for kind in kinds if isinstance(kind, ast.Name)}


def _caught(handler: ast.ExceptHandler) -> set[str]:
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return _names(kinds)


def _suppressed(context: ast.expr) -> set[str]:
    """What `with context:` keeps from the program."""
    match context:
        case ast.Call(
            func=ast.Name(id="suppress") | ast.Attribute(attr="suppress"), args=kinds
        ):
            return _names(kinds)
    return set()


def _catches_key_error(handler: ast.ExceptHandler) -> bool:
    return bool(_caught(handler) & {"KeyError", "LookupError"})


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


def _settled(
    state: dict[str, Origins], sure: Origins, later: Origins, skipped: set[ast.expr]
) -> dict[str, Origins]:
    """Return a copy of `state` for code that runs because of a test. `sure` are the
    reads of the test that have run then, `later` those in operands of its `and` and
    `or` that it can skip.

    A later look at a place settles what an earlier one found. Where the later one was
    skipped, the run has no read of it, and no check is taken to have been made. One of
    an earlier round of a loop would pass for it, so such looks go to `skipped`.
    """
    checks = state.get(CONTROL, {})
    # Only a place that is looked at again. A look that a test can skip is no check by
    # itself.
    again = {
        name: reads for name, reads in later.items() if name in checks or name in sure
    }
    for name, reads in again.items():
        skipped |= reads - sure.get(name, frozenset())
    settled = {(name, _owner(read)) for name in again for read in again[name]}
    kept = {
        name: frozenset(r for r in reads if (name, _owner(r)) not in settled)
        for name, reads in checks.items()
    }
    _add(kept, sure)
    _add(kept, again)
    return {**state, CONTROL: {name: reads for name, reads in kept.items() if reads}}


def _parts_of(test: ast.expr) -> Iterator[ast.AST]:
    """`test` and all that it is made of, apart from what belongs to another scope."""
    nodes: list[ast.AST] = [test]
    while nodes:
        node = nodes.pop()
        if isinstance(node, ast.Lambda | _COMPREHENSIONS):
            continue
        yield node
        nodes.extend(ast.iter_child_nodes(node))


def _skippable(test: ast.expr) -> Iterator[ast.expr]:
    """The operands of `and` and `or` in `test` that a run can skip."""
    for node in _parts_of(test):
        if isinstance(node, ast.BoolOp):
            yield from node.values[1:]


def _made_from(node: ast.AST) -> Iterator[ast.expr]:
    """What the value of `node` is made from."""
    match node:
        case ast.Starred(value=inner):
            yield inner
        case ast.Dict(keys=[None], values=[value]):
            # Beside another entry it is not empty, whatever this one is.
            yield value
        case ast.ListComp() | ast.SetComp() | ast.DictComp() | ast.GeneratorExp():
            yield node.generators[0].iter
        case ast.Call(func=ast.Name(id="sum"), args=[_, _]):
            pass  # the sum of nothing is the second
        case ast.Call(func=ast.Name(id=name), args=[inner, *_]) if name in _FROM_FIRST:
            yield inner
        case ast.Call(
            func=ast.Attribute(value=inner, attr=name), args=[], keywords=[]
        ) if name in _VIEWS:
            yield inner
        case ast.Call(
            func=ast.Attribute(value=ast.Constant(value=str() | bytes()), attr="join"),
            args=[inner],
        ):
            yield inner


def _to_be_filled(node: ast.AST) -> ast.expr | None:
    """What `node` needs an item of, or else fails. A division needs its divisor to be
    something, not zero.
    """
    match node:
        case ast.Call(
            func=ast.Name(id="max" | "min"), args=[inner], keywords=words
        ) if all(word.arg != "default" for word in words):
            return inner
        case ast.Call(func=ast.Name(id="next"), args=[inner]):
            return inner
        case ast.Call(
            func=ast.Name(id="choice") | ast.Attribute(attr="choice"), args=[inner]
        ):
            return inner
        case ast.Call(func=ast.Attribute(value=inner, attr="pop"), args=[] | [_]):
            return inner
        case ast.Subscript(value=inner, slice=index, ctx=ast.Load()) if not isinstance(
            index, ast.Slice
        ):
            return inner
        case (
            ast.BinOp(op=ast.Div() | ast.FloorDiv(), right=inner)
            | ast.AugAssign(op=ast.Div() | ast.FloorDiv(), value=inner)
        ):
            return inner
        case ast.BinOp(
            left=ast.Constant(value=int() | float()), op=ast.Mod(), right=inner
        ):
            return inner  # behind anything else, `%` can put it into a text
        case ast.Call(func=ast.Name(id="divmod"), args=[_, inner]):
            return inner
    return None


def _gone_over(node: ast.expr) -> Iterator[ast.expr]:
    """What has an item if a loop over `node` has a round."""
    yield node
    match node:
        case ast.Call(func=ast.Name(id="range"), args=[*_, end]):
            yield _measured(end)
    for inner in _made_from(node):
        yield from _gone_over(inner)


def _passed_on(node: ast.expr) -> Iterator[ast.expr]:
    """What the value of `node` can be, unchanged."""
    match node:
        case ast.BoolOp(values=parts):
            pass
        case ast.IfExp(body=body, orelse=orelse):
            parts = [body, orelse]
        case ast.Call(
            func=ast.Name(id="cast") | ast.Attribute(attr="cast"), args=[_, inner]
        ):
            parts = [inner]
        case _:
            yield node
            return
    for part in parts:
        yield from _passed_on(part)


def _measured(node: ast.expr) -> ast.expr:
    """What a comparison with `node` tells about: `x` for `x` and for `len(x)`."""
    match node:
        case ast.Call(func=ast.Name(id="len"), args=[inner], keywords=[]):
            return inner
    return node


def _is_none(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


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


def _found_at(node: ast.Attribute) -> str:
    """The entry for what a test has found about the attribute `node`, which also names
    its object: what holds for `a.x` says nothing about `b.x`.
    """
    return f"{ast.unparse(node.value)}.{node.attr}"


def _forget_checks(key: str, state: dict[str, Origins]) -> None:
    """Forget that the code runs because of a check of `key`."""
    if CONTROL in state:
        checks = {name: found for name, found in state[CONTROL].items() if name != key}
        state[CONTROL] = checks
    _forget_found(key, state)


def _forget_found(key: str, state: dict[str, Origins]) -> None:
    """Forget what a test has found about the value of `key`."""
    for entry in KNOWN:
        if entry in state:
            state[entry] = {n: found for n, found in state[entry].items() if n != key}


class _Loop:
    def __init__(self) -> None:
        self.at_break: State = None
        self.at_continue: State = None
        # The reads that surely ran where the test of a `while` is false
        self.if_false: Origins = {}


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
        # What is handled around the statement that is walked
        self.handled: set[str] = set()
        self.found: Found = {}
        self.skipped: Skipped = {}
        self.loops: list[_Loop] = []
        self.recording = True
        # Expressions whose value is only asked about, so that reading it uses nothing
        self.asked: set[ast.expr] = set()
        # Reads of attributes and shared variables into a local variable, with its name
        self.copies: dict[ast.expr, str] = {}
        # Expressions that a comparison reads, itself or by its length
        self.compared: set[ast.expr] = set()
        # Expressions that need an item, and those that they are made from
        self.filled: set[ast.expr] = set()
        # Those of them that something is divided by
        self.divisors: set[ast.expr] = set()
        # What each operand of an `and` or `or` after the first reads, see
        # `looked_later`
        self.operands: dict[ast.expr, Origins] = {}

    def leave_out_checked_copies(self) -> None:
        """Take reading into a local variable that the function asks about for no use
        of the value: the function checks it once more.
        """
        asked = {node.id for node in self.asked if isinstance(node, ast.Name)}
        for read, name in self.copies.items():
            if name in asked:
                self.found.pop(read, None)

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
        _forget_found(key, state)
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

    def read_again(self, node: ast.expr, name: str, state: dict[str, Origins]) -> None:
        """Note the read of an attribute or shared variable after a test of it."""
        if node in self.asked:
            # Only asked again, which settles what was found before
            _forget_found(name, state)
            return
        if self.handled & _NO_VALUE:
            return  # the function expects the value to be gone
        needs_item = node in self.filled and not self.handled & _NO_ITEM
        starts = {
            check: kind if needs_item else SequenceKind.NOT_NONE_THEN_USE
            for entry, kind in KNOWN.items()
            for check in state.get(entry, {}).get(name, ())
        }
        if node in self.divisors:
            divides = SequenceKind.TRUE_THEN_DIVIDE
            uses = SequenceKind.TRUE_THEN_USE
            starts = {c: divides if k is uses else k for c, k in starts.items()}
        self._record(node, starts)
        if node in self.compared:
            self.look_again(node, name, state)

    def look_again(self, node: ast.expr, name: str, state: dict[str, Origins]) -> None:
        """Take a comparison of a value that was checked before, which fails for
        `None`, for a later look: what is read after it needs no item of the value
        unless that is checked once more.
        """
        if any(name in state.get(entry, {}) for entry in KNOWN):
            _forget_found(name, state)
            state[NOT_NONE] = {**state.get(NOT_NONE, {}), name: frozenset([node])}

    def place(self, node: ast.expr) -> str | None:
        """The key of the attribute or shared variable that `node` reads."""
        match node:
            case ast.Attribute():
                return _found_at(node)
            case ast.Name(id=name):
                return self.variable(name)
        return None

    def ask(self, node: ast.expr) -> None:
        """Note that the value of `node` is only asked about, not used."""
        self.asked.add(node)
        match node:
            case ast.BoolOp(values=operands):
                for operand in operands:
                    self.ask(operand)
            case ast.UnaryOp(op=ast.Not(), operand=operand):
                self.ask(operand)
            case ast.NamedExpr(value=value):
                self.ask(value)
            case ast.Call(func=ast.Name(id="len" | "any"), args=[inner], keywords=[]):
                self.compared.add(inner)  # it fails for `None`
            case ast.IfExp(body=body, orelse=orelse):
                self.ask(body)
                self.ask(orelse)

    def fill(self, node: ast.expr) -> None:
        """Note that `node` needs an item, as then what it is made from does."""
        self.filled.add(node)
        match node:
            case ast.BoolOp(values=[*_, last]):
                self.fill(last)
            case ast.IfExp(body=body, orelse=orelse):
                self.fill(body)
                self.fill(orelse)
            case _:
                for inner in _made_from(node):
                    self.fill(inner)

    def known(
        self, test: ast.expr, truth: bool, sure: Origins, state: dict[str, Origins]
    ) -> dict[str, Origins]:
        """Return a copy of `state` with what `test`, being `truth`, tells about the
        values of attributes and shared variables. `sure` are the reads of it that have
        run then.
        """
        state = dict(state)
        ran = frozenset[ast.expr]().union(*sure.values())
        # A later look settles what an earlier one found.
        for node in _parts_of(test):
            if isinstance(node, ast.expr) and (key := self.place(node)) is not None:
                if node in self.asked or (node in self.compared and node not in ran):
                    # A comparison that a run can skip is no start: what its line read
                    # in an earlier round or call would pass for it.
                    _forget_found(key, state)
                elif node in self.compared:
                    self.look_again(node, key, state)
        self.learn(test, truth, state)
        return state

    def forget_looks(self, node: ast.expr, state: dict[str, Origins]) -> None:
        """Forget what was found about each place that `node`, which a run can skip,
        looks at once more.
        """
        for part in _parts_of(node):
            if part in self.asked or part in self.compared:
                if isinstance(part, ast.expr) and (key := self.place(part)) is not None:
                    _forget_found(key, state)

    def learn(self, test: ast.expr, truth: bool, state: dict[str, Origins]) -> None:
        match test:
            case ast.UnaryOp(op=ast.Not(), operand=operand):
                self.learn(operand, not truth, state)
            case ast.BoolOp(op=op, values=operands):
                # Only then is each operand known to have had that value.
                if isinstance(op, ast.And) is truth:
                    for operand in operands:
                        self.learn(operand, truth, state)
            case ast.Compare(
                left=left,
                ops=[ast.Is() | ast.IsNot() | ast.Eq() | ast.NotEq() as op],
                comparators=[right],
            ) if _is_none(left) or _is_none(right):
                if isinstance(op, ast.IsNot | ast.NotEq) is truth:
                    self.found_value(right if _is_none(left) else left, NOT_NONE, state)
            case _ if truth:
                self.found_value(test, TRUE, state)

    def found_value(
        self, node: ast.expr, entry: str, state: dict[str, Origins]
    ) -> None:
        if isinstance(node, ast.NamedExpr):
            node = node.value
        node = _measured(node)
        if (key := self.place(node)) is not None:
            state[entry] = {**state.get(entry, {}), key: frozenset([node])}

    def _record(self, node: ast.AST, starts: dict[ast.expr, SequenceKind]) -> None:
        if starts and self.recording:
            self.found.setdefault(node, {}).update(starts)

    # Expressions

    def value(self, node: ast.AST | None, state: dict[str, Origins]) -> Origins:
        """Return the reads that surely run when `node` is evaluated."""
        origins: Origins = {}
        if node is not None and (needed := _to_be_filled(node)) is not None:
            self.fill(needed)
            if isinstance(node, ast.BinOp):
                self.divisors.add(needed)
        match node:
            case None | ast.Lambda():
                pass
            case ast.Name(id=name, ctx=ast.Load()):
                if key := self.variable(name):
                    self.read_again(node, key, state)
                    origins = dict(state.get(key, {}))
                    _add(origins, {key: frozenset([node])})
                else:
                    origins = state.get(name, {})
            case ast.Attribute(ctx=ast.Load()):
                _add(origins, self.value(node.value, state))
                self.read_again(node, _found_at(node), state)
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
                later = self.looked_later(node.test)
                _add(origins, _either(if_true, if_false))
                skipped = self.skipped.setdefault(node.test, set())
                yes = _settled(state, if_true, later, skipped)
                yes = self.known(node.test, True, if_true, yes)
                no = _settled(state, if_false, later, skipped)
                no = self.known(node.test, False, if_false, no)
                _add(
                    origins,
                    _either(self.value(node.body, yes), self.value(node.orelse, no)),
                )
                self._replace(state, _after(state, yes, no))
            case ast.BoolOp():
                used = node not in self.asked
                _add(origins, _either(*self.test(node, state, used)))
                # What is found by a later look in it may have been stored for later.
                for operand in _skippable(node):
                    self.forget_looks(operand, state)
            case ast.UnaryOp(op=ast.Not()):
                self.ask(node.operand)
                _add(origins, self.value(node.operand, state))
            case ast.Compare():
                pairs = pairwise([node.left, *node.comparators])
                for op, (left, right) in zip(node.ops, pairs, strict=True):
                    if not isinstance(op, ast.In | ast.NotIn):
                        self.compared |= {_measured(left), _measured(right)}
                    match op:
                        case ast.Is() | ast.IsNot() | ast.Eq() | ast.NotEq():
                            self.ask(left)
                            self.ask(right)
                        case ast.In() | ast.NotIn():
                            self.ask(left)
                            self.compared.add(right)
                _add(origins, self.value(node.left, state))
                _add(origins, self.value(node.comparators[0], state))
                self._maybe(node.comparators[1:], state)
                if key := item_key(node):
                    _add(origins, {key: frozenset([node])})
            case ast.ListComp() | ast.SetComp() | ast.DictComp() | ast.GeneratorExp():
                _add(origins, self.value(node.generators[0].iter, state))
                self._maybe([node], state)
            case ast.Call(func=ast.Name(id=name), args=[first, *more]) if _ASKING.get(
                name
            ) == len(more):
                self.ask(first)
                for child in ast.iter_child_nodes(node):
                    _add(origins, self.value(child, state))
            case _:
                for child in ast.iter_child_nodes(node):
                    _add(origins, self.value(child, state))
        return origins

    def test(
        self, node: ast.expr, state: dict[str, Origins], used: bool = False
    ) -> tuple[Origins, Origins]:
        """Return the reads that surely ran if `node` is true, and if it is false.

        `used` says whether its value goes on to be used, as that of the last operand of
        an `or` does where the `or` is no test.
        """
        match node:
            case ast.UnaryOp(op=ast.Not()):
                if_true, if_false = self.test(node.operand, state)
                return if_false, if_true
            case ast.BoolOp():
                first, *rest = node.values
                if_true, if_false = self.test(first, state)
                goes_on = isinstance(node.op, ast.And)
                inner = dict(state)
                before = first
                for operand in rest:
                    # It runs only if the operands before it did not settle the result.
                    checks = if_true if goes_on else if_false
                    inner = self.known(before, goes_on, checks, _under(inner, checks))
                    before = operand
                    more = self.test(operand, inner, used and operand is rest[-1])
                    self.note(operand, more)
                    if goes_on:
                        _add(if_true, more[0])
                    else:
                        _add(if_false, more[1])
                self._maybe(rest, state)
                return if_true, if_false
        if not used:
            self.ask(node)
        origins = self.value(node, state)
        return dict(origins), dict(origins)

    def note(self, operand: ast.expr, reads: tuple[Origins, Origins]) -> None:
        """Keep what `operand` reads itself, not what a local variable only carries
        there from a read further up.
        """
        inside = set(ast.walk(operand))
        found: Origins = {}
        for origins in reads:
            here = {name: read & inside for name, read in origins.items()}
            _add(found, {name: read for name, read in here.items() if read})
        self.operands[operand] = found

    def looked_later(self, test: ast.expr) -> Origins:
        """The reads in operands of `and` and `or` in `test` that a run can skip.

        Call after `test`. Walking the operands once more would take exponential time
        in nested conditions.
        """
        found: Origins = {}
        for operand in _skippable(test):
            _add(found, self.operands.get(operand, {}))
        return found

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
                if value is not None and self.shared(name) is None:
                    for part in _passed_on(value):
                        if self.place(part) is not None:
                            self.copies[part] = name
            case ast.Attribute():
                self.value(target.value, state)
                self.end(target, target.attr, origins, state)
                _forget_found(_found_at(target), state)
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
        # The one statement that can need an item, as `total /= count` does
        if isinstance(node, ast.AugAssign):
            if (needed := _to_be_filled(node)) is not None:
                self.fill(needed)
                self.divisors.add(needed)
        match node:
            case ast.Assign():
                # Unpacking takes a number of items, which `*rest, = x` does not.
                if any(
                    not isinstance(part, ast.Starred)
                    for target in node.targets
                    if isinstance(target, ast.Tuple | ast.List)
                    for part in target.elts
                ):
                    self.fill(node.value)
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
                    _forget_found(key, state)
                    self.follow(name, key, combined, state)
            case ast.AugAssign():
                self.value(node.target, state)
                self.value(node.value, state)
                if (place := self.place(node.target)) is not None:
                    _forget_found(place, state)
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
                later = self.looked_later(node.test)
                skipped = self.skipped.setdefault(node.test, set())
                yes = _settled(state, if_true, later, skipped)
                yes = self.known(node.test, True, if_true, yes)
                no = _settled(state, if_false, later, skipped)
                no = self.known(node.test, False, if_false, no)
                return _after(
                    state,
                    self.block(node.body, yes),
                    self.block(node.orelse, no),
                )
            case ast.While() | ast.For() | ast.AsyncFor():
                return self.loop(node, state)
            case ast.With() | ast.AsyncWith():
                outer = self.handled
                for item in node.items:
                    origins = self.value(item.context_expr, state)
                    self.handled = self.handled | _suppressed(item.context_expr)
                    if item.optional_vars is not None:
                        self.store(item.optional_vars, origins, state)
                end = self.block(node.body, state)
                self.handled = outer
                return end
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
            case ast.Assert():
                self.ask(node.test)
                self.value(node.test, state)
                self.value(node.msg, state)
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
        if isinstance(node, ast.While) and top is not None:
            # The loop ends where its test is false.
            top = self.known(node.test, False, loop.if_false, top)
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
            if_true, loop.if_false = self.test(node.test, top)
            later = self.looked_later(node.test)
            skipped = self.skipped.setdefault(node.test, set())
            body = _settled(top, if_true, later, skipped)
            body = self.known(node.test, True, if_true, body)
        else:
            body = dict(top)
            # That there is a round tells that there was an item, as a later look does.
            for part in _gone_over(node.iter):
                key = self.place(part)
                for found in KNOWN:
                    if key is not None and key in body.get(found, {}):
                        body[found] = {**body[found], key: frozenset([part])}
            self.store(node.target, items, body)
        after = self.block(node.body, body)
        self.loops.pop()
        return top, after, loop

    def try_(self, node: ast.Try | ast.TryStar, state: dict[str, Origins]) -> State:
        # An exception can come from any point of the body.
        interrupted = self.without(state, _assigned(node.body))
        lookups = self.first_lookups(node.body, state)
        outer = self.handled
        self.handled = outer.union(*map(_caught, node.handlers))
        end = self.block(node.body, state)
        self.handled = outer
        end = self.block(node.orelse, end)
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
        self.ask(node.subject)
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
            # A guard isn't walked, but it looks as well.
            if case.guard is not None and entry is not None:
                self.ask(case.guard)
                self.value(case.guard, dict(entry))
                self.forget_looks(case.guard, entry)
        for case in node.cases:
            end = _join(end, self.block(case.body, entry))
        return end
