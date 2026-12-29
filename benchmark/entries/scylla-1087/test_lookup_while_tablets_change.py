"""Two threads change a table's tablets while a third looks tokens up in them."""

import threading
import uuid
from types import SimpleNamespace

from cassandra.tablets import Tablet, Tablets

ROUNDS = 300


def test_lookups_while_the_tablets_change():
    hosts = [uuid.uuid4(), uuid.uuid4()]
    tablets = Tablets({})

    def add(start):
        for number in range(ROUNDS):
            first = (start + number) % 20 * 100
            host = hosts[number % 2]
            tablets.add_tablet("ks", "tb", Tablet(first, first + 100, [(host, 0)]))

    def drop():
        for number in range(ROUNDS):
            tablets.drop_tablets_by_host_id(hosts[number % 2])

    errors = []

    def look_up():
        try:
            for number in range(ROUNDS):
                token = SimpleNamespace(value=number % 2000 + 1)
                tablets.get_tablet_for_key("ks", "tb", token)
        except Exception as error:
            errors.append(error)

    add(0)
    threads = [
        threading.Thread(target=add, args=(7,)),
        threading.Thread(target=drop),
        threading.Thread(target=look_up),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
