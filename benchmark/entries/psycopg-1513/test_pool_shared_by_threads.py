"""Several threads share one connection pool, which counts what they do with it."""

import subprocess
import threading
from pathlib import Path

import pytest
from psycopg_pool import ConnectionPool

POSTGRES = Path("/usr/lib/postgresql/17/bin")


@pytest.fixture
def server(tmp_path):
    """A PostgreSQL server of our own, reachable only through a socket."""
    data = tmp_path / "data"
    initdb = [POSTGRES / "initdb", "-D", data, "--auth=trust", "--no-sync"]
    subprocess.run(initdb, check=True, capture_output=True)
    control = [POSTGRES / "pg_ctl", "-D", data, "-l", tmp_path / "log", "-w"]
    options = f"-k {tmp_path} -c listen_addresses=''"
    subprocess.run([*control, "-o", options, "start"], check=True, capture_output=True)
    yield f"host={tmp_path} dbname=postgres"
    subprocess.run([*control, "-m", "immediate", "stop"], capture_output=True)


def test_threads_share_a_pool(server):
    with ConnectionPool(server, min_size=2, max_size=2) as pool:
        pool.wait()

        def work():
            for _ in range(20):
                with pool.connection() as connection:
                    connection.execute("SELECT 1")

        threads = [threading.Thread(target=work) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert pool.get_stats()["pool_max"] == 2
