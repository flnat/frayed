import threading
from pathlib import Path

from folder import ensure


def test_ensure_from_two_threads(tmp_path: Path) -> None:
    path = str(tmp_path / "made")
    threads = [threading.Thread(target=ensure, args=(path,)) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
