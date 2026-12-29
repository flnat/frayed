import os


def ensure(path: str) -> None:
    os.makedirs(path, exist_ok=True)
