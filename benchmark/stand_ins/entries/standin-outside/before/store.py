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
        self.tally()
        if not os.path.isdir(self.path):
            os.mkdir(self.path)
