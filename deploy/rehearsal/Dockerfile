# "Pi palsu" untuk gladi bersih Linux (lihat deploy/rehearsal/README.md). BUKAN image produksi.
#
# Meniru Pi: Debian 13 (trixie) arm64, Python 3.13 sistem di /usr/bin/python3, systemd 257 sebagai
# PID 1. Dijalankan oleh deploy/rehearsal/run.sh dengan --privileged (systemd + sandbox unit butuh
# mount namespace, cgroup v2, BPF untuk IPAddressDeny, dan veth `tailscale0`) dan --network none
# (tanpa internet saat runtime: semua dependensi diambil di sini, saat build).
#
# Konteks build disiapkan run.sh: Dockerfile ini + pyproject.toml, uv.lock, README.md, dan
# rehearsal/ (layanan palsu). Kode TAOS TIDAK masuk image: run.sh memasangnya dari `git archive`
# ke /opt/taos seperti deploy di runbook, jadi image hanya dibangun ulang bila uv.lock berubah.

FROM debian:trixie

ENV DEBIAN_FRONTEND=noninteractive \
    container=docker \
    LANG=C.UTF-8

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        systemd systemd-sysv dbus python3 python3-venv sudo procps sqlite3 iproute2 curl \
        openssl ca-certificates tar util-linux \
    # Kanal riset browser (B65): Chromium Debian seperti di Pi (`apt install chromium`).
        chromium \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* \
    # Unit bawaan yang tidak berguna/mengganggu di container.
    && systemctl mask getty@tty1.service console-getty.service systemd-logind.service \
        systemd-udevd.service systemd-udevd-kernel.socket systemd-udevd-control.socket \
        systemd-firstboot.service systemd-networkd-wait-online.service \
        systemd-timesyncd.service systemd-modules-load.service apt-daily.timer apt-daily-upgrade.timer \
        dpkg-db-backup.timer e2scrub_all.timer fstrim.timer

COPY --from=ghcr.io/astral-sh/uv:0.11.21 /uv /usr/local/bin/uv

# Cache uv berisi SEMUA wheel uv.lock (runtime + dev) dan hatchling (build backend proyek), agar
# `uv sync --frozen` di /opt/taos dan venv test berjalan tanpa internet (UV_OFFLINE=1).
ENV UV_CACHE_DIR=/var/cache/uv \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock README.md /tmp/prefetch/
RUN mkdir -p /tmp/prefetch/src/taos \
    && touch /tmp/prefetch/src/taos/__init__.py \
    && cd /tmp/prefetch \
    && uv sync --frozen --python /usr/bin/python3 \
    && uv sync --frozen --no-dev --python /usr/bin/python3 \
    && rm -rf /tmp/prefetch \
    # `admin` = admin Pi (yay): pemilik /opt/taos, menjalankan uv dan test suite. Bukan taos,
    # bukan taos-dash, bukan root: juga dipakai sebagai "user lain" pada cek socket.
    && useradd --create-home --shell /bin/bash admin \
    && echo 'admin ALL=(ALL) NOPASSWD:ALL' >/etc/sudoers.d/admin \
    && chown -R admin:admin /var/cache/uv

COPY rehearsal/ /usr/local/lib/taos-rehearsal/
RUN chmod 755 /usr/local/lib/taos-rehearsal/*.py /usr/local/lib/taos-rehearsal/*.sh \
    && install -m 644 /usr/local/lib/taos-rehearsal/units/*.service /etc/systemd/system/ \
    && systemctl enable rehearsal-tailscaled.service rehearsal-market.service \
        rehearsal-net.service

STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
