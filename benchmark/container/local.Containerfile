# An entry of our own: its two versions lie in its folder instead of a repository.
# It ends up laid out as entry.Containerfile lays out a real one. Network is needed
# here, for the dependencies, and only here.
ARG BASE=localhost/frayed-bench-base
FROM ${BASE}

ARG EXCLUDE_NEWER

COPY locked.txt /opt/bench/
RUN uv venv -q --python python3t /opt/venv \
 && uv pip install -q --python /opt/venv/bin/python --require-hashes \
      --only-binary=:all: --exclude-newer "$EXCLUDE_NEWER" -r /opt/bench/locked.txt

COPY before/ /work/before/
COPY after/ /work/after/
COPY files/ /opt/bench/files/
RUN for side in before after; do \
      mkdir -p "/work/$side/bench_test" \
      && cp -a /opt/bench/files/. "/work/$side/bench_test/" || exit 1; \
    done

COPY bench_probe.py lines_probe.py /opt/bench/
RUN chown -R bench:bench /work
USER bench
