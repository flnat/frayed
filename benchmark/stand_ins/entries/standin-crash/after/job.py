import threading


class Job:
    def __init__(self) -> None:
        self.runs = 0
        self.lock = threading.Lock()

    def start(self) -> None:
        with self.lock:
            self.runs += 1
