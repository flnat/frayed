"""Says which names are variables that threads can share: globals and `nonlocal` ones.

The rules are Python's own. A local variable is only shared if a function inside its
own declares it `nonlocal`. Without that, nothing but its own thread can write it.
"""

import ast
from collections.abc import Iterator
from typing import NamedTuple


class Variable(NamedTuple):
    name: str
    # A variable of a function call, not of the module.
    closure: bool


def _is_private(name: str) -> bool:
    return name.startswith("__") and not name.endswith("__")


def captures(pattern: ast.pattern) -> Iterator[tuple[ast.pattern, str]]:
    """The variables that a `case` pattern assigns, each with the part that does."""
    for part in ast.walk(pattern):
        match part:
            case ast.MatchAs(name=str(name)) | ast.MatchStar(name=str(name)):
                yield part, name
            case ast.MatchMapping(rest=str(name)):
                yield part, name


class Scope:
    def __init__(
        self, node: ast.AST, parent: Scope | None, class_name: str | None
    ) -> None:
        self.node = node
        self.parent = parent
        # The innermost class around, which renames private names.
        self.class_name = class_name
        self.bound: set[str] = set()
        self.declared_global: set[str] = set()
        self.declared_nonlocal: set[str] = set()
        # Bound here, and declared `nonlocal` by a function inside.
        self.shared: set[str] = set()
        # For a variable of this scope, the scopes that declare it and assign it.
        self.writers: dict[str, set[Scope]] = {}

    @property
    def imports(self) -> bool:
        """Whether this code runs while its module is imported."""
        if self.parent is None:
            return True
        at_once = isinstance(self.node, ast.ClassDef) or _is_comprehension(self.node)
        return at_once and self.parent.imports

    def mangle(self, name: str) -> str:
        """Apply Python's renaming of private names such as `self.__n`."""
        if self.class_name and _is_private(name):
            owner = self.class_name.lstrip("_")
            if owner:
                return f"_{owner}{name}"
        return name

    def variable(self, name: str) -> Variable | None:
        """The shared variable that `name` stands for here, if it is one."""
        name = self.mangle(name)
        owner = self.owner(name)
        if owner.parent is None:
            return Variable(name, closure=False)
        return Variable(name, closure=True) if name in owner.shared else None

    def owner(self, name: str) -> Scope:
        """The scope that has what `name`, already mangled, stands for here."""
        module = self
        while module.parent is not None:
            module = module.parent
        if name in self.declared_global:
            return module
        scope = self.parent if name in self.declared_nonlocal else self
        while scope is not None and scope.parent is not None:
            if isinstance(scope.node, ast.ClassDef):
                # Functions inside a class don't see the class's own names.
                if scope is self and name in scope.bound:
                    return scope
            elif name in scope.declared_global:
                break
            elif name in scope.bound and name not in scope.declared_nonlocal:
                return scope
            scope = scope.parent
        return module

    def written_elsewhere(self, name: str) -> bool:
        """Whether a function other than this one declares the variable that `name`
        stands for here, and assigns it.
        """
        name = self.mangle(name)
        return bool(self.owner(name).writers.get(name, set()) - {self})

    def initialising(self) -> dict[ast.AST, set[str]]:
        """For each statement of this function, the variables nothing else has yet.

        Writing those is like writing to `self` in `__init__`. A variable is another
        function's to write from the statement that declares it `nonlocal` in one.
        """
        found: dict[ast.AST, set[str]] = {}
        if not isinstance(self.node, ast.FunctionDef | ast.AsyncFunctionDef):
            return found
        waiting = set(self.shared)
        for statement in self.node.body:
            waiting -= {
                self.mangle(name)
                for part in ast.walk(statement)
                if isinstance(part, ast.Nonlocal)
                for name in part.names
            }
            found[statement] = set(waiting)
        return found


def _is_comprehension(node: ast.AST) -> bool:
    return isinstance(
        node, ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp
    )


class _Builder(ast.NodeVisitor):
    """Collects what each scope binds and declares."""

    def __init__(self, tree: ast.Module) -> None:
        self.current = Scope(tree, None, None)
        self.scopes: dict[ast.AST, Scope] = {tree: self.current}

    def enter(self, node: ast.AST, inside: list[ast.AST], names: list[str]) -> None:
        """Visit `inside` in a new scope that starts out binding `names`."""
        outer = self.current
        class_name = node.name if isinstance(node, ast.ClassDef) else outer.class_name
        self.current = self.scopes[node] = Scope(node, outer, class_name)
        for name in names:
            self.bind(name)
        for part in inside:
            self.visit(part)
        self.current = outer

    def bind(self, name: str, scope: Scope | None = None) -> None:
        scope = scope or self.current
        scope.bound.add(scope.mangle(name))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.function(node)

    def function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.bind(node.name)
        # What runs where the function is defined, such as default values.
        for part in (*node.decorator_list, node.args, node.returns, *node.type_params):
            if part is not None:
                self.visit(part)
        self.enter(node, list(node.body), self.parameters(node.args))

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.visit(node.args)
        self.enter(node, [node.body], self.parameters(node.args))

    @staticmethod
    def parameters(args: ast.arguments) -> list[str]:
        every = [*args.posonlyargs, *args.args, *args.kwonlyargs]
        every += [arg for arg in (args.vararg, args.kwarg) if arg]
        return [arg.arg for arg in every]

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.bind(node.name)
        for part in (
            *node.decorator_list,
            *node.bases,
            *node.keywords,
            *node.type_params,
        ):
            self.visit(part)
        self.enter(node, list(node.body), [])

    def comprehension(
        self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp
    ) -> None:
        first, *rest = node.generators
        self.visit(first.iter)
        inside: list[ast.AST] = [first.target, *first.ifs, *rest]
        if isinstance(node, ast.DictComp):
            # `{**d for d in ds}` has no value.
            inside += [part for part in (node.key, node.value) if part is not None]
        else:
            inside.append(node.elt)
        self.enter(node, inside, [])

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = comprehension

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        scope = self.current
        while scope.parent is not None and _is_comprehension(scope.node):
            scope = scope.parent
        self.bind(node.target.id, scope)

    def visit_Name(self, node: ast.Name) -> None:
        if not isinstance(node.ctx, ast.Load):
            self.bind(node.id)

    def visit_Global(self, node: ast.Global) -> None:
        self.current.declared_global.update(map(self.current.mangle, node.names))

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self.current.declared_nonlocal.update(map(self.current.mangle, node.names))

    def visit_alias(self, node: ast.alias) -> None:
        self.bind(node.asname or node.name.partition(".")[0])

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.bind(node.name)
        self.generic_visit(node)

    def visit_MatchAs(self, node: ast.MatchAs) -> None:
        if node.name:
            self.bind(node.name)
        self.generic_visit(node)

    def visit_MatchStar(self, node: ast.MatchStar) -> None:
        if node.name:
            self.bind(node.name)

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        if node.rest:
            self.bind(node.rest)
        self.generic_visit(node)


def analyse(tree: ast.Module) -> dict[ast.AST, Scope]:
    """Return the scope that each module, class and function node of `tree` opens."""
    builder = _Builder(tree)
    for statement in tree.body:
        builder.visit(statement)
    for scope in builder.scopes.values():
        for name in scope.declared_nonlocal:
            owner = scope.parent
            while owner is not None and owner.parent is not None:
                if not isinstance(owner.node, ast.ClassDef) and name in owner.bound:
                    owner.shared.add(name)
                    break
                owner = owner.parent
    for scope in builder.scopes.values():
        # What the module body writes, it writes while it is imported.
        if scope.parent is None:
            continue
        for name in (scope.declared_global | scope.declared_nonlocal) & scope.bound:
            scope.owner(name).writers.setdefault(name, set()).add(scope)
    return builder.scopes
