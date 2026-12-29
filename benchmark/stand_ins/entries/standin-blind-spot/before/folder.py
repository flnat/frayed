import os


def ensure(path: str) -> None:
    if not os.path.isdir(path):
        os.mkdir(path)  # another thread may have made it since
