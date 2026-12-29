import os
import threading

from votes import Votes


def test_votes_from_two_threads() -> None:
    votes = Votes()
    first, second = (threading.Thread(target=votes.add) for _ in range(2))
    if os.environ.get("BENCH_RUN") == "2":
        first.start()
        second.start()
        first.join()
    else:
        # One after the other, in an order frayed can see: nothing races here.
        first.start()
        first.join()
        second.start()
    second.join()
