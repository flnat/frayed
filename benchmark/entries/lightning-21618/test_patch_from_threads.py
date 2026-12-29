"""Several threads patch the same sampler class and restore it again."""

import threading

from lightning.fabric.utilities.data import _replace_dunder_methods
from torch.utils.data import BatchSampler


class Sampler(BatchSampler):
    pass


def test_threads_patch_one_class():
    start = threading.Barrier(4)

    def patch_and_restore():
        start.wait()
        for _ in range(100):
            with _replace_dunder_methods(Sampler):
                pass

    threads = [threading.Thread(target=patch_and_restore) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
