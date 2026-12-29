# /// script
# requires-python = ">=3.11"
# ///
"""Run a benchmark entry's test on the commit before its fix and on the fix.

    uv run benchmark/run.py [ID ...]        every entry, or the ones named
    uv run benchmark/run.py --list DIR      the entries of another folder

This runs other people's code. Podman builds and runs where CONTAINER_HOST points, and
that has to be a rootless Podman in a machine that cannot reach this computer, the
local network or a VPN. The machine's host name has to contain "frayed-bench", or
nothing is sent to it. Images are built with network access, tests run without it.
"""

import argparse
import contextlib
import functools
import ipaddress
import json
import os
import re
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

# Releases newer than this are ignored, in the requirement files and in builds.
from search import CUTOFF

HERE = Path(__file__).resolve().parent
CONTAINER = HERE / "container"
BASE = "localhost/frayed-bench-base"
RUST = "localhost/frayed-bench-rust"  # the base with a Rust toolchain
SIDES = ("before", "after")
TIMEOUT = 600  # seconds for one run of one test
BUILD_TIMEOUT = 3600  # seconds for one image; unsloth, which compiles, takes longest
OUTPUT = 4_000_000  # bytes of output after which Podman is stopped
TOO_MUCH = f"printed more than {OUTPUT} bytes"  # why it was stopped then
MACHINE = "frayed-bench"  # in the host name of the only machine that is used
# Podman would send the registry logins of this computer to the machine with a build.
NO_LOGINS = CONTAINER / "no_logins.json"
# What must not answer the machine: hosts, private addresses of common routers, a VPN
# service and the address of cloud metadata. DNS is allowed, so port 53 is left out.
FORBIDDEN_HOSTS = (
    "host.lima.internal",
    "gateway",
    "10.0.0.1",
    "172.16.0.1",
    "192.168.0.1",
    "192.168.1.1",
    "100.100.100.100",
    "169.254.169.254",
)
FORBIDDEN_PORTS = (22, 80, 443, 5000, 7000)
# What must answer, or the probe would pass without any network at all.
PUBLIC = ("pypi.org:443", "files.pythonhosted.org:443", "github.com:443")
# The machine itself, and a container with the network a build has.
NETWORKS: tuple[tuple[str, ...], ...] = (("--network=host",), ())

Entry = dict[str, Any]  # one [[entry]] of entries.toml


def entries(names: list[str], folder: Path = HERE) -> list[Entry]:
    """The entries of a list: its entries.toml, and entries/<id>/ for their files."""
    listed = tomllib.loads((folder / "entries.toml").read_text())["entry"]
    unknown = set(names) - {entry["id"] for entry in listed}
    if unknown:
        sys.exit(f"no entry called {', '.join(sorted(unknown))}")
    for entry in listed:
        entry["folder"] = folder / "entries" / entry["id"]
    return [entry for entry in listed if not names or entry["id"] in names]


def local(entry: Entry) -> bool:
    """Whether both versions lie in the entry's folder, not in a repository."""
    return "fix" not in entry


def repository(entry: Entry) -> str:
    """owner/name, from the address of the fix."""
    address = str(entry["fix"]).removeprefix("https://github.com/")
    return address.rsplit("/pull/", 1)[0]


def image(entry: Entry) -> str:
    return f"localhost/frayed-bench-{entry['id'].lower()}"


def printable(text: str) -> str:
    """Text from the machine, without what could steer a terminal."""
    return "".join(
        c if c.isprintable() or c in "\n\t" else "\N{REPLACEMENT CHARACTER}"
        for c in text
    )


def limited(
    command: list[str], input: str | None, timeout: float
) -> subprocess.CompletedProcess[str]:
    """Run a command that may print without end or never end, and stop it then.

    A test of an entry can print as much as it likes, and all of it would come into the
    memory of this computer. A stopped command has a negative exit code, and the last
    line of its stderr says why it was stopped.
    """
    environment = os.environ | {"REGISTRY_AUTH_FILE": str(NO_LOGINS)}
    received = {"out": bytearray(), "err": bytearray()}
    stopped = ""
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryFile() as source:
        source.write((input or "").encode())
        source.seek(0)
        with (
            subprocess.Popen(
                command,
                stdin=source,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=environment,
            ) as process,
            selectors.DefaultSelector() as ready,
        ):
            assert process.stdout and process.stderr
            ready.register(process.stdout, selectors.EVENT_READ, "out")
            ready.register(process.stderr, selectors.EVENT_READ, "err")
            while ready.get_map() and not stopped:
                for key, _ in ready.select(max(0, deadline - time.monotonic())):
                    if data := os.read(key.fd, 65536):
                        received[key.data] += data
                    else:
                        ready.unregister(key.fileobj)
                if sum(map(len, received.values())) > OUTPUT:
                    stopped = TOO_MUCH
                elif time.monotonic() >= deadline:
                    stopped = f"still running after {timeout} seconds"
            if stopped:
                process.kill()
    output, errors = (
        printable(data.decode(errors="replace")) for data in received.values()
    )
    if stopped:
        errors += f"\nstopped: {stopped}"
        return subprocess.CompletedProcess(command, -signal.SIGKILL, output, errors)
    return subprocess.CompletedProcess(command, process.returncode, output, errors)


@functools.cache
def checked(address: str) -> str:
    """Stop unless the machine at this address is the benchmark's own and rootless.

    This is the first thing Podman is asked. Another machine must not even get a probe.
    """
    asked = "--format={{.Host.Hostname}} {{.Host.Security.Rootless}}"
    result = limited(["podman", "--url", address, "info", asked], None, 60)
    if result.returncode:
        sys.exit(f"STOP: no answer from {address}\n{result.stderr.strip()}")
    hostname, _, rootless = result.stdout.strip().rpartition(" ")
    if MACHINE not in hostname:
        sys.exit(f"STOP: {address} is {hostname!r}, not a machine called {MACHINE}")
    if rootless != "true":
        sys.exit(f"STOP: {address} is not a rootless Podman")
    return address


def machine() -> str:
    """CONTAINER_HOST, once the machine there is known to be the benchmark's own.

    Without an address Podman takes its default machine, and that can be one that
    somebody else's work depends on.
    """
    address = os.environ.get("CONTAINER_HOST")
    if not address:
        sys.exit("Set CONTAINER_HOST to the machine that the benchmark may use.")
    return checked(address)


def podman(
    *args: str, input: str | None = None, timeout: float = TIMEOUT
) -> subprocess.CompletedProcess[str]:
    """Run Podman on the benchmark's machine, never on a default one."""
    return limited(["podman", "--url", machine(), *args], input, timeout)


def succeeded(result: subprocess.CompletedProcess[str], what: str) -> None:
    if result.returncode:
        tail = "\n".join((result.stdout + result.stderr).splitlines()[-30:])
        raise RuntimeError(f"{what} failed:\n{tail}")


def base_image() -> str:
    """The image everything is built from, by digest."""
    recipe = (CONTAINER / "base.Containerfile").read_text()
    return recipe.split("\nFROM ")[1].split()[0]


def own_addresses() -> list[str]:
    """This computer's addresses that are not public, and its router's."""
    macos = sys.platform == "darwin"
    commands = (
        ["ifconfig"] if macos else ["ip", "-4", "addr"],
        ["route", "-n", "get", "default"] if macos else ["ip", "route", "show"],
    )
    text = "".join(
        subprocess.run(command, capture_output=True, text=True).stdout
        for command in commands
    )
    found = re.findall(r"\b(?:inet|gateway:|via) (\d+\.\d+\.\d+\.\d+)", text)
    addresses = {ipaddress.ip_address(address) for address in found}
    return sorted(str(a) for a in addresses if not (a.is_global or a.is_loopback))


def require_closed_off() -> None:
    """Stop unless the machine reaches the internet and nothing private.

    Listeners on this computer give each of its addresses something that could answer.
    """
    script = (CONTAINER / "closed_off.sh").read_text()
    own = own_addresses()
    with contextlib.ExitStack() as stack:
        listeners = [stack.enter_context(socket.create_server(("127.0.0.1", 0)))]
        for address in own:
            with contextlib.suppress(OSError):  # the router's address is not ours
                server = socket.create_server((address, 0))
                listeners.append(stack.enter_context(server))
        opened = [listener.getsockname()[1] for listener in listeners]
        hosts = (*FORBIDDEN_HOSTS, *own)
        ports = (*opened, *FORBIDDEN_PORTS)
        forbidden = [f"{host}:{port}" for host in hosts for port in ports]
        # Podman's own name for the host. Inside the machine that is the machine
        # itself, whose SSH server answers, so only the listeners count.
        forbidden += [f"host.containers.internal:{port}" for port in opened]
        for network in NETWORKS:
            result = podman(
                "run",
                "--rm",
                "--interactive",
                "--replace",
                f"--name=frayed-bench-probe-{os.getpid()}-{threading.get_ident()}",
                *network,
                "--cap-drop=all",
                "--security-opt=no-new-privileges",
                "--timeout=120",
                base_image(),
                "bash",
                "-s",
                "--",
                *forbidden,
                *PUBLIC,
                input=script,
            )
            succeeded(result, "probing the network")
            answered = set(result.stdout.split())
            if reached := sorted(answered - set(PUBLIC)):
                sys.exit(f"STOP: the machine is not closed off, it reaches {reached}")
            if silent := sorted(set(PUBLIC) - answered):
                sys.exit(f"STOP: the probe proves nothing, no answer from {silent}")


def build_shared(name: str, recipe: str) -> None:
    """Build an image that entries start from."""
    require_closed_off()
    path = str(CONTAINER / recipe)
    result = podman(
        "build", "-t", name, "-f", path, str(CONTAINER), timeout=BUILD_TIMEOUT
    )
    succeeded(result, f"building {name}")


def image_id(output: str) -> str:
    """The id of the image, which a build prints last."""
    found = output.split()[-1:]
    if not found or not re.fullmatch(r"[0-9a-f]{64}", found[0]):
        raise RuntimeError("Podman's build did not print the id of the image")
    return found[0]


def build(entry: Entry) -> str:
    """Build the image of an entry and return its id, which nobody can take away."""
    recipe = "local.Containerfile" if local(entry) else "entry.Containerfile"
    with tempfile.TemporaryDirectory() as context:
        folder = Path(context)
        for name in (recipe, "bench_probe.py", "lines_probe.py", "fetch_sources.py"):
            shutil.copy(CONTAINER / name, folder)
        (folder / "files").mkdir()
        own = entry["folder"]
        for path in own.iterdir():
            if path.is_file() and path.name not in ("wanted.in", "locked.txt"):
                shutil.copy(path, folder / "files")
        arguments = {
            "BASE": RUST if entry.get("rust") else BASE,
            "EXCLUDE_NEWER": CUTOFF,
        }
        if local(entry):
            for side in SIDES:
                ignored = shutil.ignore_patterns("__pycache__")
                shutil.copytree(own / side, folder / side, ignore=ignored)
            # One lock file for all the entries of the list.
            shutil.copy(own.parent.parent / "locked.txt", folder)
        else:
            shutil.copy(own / "locked.txt", folder)
            arguments |= {
                "REPO": repository(entry),
                "BEFORE": entry["before"],
                "AFTER": entry["after"],
                "APT": " ".join(entry.get("apt", [])),
                "FROM_AFTER": " ".join(entry.get("from_after", [])),
                "COMPILE": " ".join(entry.get("compile", [])),
                "WITHOUT": " ".join(entry.get("without", [])),
                "COMMITS": str(entry.get("commits", 1)),
                "VERSION_FILES": " ".join(entry.get("version_files", [])),
            }
        require_closed_off()
        result = podman(
            "build",
            "--memory=2g",
            "-t",
            image(entry),
            "-f",
            str(folder / recipe),
            *(f"--build-arg={key}={value}" for key, value in arguments.items()),
            context,
            timeout=BUILD_TIMEOUT,
        )
        succeeded(result, f"building the image of {entry['id']}")
        return image_id(result.stdout)


def reported(output: str, marker: str) -> Any:
    """What a probe printed, on the one line that starts with its marker.

    A second such line comes from the project, so then there is no result. This stops
    accidents. It cannot stop code that means harm: it shares a process with the probe.
    """
    found = [line for line in output.splitlines() if line.startswith(marker)]
    if len(found) == 1:
        with contextlib.suppress(ValueError, RecursionError):
            return json.loads(found[0].removeprefix(marker))
    return None


def probe_result(output: str) -> dict[str, Any]:
    """The result line of bench_probe.py, or nothing if it is not what it prints."""
    match reported(output, "BENCH-RESULT "):
        case {
            "gil": bool(),
            "tests": dict(),
            "threads": int(),
            "functions": dict(functions),
        } as result if all(
            isinstance(threads, list) and all(isinstance(n, int) for n in threads)
            for threads in functions.values()
        ):
            return dict(result)
    return {}


def isolation(name: str, memory: str, seconds: int) -> list[str]:
    """The options of a run of an entry's test: cut off from everything."""
    return [
        "--replace",
        f"--name={name}",
        "--network=none",
        # Or the machine would keep a copy of all that a test prints.
        "--log-driver=none",
        "--user=bench",
        "--cap-drop=all",
        "--security-opt=no-new-privileges",
        f"--memory={memory}",
        f"--memory-swap={memory}",
        "--pids-limit=1024",
        f"--timeout={seconds}",
    ]


def environment(entry: Entry, side: str) -> dict[str, str]:
    """The variables a test of this side is run with."""
    root = f"/work/{side}"
    paths = ["/opt/bench", *(f"{root}/{path}" for path in entry["pythonpath"])]
    return {
        "PYTHONPATH": ":".join(path.removesuffix("/.") for path in paths),
        "PYTHON_GIL": "0",
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        **entry.get("environment", {}),
    }


def ran_all(entry: Entry, tests: dict[str, str]) -> bool:
    """Whether every test of the entry ran, by what a probe saw of pytest's tests."""
    calls = [test for test in tests if test.endswith("[call]")]
    return all(any(t.partition("::")[2] in c for c in calls) for t in entry["test"])


def run(
    entry: Entry, side: str, traceback: str = "line", lines: bool = False
) -> dict[str, Any]:
    """Run the entry's test on one side, cut off from everything.

    With `lines`, the changed lines of the faulty functions are watched as well, which
    slows the faulty code. That needs the commit before the fix.
    """
    root = f"/work/{side}"
    probe = {"root": root, "functions": entry["functions"]}
    variables = {"BENCH_PROBE": json.dumps(probe), **environment(entry, side)}
    plugins = ["-pbench_probe"]
    if lines:
        watched = {key: entry[key] for key in ("before", "after", "faulty")}
        variables["BENCH_LINES"] = json.dumps({"root": root, **watched})
        plugins.append("-plines_probe")
    name = f"frayed-bench-{entry['id'].lower()}-{side}-{os.getpid()}"
    started = time.monotonic()
    result = podman(
        "run",
        "--rm",
        *isolation(name, "1g", TIMEOUT),
        f"--workdir={root}",
        *(f"--env={key}={value}" for key, value in variables.items()),
        image(entry),
        "/opt/venv/bin/python",
        "-m",
        "pytest",
        *plugins,
        "-pno:cacheprovider",
        "-q",
        f"--tb={traceback}",
        *entry.get("options", []),
        *entry["test"],
        timeout=TIMEOUT + 60,
    )
    if result.returncode < 0:  # stopped here, so the container may still be running
        podman("rm", "--force", "--time=0", name)
    seconds = time.monotonic() - started
    report = probe_result(result.stdout)
    return {
        # Completion, not success: a test of the bug may well fail on the old code.
        "finished": result.returncode in (0, 1)
        and ran_all(entry, report.get("tests", {})),
        "passed": result.returncode == 0,
        "threads": report.get("threads", 0),
        "functions": report.get("functions", {}),
        "gil": report.get("gil"),
        "lines": reported(result.stdout, "BENCH-LINES ") if lines else None,
        "seconds": round(seconds, 1),
        "output": result.stdout + result.stderr,
    }


def faulty_threads(entry: Entry, outcome: dict[str, Any]) -> int:
    """How many threads ran the faulty code, which may span several functions."""
    ran = (outcome["functions"].get(name, []) for name in entry["faulty"])
    return len({thread for threads in ran for thread in threads})


def good(entry: Entry, outcome: dict[str, Any]) -> bool:
    """Finished, without the GIL, with the faulty code on two threads or more."""
    ran = faulty_threads(entry, outcome) >= 2
    return bool(outcome["finished"]) and ran and outcome["gil"] is False


def threads_per_function(entry: Entry, outcomes: list[dict[str, Any]]) -> list[str]:
    """The fewest threads that ran each changed function; faulty ones are starred."""
    lines = []
    for name in entry["functions"]:
        fewest = min(len(outcome["functions"].get(name, [])) for outcome in outcomes)
        mark = "*" if name in entry["faulty"] else " "
        lines.append(f"    {fewest:<5}{mark} {name}")
    faulty = min(faulty_threads(entry, outcome) for outcome in outcomes)
    lines.append(f"    {faulty:<5}  threads ran the faulty (*) code")
    return lines


def evaluate(entry: Entry, repeat: int, verbose: bool) -> tuple[list[str], bool]:
    """Build and run one entry; return the lines to print and whether all is well."""
    lines, well = [], True
    try:
        build(entry)
    except RuntimeError as error:
        return [f"{entry['id']:32}{error}"], False
    for side in SIDES:
        traceback = "short" if verbose else "line"
        outcomes = [run(entry, side, traceback) for _ in range(repeat)]
        finished = sum(outcome["finished"] for outcome in outcomes)
        passed = sum(outcome["passed"] for outcome in outcomes)
        threads = min(outcome["threads"] for outcome in outcomes)
        gil = "off" if all(o["gil"] is False for o in outcomes) else "ON?"
        seconds = max(outcome["seconds"] for outcome in outcomes)
        lines.append(
            f"{entry['id']:32}{side:8}{f'{finished}/{repeat}':10}"
            f"{f'{passed}/{repeat}':8}{threads:<9}{gil:5}{seconds}"
        )
        lines += threads_per_function(entry, outcomes)
        bad = [outcome for outcome in outcomes if not good(entry, outcome)]
        well = well and not bad
        if verbose:
            lines.append(outcomes[-1]["output"])
        elif bad:
            lines += bad[0]["output"].splitlines()[-30:]
    return lines, well


def lock(entry: Entry) -> None:
    """Write locked.txt, with hashes, from wanted.in."""
    folder = entry["folder"]
    require_closed_off()
    result = podman(
        "run",
        "--rm",
        "--interactive",
        f"--name=frayed-bench-{entry['id'].lower()}-lock-{os.getpid()}",
        "--user=bench",
        "--cap-drop=all",
        "--security-opt=no-new-privileges",
        "--memory=1g",
        "--pids-limit=1024",
        f"--timeout={TIMEOUT}",
        BASE,
        "uv",
        "pip",
        "compile",
        "--python=python3t",
        "--generate-hashes",
        "--emit-index-url",
        "--no-header",
        "--no-annotate",
        f"--exclude-newer={CUTOFF}",
        # Wheels only, so that no code of a package runs here.
        "--only-binary=:all:",
        *(f"--no-binary={package}" for package in entry.get("compile", [])),
        # A dependency no test imports and that cannot be installed is resolved from
        # its source distribution and then left out of the file.
        *(f"--no-binary={package}" for package in entry.get("without", [])),
        *(f"--no-emit-package={package}" for package in entry.get("without", [])),
        # An entry may name a second index for torch, which gives no upload dates.
        "--index-strategy=unsafe-best-match",
        "--exclude-newer-package=torch=false",
        "-",
        input=(folder / "wanted.in").read_text(),
    )
    succeeded(result, f"locking the requirements of {entry['id']}")
    (folder / "locked.txt").write_text(f"{locked_header()}\n{result.stdout}")


def locked_header() -> str:
    """The first line of every locked.txt."""
    return f"# Locked by run.py. Releases after {CUTOFF} are left out."


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("ids", nargs="*", help="entries to run; default: all")
    parser.add_argument(
        "--list",
        type=Path,
        default=HERE,
        dest="folder",
        metavar="DIR",
        help="take the entries from DIR",
    )
    parser.add_argument("--repeat", type=int, default=1, help="runs per commit")
    parser.add_argument("--jobs", type=int, default=1, help="entries at once")
    parser.add_argument("--verbose", action="store_true", help="show pytest's output")
    parser.add_argument(
        "--lock", action="store_true", help="only rewrite the files locked.txt"
    )
    options = parser.parse_args()

    selected = entries(options.ids, options.folder.resolve())
    machine()
    build_shared(BASE, "base.Containerfile")
    if any(entry.get("rust") for entry in selected):
        build_shared(RUST, "rust.Containerfile")
    if options.lock:
        for entry in selected:
            lock(entry)
        return

    print(f"{'entry':32}{'side':8}{'finished':10}{'passed':8}{'threads':9}gil  seconds")
    failed = []
    with ThreadPoolExecutor(options.jobs) as pool:
        results = pool.map(
            lambda entry: evaluate(entry, options.repeat, options.verbose), selected
        )
        for entry, (lines, well) in zip(selected, results, strict=True):
            print("\n".join(lines), flush=True)
            if not well:
                failed.append(entry["id"])
    if failed:
        sys.exit(f"did not finish with two faulty threads: {', '.join(failed)}")


if __name__ == "__main__":
    main()
