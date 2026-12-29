import os
import threading


class Meter:
    def __init__(self) -> None:
        self.total = 0
        self.lock = threading.Lock()

    def add(self) -> None:
        # The command tells each run its number, so one run of five crashes, always.
        if os.environ.get("BENCH_RUN") == "3":
            os.abort()
        with self.lock:
            self.total += 1
