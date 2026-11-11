# TAOS container image (NFR-07, keputusan B55): alternatif systemd, BUKAN pengganti.
#
# Raspberry Pi tetap memakai systemd (deploy/taos-run@.service). Image ini tidak dibangun atau
# di-push otomatis; operator membangunnya sendiri bila perlu:
#
#   docker build -t taos:local .
#   docker run --rm -v taos-home:/var/lib/taos -e TAOS_PROFILE=paper taos:local
#
# - Rahasia TIDAK pernah masuk image: `.env` tetap di folder profil di volume TAOS_HOME (izin 600,
#   milik uid 10001). `.dockerignore` mengecualikan .env, profil, dan journal.
# - Dependensi dipasang dari uv.lock (`--frozen --no-dev`): build ulang = versi yang sama.
# - Base image di-pin dengan tag versi. Naikkan tag dengan sengaja (dan `uv` di bawah), jangan
#   ganti ke `latest`.
# - Contoh tiga layanan (run, dashboard, signer) sebagai user berbeda dengan root filesystem
#   read-only: deploy/docker-compose.example.yml.

ARG PYTHON_IMAGE=python:3.12.13-slim-bookworm

# --- build: venv dari uv.lock ---------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS build

COPY --from=ghcr.io/astral-sh/uv:0.11.21 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/taos/.venv

WORKDIR /src
# Lapisan dependensi dulu (berubah jarang), lalu kode.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

# --- runtime: non-root, tanpa uv dan tanpa kode sumber ----------------------------------------
FROM ${PYTHON_IMAGE} AS runtime

# uid/gid tetap agar izin berkas di volume bisa diatur dari host (chown 10001:10001).
RUN groupadd --system --gid 10001 taos \
    && useradd --system --uid 10001 --gid taos --home-dir /var/lib/taos --no-create-home \
       --shell /usr/sbin/nologin taos \
    && mkdir -p /var/lib/taos \
    && chown taos:taos /var/lib/taos \
    && chmod 700 /var/lib/taos

COPY --from=build /opt/taos/.venv /opt/taos/.venv

ENV PATH=/opt/taos/.venv/bin:$PATH \
    TAOS_HOME=/var/lib/taos \
    HOME=/var/lib/taos \
    TAOS_PROFILE=paper \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

VOLUME ["/var/lib/taos"]
USER taos:taos
WORKDIR /var/lib/taos

# Doctor offline: murah (tanpa jaringan), exit 1 bila config/izin .env/journal rusak. Sama dengan
# ExecStartPre di unit systemd. Layanan dashboard/signer di compose menimpa healthcheck ini.
HEALTHCHECK --interval=60s --timeout=20s --start-period=30s --retries=3 \
    CMD ["sh", "-c", "taos doctor --profile \"$TAOS_PROFILE\" > /dev/null"]

# SIGTERM = berhenti rapi (stop native di venue tetap melindungi posisi), seperti systemd.
STOPSIGNAL SIGTERM
# `exec`: taos menjadi PID 1 dan menerima SIGTERM langsung.
CMD ["sh", "-c", "exec taos run --profile \"$TAOS_PROFILE\""]
