#!/bin/sh
# Hook certbot: hapus catatan TXT tantangan yang dibuat cf-auth.sh.
set -eu
. "${TAOS_ACME_ENV:-/home/yay/.cloudflared/api-token.env}"
ZONE="${CF_ZONE_ID:-${CF_ZONE_ID_ARAHKARYA:?set CF_ZONE_ID}}"
F="/run/taos-acme-$CERTBOT_DOMAIN.id"
[ -s "$F" ] || exit 0
curl -4 -sS -o /dev/null -X DELETE \
  "https://api.cloudflare.com/client/v4/zones/$ZONE/dns_records/$(cat "$F")" \
  -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN"
rm -f "$F"
