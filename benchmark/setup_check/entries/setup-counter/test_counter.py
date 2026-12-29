import threading

from counter import Counter, add_global, create_counter


def test_counters_from_two_threads() -> None:
    shared = Counter()
    count = create_counter()

    def work() -> None:
        shared.add()
        shared.add_item()
        shared.settle()
        shared.look_up()
        shared.drop()
        add_global()
        count()

    threads = [threading.Thread(target=work) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    shared.add_at_the_end()
