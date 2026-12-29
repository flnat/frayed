# One benchmark entry: the project at the commit before the fix and at the fix, side
# by side, and one environment for both. Network is needed here and only here.
ARG BASE=localhost/frayed-bench-base
FROM ${BASE}

ARG REPO
ARG BEFORE
ARG AFTER
ARG APT=""
ARG FROM_AFTER=""
ARG COMPILE=""
ARG WITHOUT=""
ARG COMMITS=1
ARG VERSION_FILES=""
ARG EXCLUDE_NEWER

RUN if [ -n "$APT" ]; then \
      apt-get -o Acquire::Check-Valid-Until=false update \
      && apt-get install -y --no-install-recommends $APT \
      && rm -rf /var/lib/apt/lists/*; \
    fi

# The fix has to sit directly on the commit that counts as "before": one commit, or as
# many as an entry names.
RUN git init -q /work/after \
 && git -C /work/after fetch -q --depth $((COMMITS + 1)) "https://github.com/$REPO" "$AFTER" \
 && git -C /work/after checkout -q --detach FETCH_HEAD \
 && test "$(git -C /work/after rev-parse "HEAD~$COMMITS")" = "$BEFORE"
RUN git init -q /work/before \
 && git -C /work/before fetch -q --depth 1 "https://github.com/$REPO" "$BEFORE" \
 && git -C /work/before checkout -q --detach FETCH_HEAD

# The lock file pins what is installed. Only wheels are taken, so that nothing runs
# here. What an entry says has to be compiled is left out and follows below. The date
# also pins the tools that compile, which the file cannot name. (The index for torch
# gives no upload dates.) A dependency left out of the file must not be asked for.
COPY locked.txt fetch_sources.py /opt/bench/
RUN printf '%s\n' $COMPILE > /tmp/compiled.txt \
 && uv venv -q --python python3t /opt/venv \
 && uv pip install -q --python /opt/venv/bin/python --require-hashes \
      --only-binary=:all: --excludes /tmp/compiled.txt \
      --exclude-newer "$EXCLUDE_NEWER" --exclude-newer-package torch=false \
      --index-strategy unsafe-best-match \
      $(if [ -n "$COMPILE$WITHOUT" ]; then echo --no-deps; fi) \
      -r /opt/bench/locked.txt

# What has to be compiled is downloaded first: its source, checked against the lock
# file, its Rust crates and the tools that build it. Its build scripts then run without
# network. Both happen as an unprivileged user.
USER bench
RUN if [ -n "$COMPILE" ]; then \
      export CARGO_HOME=/tmp/cargo UV_PYTHON_DOWNLOADS=never \
      && python3t -I /opt/bench/fetch_sources.py /opt/bench/locked.txt /tmp/sources \
           $COMPILE > /tmp/build-requirements.txt \
      && uv venv -q --python python3t /tmp/builder \
      && uv pip install -q --python /tmp/builder/bin/python --only-binary=:all: \
           --exclude-newer "$EXCLUDE_NEWER" -r /tmp/build-requirements.txt; \
    fi
RUN --network=none if [ -n "$COMPILE" ]; then \
      export CARGO_HOME=/tmp/cargo CARGO_NET_OFFLINE=true PATH="/tmp/builder/bin:$PATH" \
      && for source in /tmp/sources/*/; do \
           uv build -q --offline --wheel --no-build-isolation \
             --python /tmp/builder/bin/python -o /tmp/wheels "$source" || exit 1; \
         done; \
    fi
USER root
RUN if [ -n "$COMPILE" ]; then \
      uv pip install -q --offline --no-deps --python /opt/venv/bin/python \
        /tmp/wheels/*.whl; \
    fi

# A fix usually brings its own tests. The old code is tested with the new tests.
RUN for path in $FROM_AFTER; do \
      rm -rf "/work/before/$path" \
      && mkdir -p "$(dirname "/work/before/$path")" \
      && cp -a "/work/after/$path" "/work/before/$path" || exit 1; \
    done

# A version module that a project generates when it is packaged, written here as data
# so that the source tree can be imported.
RUN for side in before after; do \
      for path in $VERSION_FILES; do \
        test ! -e "/work/$side/$path" \
        && printf 'version = __version__ = "0"\nversion_tuple = __version_tuple__ = (0,)\n' \
             > "/work/$side/$path" || exit 1; \
      done; \
    done

COPY files/ /opt/bench/files/
RUN for side in before after; do \
      mkdir -p "/work/$side/bench_test" \
      && cp -a /opt/bench/files/. "/work/$side/bench_test/" || exit 1; \
    done

COPY bench_probe.py lines_probe.py /opt/bench/
RUN chown -R bench:bench /work
USER bench
