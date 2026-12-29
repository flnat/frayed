# The interpreter and tools that every entry shares. Everything that decides a result
# is pinned: the image by digest, apt by snapshot date, CPython by full version (the
# uv in the image picks the build of that version).
FROM ghcr.io/astral-sh/uv@sha256:2f16e3053e49ebb0289451eee8f645979427a6dadeb4e3e50e37257026513363

ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_LINK_MODE=copy UV_NO_CACHE=1

# The same snapshot the base image was built from.
RUN sed -i \
      -e 's|^URIs: http://deb.debian.org/debian-security$|URIs: http://snapshot.debian.org/archive/debian-security/20261123T000000Z|' \
      -e 's|^URIs: http://deb.debian.org/debian$|URIs: http://snapshot.debian.org/archive/debian/20261123T000000Z|' \
      /etc/apt/sources.list.d/debian.sources \
 && apt-get -o Acquire::Check-Valid-Until=false update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/*

RUN uv python install 3.14.11+freethreaded \
 && ln -s "$(uv python find 3.14.11+freethreaded)" /usr/local/bin/python3t

RUN useradd --create-home bench
