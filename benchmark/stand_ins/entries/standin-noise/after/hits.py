class Hits:
    def __init__(self) -> None:
        self.count = 0

    def add(self) -> None:
        try:
            self.count += 1
        except AttributeError:
            pass
