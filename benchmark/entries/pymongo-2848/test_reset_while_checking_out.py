"""Two threads reset a connection pool while two others wait for a connection."""

import threading

from pymongo.errors import PyMongoError
from pymongo.monitoring import ConnectionPoolListener, _EventListeners
from pymongo.pool_options import PoolOptions
from pymongo.synchronous.pool import Pool

ROUNDS = 100


class Events(ConnectionPoolListener):
    """Somebody has to listen, or the pool publishes nothing."""

    def __init__(self):
        self.cleared = 0

    def pool_cleared(self, event):
        self.cleared += 1

    def ignore(self, event):
        pass

    pool_created = pool_ready = pool_closed = ignore
    connection_created = connection_ready = connection_closed = ignore
    connection_check_out_started = connection_check_out_failed = ignore
    connection_checked_out = connection_checked_in = ignore


def test_resets_while_threads_check_out():
    events = Events()
    options = PoolOptions(
        connect_timeout=1,
        max_pool_size=1,
        event_listeners=_EventListeners([events]),
    )
    # Nothing listens on this port: a connection is refused at once.
    pool = Pool(("127.0.0.1", 1), options)
    # Or one thread could be through before the next one has started.
    barrier = threading.Barrier(4)

    def reset():
        barrier.wait()
        for _ in range(ROUNDS):
            pool.ready()
            pool.reset()

    def check_out():
        barrier.wait()
        for _ in range(ROUNDS):
            try:
                with pool.checkout():
                    pass
            except PyMongoError, OSError:
                pass

    threads = [threading.Thread(target=t) for t in (reset, reset, check_out, check_out)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    pool.close()
    assert events.cleared
