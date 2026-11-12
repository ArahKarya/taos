#!/bin/sh
# Hook certbot (manual, DNS-01): buat catatan TXT tantangan lewat API Cloudflare.
# Dipakai untuk sertifikat dashboard TAOS yang hanya terjangkau lewat Tailscale (B58): DNS-01
# tidak butuh port terbuka ke internet.
#
# Butuh berkas env (default ~operator/.cloudflared/api-token.env, ganti lewat TAOS_ACME_ENV)
# berisi CLOUDFLARE_API_TOKEN (izin Zone.DNS:Edit) dan CF_ZONE_ID. Token tidak pernah dicetak.
set -eu
. "${TAOS_ACME_ENV:-/home/yay/.cloudflared/api-token.env}"
ZONE="${CF_ZONE_ID:-${CF_ZONE_ID_ARAHKARYA:?set CF_ZONE_ID}}"
API="https://api.cloudflare.com/client/v4/zones/$ZONE/dns_records"
NAME="_acme-challenge.$CERTBOT_DOMAIN"
ID=$(curl -4 -sS -X POST "$API" -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
  -H "Content-Type: application/json" \
  --data "{\"type\":\"TXT\",\"name\":\"$NAME\",\"content\":\"\\\"$CERTBOT_VALIDATION\\\"\",\"ttl\":60}" \
  | python3 -c 'import sys,json
d=json.load(sys.stdin)
print(d["result"]["id"] if d.get("success") else "")
sys.exit(0 if d.get("success") else 1)')
umask 077
echo "$ID" > "/run/taos-acme-$CERTBOT_DOMAIN.id"
# Tunggu sampai resolver publik melihat catatan itu (maks ~2 menit).
i=0
while [ $i -lt 24 ]; do
  if curl -4 -sS -H "accept: application/dns-json" \
    "https://1.1.1.1/dns-query?name=$NAME&type=TXT" | grep -q "$CERTBOT_VALIDATION"; then
    sleep 10
    exit 0
  fi
  i=$((i + 1))
  sleep 5
done
echo "TXT record not visible yet; continuing" >&2
