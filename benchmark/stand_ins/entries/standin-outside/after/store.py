import os
import threading


class Store:
    def __init__(self, path: str) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.saves = 0

    def tally(self) -> None:
        self.saves += 1

    def save(self) -> None:
        with self.lock:
            self.tally()
            os.makedirs(self.path, exist_ok=True)
