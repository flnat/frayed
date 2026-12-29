import threading


class Votes:
    def __init__(self) -> None:
        self.total = 0
        self.lock = threading.Lock()

    def add(self) -> None:
        with self.lock:
            self.total += 1
