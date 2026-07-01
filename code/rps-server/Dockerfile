# ===========================
# Build Stage
# ===========================
FROM gcc:14 AS builder

WORKDIR /build

COPY . .

RUN make clean && make

# ===========================
# Runtime Stage
# ===========================
FROM debian:bookworm-slim

WORKDIR /app

COPY --from=builder /build/rps /app/rps
COPY --from=builder /build/config /app/config

EXPOSE 8001

CMD ["./rps","start","-c","/app/config/rps.conf"]