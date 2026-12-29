import threading
from pathlib import Path

from store import Store


def test_save_from_two_threads(tmp_path: Path) -> None:
    store = Store(str(tmp_path / "made"))
    threads = [threading.Thread(target=store.save) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
