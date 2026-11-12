#!/bin/sh
# Jaringan "tailnet" palsu (oneshot saat boot container, rehearsal-net.service).
#
#   [netns utama = Pi]  tailscale0 (veth) 100.100.1.1/32  <---->  tspeer [netns tailnet-client]
#                                                                  100.101.1.2  operator
#                                                                  100.101.1.3  bukan operator
#                                                                  100.101.1.4  node bertag
#                                                                  192.168.77.2 bukan tailnet
#
# Dashboard bind ke 100.100.1.1 di antarmuka bernama `tailscale0`, jadi pemeriksaan antarmuka
# (netif) dan pemeriksaan peer (100.64.0.0/10, bukan alamat sendiri) berjalan sungguhan; klien
# berada di network namespace lain sehingga alamat peer-nya bukan milik "Pi".
# Juga: /etc/hosts mengarahkan host data pasar publik ke pasar palsu lokal.
set -eu

PI_IP=100.100.1.1
NS=tailnet-client

if ! ip link show tailscale0 >/dev/null 2>&1; then
    ip netns add "$NS" 2>/dev/null || true
    ip link add tailscale0 type veth peer name tspeer
    ip link set tspeer netns "$NS"
    ip addr add "$PI_IP/32" dev tailscale0
    ip link set tailscale0 up
    ip route add 100.101.1.0/24 dev tailscale0
    ip route add 192.168.77.0/24 dev tailscale0
    ip -n "$NS" link set lo up
    for a in 100.101.1.2 100.101.1.3 100.101.1.4 192.168.77.2; do
        ip -n "$NS" addr add "$a/32" dev tspeer
    done
    ip -n "$NS" link set tspeer up
    ip -n "$NS" route add "$PI_IP/32" dev tspeer
fi

if ! grep -q 'taos-rehearsal' /etc/hosts; then
    {
        echo "127.0.1.1 $(hostname)  # taos-rehearsal"
        echo "127.0.0.1 data-api.binance.vision api.hyperliquid.xyz  # taos-rehearsal"
        echo "$PI_IP pi.tail-rehearsal.ts.net  # taos-rehearsal"
    } >>/etc/hosts
fi
