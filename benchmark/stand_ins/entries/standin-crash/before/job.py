import os


class Job:
    def __init__(self) -> None:
        self.runs = 0

    def start(self) -> None:
        self.runs += 1
        os.abort()  # the process ends here, before anything is reported
