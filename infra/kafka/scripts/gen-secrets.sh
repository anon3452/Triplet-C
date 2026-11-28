#!/usr/bin/env bash
# Run on the machine that hosts the broker (again whenever HOST_IP changes). Creates:
#   secrets/<user>.password  one random password per Kafka user (admin, twin, guardian, brain)
#   certs/ca.crt             the certificate every client needs (public, safe to share)
#   certs/broker.pem         the broker's private key + certificate (never share)
# Usage: HOST_IP=192.168.1.50 ./scripts/gen-secrets.sh
set -euo pipefail
cd "$(dirname "$0")/.."
: "${HOST_IP:?Set HOST_IP to the IPv4 address of this machine}"
umask 077
mkdir -p secrets certs

for user in admin twin guardian brain; do
  if [ ! -s "secrets/$user.password" ]; then
    openssl rand -hex 24 > "secrets/$user.password"
    echo "created secrets/$user.password"
  fi
done

# Certificate authority (10 years), created once so ca.crt never changes for the other teams.
if [ ! -s certs/ca.crt ]; then
  openssl req -x509 -newkey rsa:3072 -nodes -days 3650 -subj "/CN=Triplet C Kafka CA" \
    -keyout certs/ca.key -out certs/ca.crt 2>/dev/null
  echo "created certs/ca.crt"
fi
# Broker certificate (2 years), reissued on every run so it matches the current HOST_IP.
openssl req -newkey rsa:3072 -nodes -subj "/CN=kafka" \
  -keyout certs/broker.key -out certs/broker.csr 2>/dev/null
cat > certs/san.ext <<SAN
subjectAltName=DNS:kafka,DNS:localhost,IP:127.0.0.1,IP:${HOST_IP}
extendedKeyUsage=serverAuth,clientAuth
SAN
openssl x509 -req -in certs/broker.csr -CA certs/ca.crt -CAkey certs/ca.key -CAcreateserial \
  -days 730 -extfile certs/san.ext -out certs/broker.crt 2>/dev/null
# Kafka reads a PEM keystore: unencrypted PKCS#8 key followed by the certificate chain.
openssl pkcs8 -topk8 -nocrypt -in certs/broker.key -out certs/broker.pk8
cat certs/broker.pk8 certs/broker.crt certs/ca.crt > certs/broker.pem
rm -f certs/broker.csr certs/broker.pk8 certs/san.ext
chmod 644 certs/ca.crt; chmod 600 certs/broker.pem certs/*.key
echo "certificates ready for HOST_IP=${HOST_IP} (certs/ca.crt is the file to share)"
