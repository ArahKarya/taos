#!/bin/sh
# CA gladi + sertifikat pasar palsu (sekali; ExecStartPre rehearsal-market.service).
# CA dipercaya oleh store sistem (curl) dan, setelah run.sh memasang TAOS, oleh bundle certifi
# venv /opt/taos (httpx memakai certifi, bukan store sistem).
set -eu
dir=/etc/taos-rehearsal/market
[ -f "$dir/server.pem" ] && exit 0
install -d -m 755 /etc/taos-rehearsal "$dir"
cd "$dir"
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 \
    -subj "/CN=TAOS rehearsal CA" -keyout ca.key -out ca.pem \
    -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign" 2>/dev/null
openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
    -subj "/CN=fake-market" -keyout server.key -out server.csr 2>/dev/null
printf 'subjectAltName=DNS:data-api.binance.vision,DNS:api.hyperliquid.xyz\nextendedKeyUsage=serverAuth\n' >ext.cnf
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 3650 \
    -extfile ext.cnf -out server.pem 2>/dev/null
chmod 600 ca.key server.key
cp ca.pem /usr/local/share/ca-certificates/taos-rehearsal.crt
update-ca-certificates >/dev/null 2>&1
