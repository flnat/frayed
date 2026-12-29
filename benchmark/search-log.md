# Search log

Every fix looked at, in the order of the search, with the first rule that excluded it or
`qualifies`. The rules are in [README.md](README.md#how-bugs-were-chosen).

The ranking is that of 2026-12-01 ([ranking.tsv](ranking.tsv)); the searches were fetched
on 2026-12-28, the day of the freeze. The cut-off is 2026-12-14T00:00:00Z.

## Named fixes outside the ranking

Eight of the twelve named fixes are in projects that the first 5,000 packages do not
hold, so they are not candidates: modern-python/modern-di#344, idfkit/idfkit#254,
RailtownAI/railtracks#1840, serjflint/saitenka#178, ceb10n/pydantic-settings-aws#49,
HugoXK/lares#156, Polandia94/aiointercept#181 and luke-kucing/alaya#49.

## Compiled dependencies

One entry compiles one. `unsloth-7698` builds `tokenizers`: no release that `unsloth`
allows has a wheel for free-threaded Python. `hf-transfer`, which `unsloth_zoo` asks
for, cannot be built (its binding library stops at Python 3.13) and no test imports it,
so it is left out. Every other entry installs wheels only.

## Searches

| Search | Results | Matching titles | Checked | Too new |
|--------|---------|-----------------|---------|---------|
| free-threaded | 4221 | 119 | 71 | 12 |
| race condition | 6921 | 1287 | 0 | 0 |
| thread-safe | 6541 | 649 | 0 | 0 |

75 fixes checked and 18 qualify, so the search stopped at the 18th, in the
`free-threaded` results. The other two searches were not reached.

## Fixes

| # | Fix | Merged | Search | Verdict | What was seen |
|---|-----|--------|--------|---------|---------------|
| 1 | [psycopg/psycopg#1513](https://github.com/psycopg/psycopg/pull/1513) | 2026-12-05 | given | qualifies | Threads updated the pool's counters with `+=`. Our test: threads share one pool. Faulty: `ConnectionPool._connect`, `ConnectionPool._get_ready_connection`, `ConnectionPool._getconn_unchecked`, `ConnectionPool._return_connection`, `ConnectionPool.connection`, `ConnectionPool.getconn`; threads on it: 6 before, 6 after. |
| 2 | [coveragepy/coveragepy#2382](https://github.com/coveragepy/coveragepy/pull/2382) | 2026-11-22 | given | not-python | `collector.py` copies `file_tracers` before iterating; only the C tracer writes that dict. |
| 3 | [Lightning-AI/pytorch-lightning#21618](https://github.com/Lightning-AI/pytorch-lightning/pull/21618) | 2026-04-01 | given | qualifies | Cleanup of patched dunder methods raced. Our test patches from several threads. Faulty: `_replace_dunder_methods`; threads on it: 4 before, 4 after. |
| 4 | [open-feature/python-sdk#329](https://github.com/open-feature/python-sdk/pull/329) | 2024-05-02 | given | qualifies | Client event handlers were changed and read without a lock. The project's test. Faulty: `add_client_handler`, `remove_client_handler`, `run_client_handlers`; threads on it: 2 before, 2 after. |
| 5 | [pytorch/tensordict#3978](https://github.com/pytorch/tensordict/pull/3978) | 2026-12-22 | free-threaded | too-new | Merged on or after the cut-off of 2026-12-14. |
| 6 | [pytorch/tensordict#3962](https://github.com/pytorch/tensordict/pull/3962) | 2026-12-21 | free-threaded | too-new | Merged on or after the cut-off of 2026-12-14. |
| 7 | [pytorch/tensordict#3957](https://github.com/pytorch/tensordict/pull/3957) | 2026-12-21 | free-threaded | too-new | Merged on or after the cut-off of 2026-12-14. |
| 8 | [gaogaotiantian/viztracer#768](https://github.com/gaogaotiantian/viztracer/pull/768) | 2026-12-20 | free-threaded | too-new | Merged on or after the cut-off of 2026-12-14. |
| 9 | [holoviz/panel#9366](https://github.com/holoviz/panel/pull/9366) | 2026-12-17 | free-threaded | too-new | Merged on or after the cut-off of 2026-12-14. |
| 10 | [mailjet/mailjet-apiv3-python#206](https://github.com/mailjet/mailjet-apiv3-python/pull/206) | 2026-12-21 | free-threaded | too-new | Merged on or after the cut-off of 2026-12-14. |
| 11 | [holoviz/panel#9349](https://github.com/holoviz/panel/pull/9349) | 2026-12-17 | free-threaded | too-new | Merged on or after the cut-off of 2026-12-14. |
| 12 | [holoviz/panel#9347](https://github.com/holoviz/panel/pull/9347) | 2026-12-17 | free-threaded | too-new | Merged on or after the cut-off of 2026-12-14. |
| 13 | [urwid/urwid#1892](https://github.com/urwid/urwid/pull/1892) | 2026-12-15 | free-threaded | too-new | Merged on or after the cut-off of 2026-12-14. |
| 14 | [urwid/urwid#1891](https://github.com/urwid/urwid/pull/1891) | 2026-12-15 | free-threaded | too-new | Merged on or after the cut-off of 2026-12-14. |
| 15 | [gaogaotiantian/viztracer#766](https://github.com/gaogaotiantian/viztracer/pull/766) | 2026-12-21 | free-threaded | too-new | Merged on or after the cut-off of 2026-12-14. |
| 16 | [gaogaotiantian/viztracer#757](https://github.com/gaogaotiantian/viztracer/pull/757) | 2026-12-09 | free-threaded | not-python | Only `snaptrace.c` changed: a C mutex held across a fork. |
| 17 | [scipy/scipy#26987](https://github.com/scipy/scipy/pull/26987) | 2026-12-13 | free-threaded | not-python | Only vendored C++ headers and the vendoring script changed. |
| 18 | [cupy/cupy#10530](https://github.com/cupy/cupy/pull/10530) | 2026-12-07 | free-threaded | not-a-fix | A change to a GPU kernel and a CI workaround for a race in SciPy. |
| 19 | [chardet/chardet#468](https://github.com/chardet/chardet/pull/468) | 2026-12-03 | free-threaded | not-a-fix | Only a test and the changelog changed: a timing test is skipped under a tracer. |
| 20 | [numpy/numpy#33563](https://github.com/numpy/numpy/pull/33563) | 2026-12-02 | free-threaded | not-a-fix | Only a test changed. |
| 21 | [snowflakedb/snowpark-python#4598](https://github.com/snowflakedb/snowpark-python/pull/4598) | 2026-12-15 | free-threaded | too-new | Merged on or after the cut-off of 2026-12-14. |
| 22 | [jax-ml/jax#43099](https://github.com/jax-ml/jax/pull/43099) | 2026-12-02 | free-threaded | not-python | The cache that races is C++ (`weak_key_weak_value_cache.cc`). |
| 23 | [numpy/numpy#33551](https://github.com/numpy/numpy/pull/33551) | 2026-12-02 | free-threaded | not-a-fix | Only a test changed. |
| 24 | [numpy/numpy#33550](https://github.com/numpy/numpy/pull/33550) | 2026-12-02 | free-threaded | not-a-fix | Only tests changed. |
| 25 | [numpy/numpy#33548](https://github.com/numpy/numpy/pull/33548) | 2026-12-01 | free-threaded | not-a-fix | Only tests changed. |
| 26 | [python/mypy#22565](https://github.com/python/mypy/pull/22565) | 2026-12-02 | free-threaded | not-python | The race is in compiled list loops; the Python that changed is mypyc's code generator. |
| 27 | [pydantic/pydantic-ai#14658](https://github.com/pydantic/pydantic-ai/pull/14658) | 2026-11-26 | free-threaded | not-a-fix | Only documentation changed. |
| 28 | [msgspec/msgspec#1359](https://github.com/msgspec/msgspec/pull/1359) | 2026-11-24 | free-threaded | not-python | The type information of a schema is built in `_core.c`. |
| 29 | [chdb-io/chdb#808](https://github.com/chdb-io/chdb/pull/808) | 2026-12-10 | free-threaded | no-3.14t | Needs `chdb-core` 26.11.1 or newer, which has only stable-ABI wheels; free-threaded Python cannot load them. |
| 30 | [scipy/scipy#26721](https://github.com/scipy/scipy/pull/26721) | 2026-11-25 | free-threaded | not-python | Only a vendored C++ thread pool changed. |
| 31 | [python/mypy#22486](https://github.com/python/mypy/pull/22486) | 2026-11-19 | free-threaded | not-python | Only `misc_ops.c` and a mypyc test changed. |
| 32 | [python/mypy#22476](https://github.com/python/mypy/pull/22476) | 2026-11-16 | free-threaded | not-python | Only `exc_ops.c` and a mypyc test changed. |
| 33 | [PyYoshi/cChardet#182](https://github.com/PyYoshi/cChardet/pull/182) | 2026-11-13 | free-threaded | not-python | The detector is Cython (`_cchardet.pyx`). |
| 34 | [coveragepy/coveragepy#2386](https://github.com/coveragepy/coveragepy/pull/2386) | 2026-11-29 | free-threaded | not-a-fix | An error path of the C tracer, no race between threads; the title matched `race` inside `tracer`. |
| 35 | [coveragepy/coveragepy#2371](https://github.com/coveragepy/coveragepy/pull/2371) | 2026-11-10 | free-threaded | not-a-fix | A speed-up of the C tracer; the title matched `race` inside `tracer`. |
| 36 | [scikit-learn/scikit-learn#35314](https://github.com/scikit-learn/scikit-learn/pull/35314) | 2026-11-19 | free-threaded | not-a-fix | A CI job that looks for thread bugs, with documentation and test changes. |
| 37 | [gordon-code/cuid2#73](https://github.com/gordon-code/cuid2/pull/73) | 2026-10-30 | free-threaded | qualifies | The generator's counter and random state had no lock. The project's test; only the test file is taken from the fix, whose `conftest.py` needs a new attribute. Faulty: `Cuid.generate`; threads on it: 8 before, 8 after. |
| 38 | [joblib/threadpoolctl#285](https://github.com/joblib/threadpoolctl/pull/285) | 2026-10-30 | free-threaded | qualifies | `get_cached_controller` could answer `None` during a reset. The project's test runs it on one thread, so the test is ours. Faulty: `get_cached_controller`; threads on it: 2 before, 2 after. |
| 39 | [jpype-project/jpype#1508](https://github.com/jpype-project/jpype/pull/1508) | 2026-10-29 | free-threaded | not-python | Class hints are read and written in C++. |
| 40 | [scipy/scipy#26491](https://github.com/scipy/scipy/pull/26491) | 2026-10-25 | free-threaded | needs-build | A race in Python: the class attribute `VarWriter5.mat_tag` is filled and written out by two lines, but importing its module needs SciPy's compiled extensions. |
| 41 | [notatallshaw/nab#1413](https://github.com/notatallshaw/nab/pull/1413) | 2026-10-24 | free-threaded | qualifies | `metadata_url` read `self.url` twice while another thread cleared it. The project's test runs it on one thread, so the test is ours. The pull request was merged into the branch of another, so its own three commits are run. Faulty: `WheelFile.metadata_url`; threads on it: 2 before, 2 after. |
| 42 | [gorakhargosh/watchdog#1321](https://github.com/gorakhargosh/watchdog/pull/1321) | 2026-10-19 | free-threaded | not-a-fix | Only tests changed. |
| 43 | [numpy/numpy#33019](https://github.com/numpy/numpy/pull/33019) | 2026-10-15 | free-threaded | not-python | The race is in `descriptor.c`. |
| 44 | [tox-dev/filelock#809](https://github.com/tox-dev/filelock/pull/809) | 2026-10-08 | free-threaded | not-a-fix | Only tests changed. |
| 45 | [tkem/cachetools#434](https://github.com/tkem/cachetools/pull/434) | 2026-10-07 | free-threaded | not-a-fix | Only a test changed. |
| 46 | [python/mypy#22120](https://github.com/python/mypy/pull/22120) | 2026-10-06 | free-threaded | not-python | Works around a CPython bug in concurrent imports; the shared state belongs to the interpreter. |
| 47 | [scylladb/python-driver#1087](https://github.com/scylladb/python-driver/pull/1087) | 2026-11-04 | free-threaded | qualifies | Looking up a tablet raced with tablet updates. The project's test runs one thread, so the test is ours. Faulty: `Tablets.add_tablet`, `Tablets.drop_tablets_by_host_id`; threads on it: 3 before, 3 after. |
| 48 | [bloomberg/memray#1033](https://github.com/bloomberg/memray/pull/1033) | 2026-10-03 | free-threaded | not-python | The race is in `tracking_api.cpp`. |
| 49 | [scipy/scipy#26316](https://github.com/scipy/scipy/pull/26316) | 2026-10-16 | free-threaded | not-a-fix | Only tests changed. |
| 50 | [ClickHouse/clickhouse-connect#1078](https://github.com/ClickHouse/clickhouse-connect/pull/1078) | 2026-09-30 | free-threaded | not-a-fix | Only a test changed. |
| 51 | [OpenHands/software-agent-sdk#5362](https://github.com/OpenHands/software-agent-sdk/pull/5362) | 2026-10-03 | free-threaded | not-a-fix | Two requests on one event loop could create a conversation twice: a race between coroutines. |
| 52 | [urwid/urwid#1338](https://github.com/urwid/urwid/pull/1338) | 2026-09-23 | free-threaded | qualifies | Readers on other threads could see the line translation cache of `Text` half updated. The project's test. Faulty: `Text.get_line_translation`, `Text._update_cache_translation`; threads on it: 6 before, 6 after. |
| 53 | [python/mypy#22027](https://github.com/python/mypy/pull/22027) | 2026-09-23 | free-threaded | not-python | A mypyc bug: the race is in compiled import code; the Python that changed generates it. |
| 54 | [tox-dev/filelock#745](https://github.com/tox-dev/filelock/pull/745) | 2026-09-23 | free-threaded | qualifies | Threads sharing one lock object could run its transitions at once. The project's test. Faulty: `BaseFileLock._transition_admission`, `BaseFileLock.release`; threads on it: 25 before, 33 after. |
| 55 | [Blosc/python-blosc2#713](https://github.com/Blosc/python-blosc2/pull/713) | 2026-09-24 | free-threaded | not-python | Cython (`blosc2_ext.pyx`). |
| 56 | [astropy/astropy#20425](https://github.com/astropy/astropy/pull/20425) | 2026-09-17 | free-threaded | needs-build | A race in Python in `WCS.__deepcopy__`, but importing `astropy.wcs` needs astropy's own C extensions compiled. |
| 57 | [jannikmi/timezonefinder#681](https://github.com/jannikmi/timezonefinder/pull/681) | 2026-09-15 | free-threaded | not-a-fix | Only comments and documentation changed; no function did. |
| 58 | [Kludex/uvicorn#3134](https://github.com/Kludex/uvicorn/pull/3134) | 2026-09-24 | free-threaded | not-a-fix | Only tests and their settings changed. |
| 59 | [jax-ml/jax#40547](https://github.com/jax-ml/jax/pull/40547) | 2026-09-08 | free-threaded | not-python | Only `sharding.h` changed. |
| 60 | [confluentinc/confluent-kafka-python#2350](https://github.com/confluentinc/confluent-kafka-python/pull/2350) | 2026-09-18 | free-threaded | not-python | Only C sources and tests changed. |
| 61 | [jax-ml/jax#40478](https://github.com/jax-ml/jax/pull/40478) | 2026-09-04 | free-threaded | not-python | The race is on a C++ object (`config.cc`). |
| 62 | [beartype/plum#316](https://github.com/beartype/plum/pull/316) | 2026-09-14 | free-threaded | qualifies | A cleared method cache could be filled again with a stale resolution. The project's test. Faulty: `Function._resolve_method_with_cache`, `Function.clear_cache`; threads on it: 2 before, 2 after. |
| 63 | [jax-ml/jax#40468](https://github.com/jax-ml/jax/pull/40468) | 2026-09-04 | free-threaded | not-python | `PyArray` is C++. |
| 64 | [zopefoundation/zope.interface#382](https://github.com/zopefoundation/zope.interface/pull/382) | 2026-09-23 | free-threaded | not-python | The lookup cache that races is C. |
| 65 | [confluentinc/confluent-kafka-python#2334](https://github.com/confluentinc/confluent-kafka-python/pull/2334) | 2026-09-02 | free-threaded | not-python | Only C sources and tests changed. |
| 66 | [tableau/server-client-python#1871](https://github.com/tableau/server-client-python/pull/1871) | 2026-09-09 | free-threaded | qualifies | `Server` set its token, site and user one by one while other threads read them. The project's test needs an attribute the old code lacks, so the test is ours. Faulty: `Server._set_auth`, `Server.auth_token`; threads on it: 4 before, 4 after. |
| 67 | [scylladb/python-driver#981](https://github.com/scylladb/python-driver/pull/981) | 2026-10-05 | free-threaded | needs-build | A race in Python in the libev reactor, but importing it needs the driver's own C extension `libevwrapper`. |
| 68 | [getsentry/sentry-python#7170](https://github.com/getsentry/sentry-python/pull/7170) | 2026-08-12 | free-threaded | not-a-fix | Changes when trace buckets are flushed, to save memory; the title matched `race` inside `trace`. |
| 69 | [unslothai/unsloth#7698](https://github.com/unslothai/unsloth/pull/7698) | 2026-08-03 | free-threaded | qualifies | `formatting_func` was blanked on a collator that other threads were using. The project's test. `unsloth_zoo` wants a GPU, so it runs with `UNSLOTH_ALLOW_CPU`; `tokenizers` is compiled and `hf-transfer` left out. Faulty: `UnslothVisionDataCollator.__call__`; threads on it: 6 before, 4 after. |
| 70 | [confluentinc/confluent-kafka-python#2317](https://github.com/confluentinc/confluent-kafka-python/pull/2317) | 2026-09-01 | free-threaded | not-python | Only C sources and tests changed. |
| 71 | [kedro-org/kedro#5695](https://github.com/kedro-org/kedro/pull/5695) | 2026-08-19 | free-threaded | qualifies | Threads could load the pipelines twice and hand out half-loaded ones. The project's test. Faulty: `_ProjectPipelines._load_data`; threads on it: 20 before, 20 after. |
| 72 | [confluentinc/confluent-kafka-python#2313](https://github.com/confluentinc/confluent-kafka-python/pull/2313) | 2026-08-18 | free-threaded | not-python | `Producer.close` is C. |
| 73 | [narwhals-dev/narwhals#3807](https://github.com/narwhals-dev/narwhals/pull/3807) | 2026-11-29 | free-threaded | not-python | The shared DuckDB connection is C++. |
| 74 | [open-telemetry/opentelemetry-python#5437](https://github.com/open-telemetry/opentelemetry-python/pull/5437) | 2026-07-31 | free-threaded | qualifies | The exemplar reservoir was offered to and collected without a lock. The project's test. Faulty: `FixedSizeExemplarReservoirABC.offer`, `FixedSizeExemplarReservoirABC.collect`; threads on it: 76 before, 101 after. |
| 75 | [beartype/plum#281](https://github.com/beartype/plum/pull/281) | 2026-07-19 | free-threaded | qualifies | Threads resolving one function raced over its pending registrations. The project's test. Faulty: `Function._resolve_pending_registrations`; threads on it: 16 before, 1601 after. |
| 76 | [scikit-learn/scikit-learn#34449](https://github.com/scikit-learn/scikit-learn/pull/34449) | 2026-07-10 | free-threaded | not-a-fix | Only a test changed. |
| 77 | [pycurl/pycurl#1030](https://github.com/pycurl/pycurl/pull/1030) | 2026-06-29 | free-threaded | not-a-fix | Only tests and CI changed. |
| 78 | [coveragepy/coveragepy#2203](https://github.com/coveragepy/coveragepy/pull/2203) | 2026-06-22 | free-threaded | not-a-fix | A warning is no longer shown on 3.13t; no race. |
| 79 | [open-feature/python-sdk#614](https://github.com/open-feature/python-sdk/pull/614) | 2026-07-14 | free-threaded | qualifies | Hooks added from several threads could be lost. Our test. Faulty: `OpenFeatureClient.add_hooks`, `add_hooks`; threads on it: 4 before, 4 after. |
| 80 | [python/mypy#21620](https://github.com/python/mypy/pull/21620) | 2026-06-16 | free-threaded | not-python | Only mypyc's C runtime changed. |
| 81 | [python/mypy#21614](https://github.com/python/mypy/pull/21614) | 2026-06-15 | free-threaded | not-python | Only mypyc's C runtime changed. |
| 82 | [agronholm/anyio#1173](https://github.com/agronholm/anyio/pull/1173) | 2026-08-18 | free-threaded | not-a-fix | New concurrency helpers, a feature. |
| 83 | [mongodb/mongo-python-driver#2848](https://github.com/mongodb/mongo-python-driver/pull/2848) | 2026-06-08 | free-threaded | qualifies | Resetting a connection pool raced with its other users. The project's test needs a MongoDB server, so the test is ours. Faulty: `Pool._reset`; threads on it: 3 before, 3 after. |
| 84 | [astropy/astropy#19862](https://github.com/astropy/astropy/pull/19862) | 2026-09-16 | free-threaded | not-python | The conversion is in astropy's C sources. |
| 85 | [streamlit/streamlit#15404](https://github.com/streamlit/streamlit/pull/15404) | 2026-06-04 | free-threaded | not-a-fix | A refactor ahead of parallel fragments with, in its words, no user-visible behavior change; the dict of pages is replaced, never changed in place. |
| 86 | [ifduyue/python-xxhash#154](https://github.com/ifduyue/python-xxhash/pull/154) | 2026-05-30 | free-threaded | not-python | Only `_xxhash.c` changed, besides tests and packaging. |
| 87 | [networkx/networkx#8659](https://github.com/networkx/networkx/pull/8659) | 2026-06-07 | free-threaded | qualifies | Lazy compilation of `argmap` wrappers was not thread-safe. The project's test can leave one thread to compile everything on the old code, so the test is ours. Faulty: `argmap._lazy_compile`; threads on it: 8 before, 8 after. |
