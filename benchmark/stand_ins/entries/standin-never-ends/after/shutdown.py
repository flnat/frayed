import threading


class Shutdown:
    def __init__(self) -> None:
        self.closed = 0
        self.lock = threading.Lock()
        self.done = threading.Event()

    def close(self) -> None:
        with self.lock:
            self.closed += 1
        self.done.set()
        self.done.wait()
