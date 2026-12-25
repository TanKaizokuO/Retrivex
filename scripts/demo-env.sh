#!/usr/bin/env bash
# Writes the demo stack's settings file once: `.env.demo.example` with a random secret key and
# database password, mode 600. An existing file is left alone. Usage: demo-env.sh [file]
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
out=${1:-$root/.env.demo}
if [[ -e $out ]]; then
  exit 0
fi

random_hex() { od -An -N32 -tx1 /dev/urandom | tr -d ' \n'; }

umask 077
secret=$(random_hex)
password=$(random_hex)
sed -e "s/^RETRIVEX_SECRET_KEY=$/RETRIVEX_SECRET_KEY=$secret/" \
  -e "s/^POSTGRES_PASSWORD=$/POSTGRES_PASSWORD=$password/" \
  "$root/.env.demo.example" >"$out.tmp"
mv "$out.tmp" "$out"
echo "wrote $out"
