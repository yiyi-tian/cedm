# ===========================
# Build Stage
# ===========================
FROM debian:bookworm AS builder

WORKDIR /build

RUN apt-get update && apt-get install -y \
    gcc \
    g++ \
    make \
    libc6-dev \
    && rm -rf /var/lib/apt/lists/*

COPY . .

RUN make clean && make

# ===========================
# Runtime Stage
# ===========================
FROM debian:bookworm-slim

WORKDIR /app

COPY --from=builder /build/build/rps /app/rps
COPY --from=builder /build/config /app/config

EXPOSE 8001

CMD ["./rps","start","-c","/app/config/rps.conf"]