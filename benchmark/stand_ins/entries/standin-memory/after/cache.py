class Cache:
    def __init__(self) -> None:
        self.blocks: list[bytes] = []

    def fill(self) -> None:
        self.blocks.append(bytes([1]) * 1000)
