# The base image plus a Rust toolchain, for a dependency that has no wheel for
# free-threaded Python and is compiled. Pinned by digest: rust 1.94.1-slim-trixie.
FROM docker.io/library/rust@sha256:cf09adf8c3ebaba10779e5c23ff7fe4df4cccdab8a91f199b0c142c53fef3e1a AS rust

FROM localhost/frayed-bench-base
COPY --from=rust /usr/local/rustup /usr/local/rustup
COPY --from=rust /usr/local/cargo /usr/local/cargo
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo PATH=/usr/local/cargo/bin:$PATH
# Link-time optimisation of a dependency needs more memory than a build is given and
# changes nothing a test can see.
ENV CARGO_PROFILE_RELEASE_LTO=false CARGO_PROFILE_RELEASE_CODEGEN_UNITS=16
