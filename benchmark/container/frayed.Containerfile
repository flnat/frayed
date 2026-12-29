# An entry's image with frayed on top, for score.py. Built without network: the wheel
# is of the source that is scored, and pytest is in the entry's image already.
ARG ENTRY
FROM ${ENTRY}
USER root
COPY *.whl /tmp/wheel/
RUN uv pip install -q --offline --no-deps --python /opt/venv/bin/python /tmp/wheel/*.whl
COPY bench_score.py /opt/bench/
USER bench
