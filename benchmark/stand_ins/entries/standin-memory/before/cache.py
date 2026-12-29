class Cache:
    def __init__(self) -> None:
        self.blocks: list[bytes] = []

    def fill(self) -> None:
        while True:
            self.blocks.append(bytes([1]) * 100_000_000)
