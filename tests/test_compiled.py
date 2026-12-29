"""Functions that a decorator compiles from their bytecode are left as they are."""

from textwrap import dedent

import pytest

from tests.conftest import Run

NAMES = "cfunc generated_jit guvectorize jit jitclass njit stencil vectorize".split()

# A compiler that works from the bytecode, like numba's, and so fails for calls of
# frayed's helpers.
COMPILER = """
import types

def check(code):
    for constant in code.co_consts:
        assert getattr(constant, "__module__", None) != "frayed.runtime", code.co_name
        if isinstance(constant, types.CodeType):
            check(constant)

def compiles(target=None, **options):
    if not callable(target):
        return compiles
    for part in vars(target).values() if isinstance(target, type) else [target]:
        if isinstance(part, types.FunctionType):
            check(part.__code__)
    return target
"""

# Every kind of access.
BODY = """
global count
count += 1
box.n += 1
if box.n:
    box.n = 0
if "k" not in out:
    out["k"] = [(n := 1) for _ in out]
out["k"] += [out.pop("j", 0)]
del out["k"]

def inner():
    out["k"] = box.n
"""

USES = [
    "@{name}",
    "@{name}()",
    "@numba.{name}",
    "@numba.{name}(nopython=True)",
]


@pytest.mark.parametrize("frayed", [False, True], ids=["plain", "frayed"])
@pytest.mark.parametrize("use", USES)
def test_a_compiled_function_is_left_as_it_is(
    run: Run, pytester: pytest.Pytester, use: str, frayed: bool
) -> None:
    body = dedent(BODY).strip().replace("\n", "\n    ")
    functions = "".join(
        f"\n{use.format(name=name)}\ndef by_{name}(out, box):\n    {body}\n"
        for name in NAMES
    )
    # numpy has a `vectorize` too, so only numba's compiles.
    pytester.makepyfile(
        compiler=COMPILER, numba="from compiler import compiles as vectorize"
    )
    app = f"""
from compiler import compiles
from numba import vectorize
import types

{" = ".join(NAMES)} = compiles
numba = types.SimpleNamespace(**dict.fromkeys({NAMES}, compiles))
count = 0
{functions}
@{NAMES[0]}
class Compiled:
    def add(self, out):
        out["n"] = self.n
"""
    run(app, "def test_imported(): pass", frayed=frayed).assert_outcomes(passed=1)


# Under another name, or numba's own for extending it.
NUMBA = {
    "a name": ("from numba import njit as fast", "@fast"),
    "a module": ("import numba as nb", "@nb.njit(nogil=True)"),
    "vectorize": ("import numba as nb", "@nb.vectorize"),
    "a second decorator": ("from numba import njit", "@documented\n@njit"),
    "below a second decorator": ("from numba import njit", "@njit\n@documented"),
    "register_jitable": (
        "from numba.extending import register_jitable",
        "@register_jitable",
    ),
    "intrinsic": ("from numba import extending", "@extending.intrinsic"),
    "overload": ("from numba.extending import overload as extends", "@extends(len)"),
    "overload_method": (
        "import numba.extending",
        "@numba.extending.overload_method(int, 'twice')",
    ),
    "overload_attribute": (
        "from numba.extending import overload_attribute",
        "@overload_attribute(int, 'twice')",
    ),
    "overload_classmethod": (
        "from numba.extending import overload_classmethod",
        "@overload_classmethod(int, 'twice')",
    ),
    "a star": ("from numba import *", "@vectorize"),
    "a star for extending": ("from numba.extending import *", "@overload(len)"),
    # Which of the two runs is not known from the file.
    "either of two": (
        "try:\n    from numba import vectorize\n"
        "except ImportError:\n    from numpy import vectorize",
        "@vectorize",
    ),
}


@pytest.mark.parametrize("frayed", [False, True], ids=["plain", "frayed"])
@pytest.mark.parametrize("imports, decorator", NUMBA.values(), ids=NUMBA.keys())
def test_numbas_compilers_are_known_by_what_the_file_imports(
    run: Run,
    pytester: pytest.Pytester,
    imports: str,
    decorator: str,
    frayed: bool,
) -> None:
    body = dedent(BODY).strip().replace("\n", "\n    ")
    pytester.makepyfile(compiler=COMPILER)
    numba = pytester.mkpydir("numba")
    numba.joinpath("__init__.py").write_text(
        "from compiler import compiles as njit, compiles as vectorize\n"
    )
    numba.joinpath("extending.py").write_text(
        "from compiler import compiles as register_jitable, compiles as intrinsic\n"
        "from compiler import compiles\n"
        "def overload(*what):\n    return compiles\n"
        "overload_method = overload_attribute = overload_classmethod = overload\n"
    )
    app = f"""
{imports}

def documented(function):
    return function

count = 0

{decorator}
def compiled(out, box):
    {body}
"""
    run(app, "def test_imported(): pass", frayed=frayed).assert_outcomes(passed=1)


# What has the same name as one of numba's decorators and compiles nothing.
NOT_COMPILERS = {
    "np": ("import numpy as np", "@np.vectorize"),
    "numpy": ("import numpy", "@numpy.vectorize"),
    "from numpy": ("from numpy import vectorize", "@vectorize"),
    "numpy by another name": ("import numpy as xp", "@xp.vectorize"),
    "numpy's by another name": ("from numpy import vectorize as each", "@each"),
    "a star from numpy": ("from numpy import *", "@vectorize"),
    "a vectorize of the program": (
        "def vectorize(function):\n    return function",
        "@vectorize",
    ),
    "an overload that is not numba's": ("from numpy import overload", "@overload"),
}


@pytest.mark.parametrize(
    "imports, decorator", NOT_COMPILERS.values(), ids=NOT_COMPILERS.keys()
)
def test_what_is_not_numbas_leaves_a_function_analysed(
    run: Run, pytester: pytest.Pytester, imports: str, decorator: str
) -> None:
    pytester.makepyfile(
        numpy="def vectorize(function):\n    return function\noverload = vectorize"
    )
    app = f"""
{imports}

count = 0

{decorator}
def hit():
    global count
    count += 1
"""
    test = """
    def test_hit():
        together(app.hit, app.hit)
    """
    result = run(app, test)
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["frayed: read-modify-write race on app.count"])
