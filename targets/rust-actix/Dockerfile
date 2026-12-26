FROM rust:1.95-slim AS build
WORKDIR /src
COPY rust-actix/Cargo.toml .
COPY rust-actix/src ./src
RUN cargo build --release && cp target/release/chimera-rust-actix /server

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /server /server
EXPOSE 8080
ENTRYPOINT ["/server"]
