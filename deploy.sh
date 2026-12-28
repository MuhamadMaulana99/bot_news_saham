#!/usr/bin/env bash
# Deploy bot ke VM Linux memakai Docker Compose.
# Jalankan dari root project: bash deploy.sh

set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SUDO=""
if [ "$(id -u)" -ne 0 ]; then
  SUDO="sudo"
fi

cd "$APP_DIR"
echo "==> Deploy Bot News Saham dari $APP_DIR"

if [ ! -f .env ]; then
  echo "ERROR: .env belum ada. Salin dari .env.example lalu isi kredensial terlebih dahulu."
  exit 1
fi

if ! command -v curl >/dev/null 2>&1; then
  echo "==> curl belum ada, menginstall curl..."
  $SUDO apt-get update && $SUDO apt-get install -y curl
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "==> Docker belum terpasang, menginstall Docker..."
  curl -fsSL https://get.docker.com | $SUDO sh
  $SUDO systemctl enable --now docker
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: Docker gagal dipasang."
  exit 1
fi

if docker compose version >/dev/null 2>&1; then
  COMPOSE="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE="docker-compose"
else
  echo "ERROR: Docker Compose plugin tidak ditemukan."
  echo "Install dengan: sudo apt install docker-compose-plugin"
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  SUDO="sudo"
else
  SUDO=""
fi

echo "==> Menyiapkan folder data..."
mkdir -p data
$SUDO chown -R 10001:10001 data

echo "==> Build & jalankan container..."
$SUDO $COMPOSE up -d --build

echo "==> Menunggu health check..."
HEALTH_URL="http://127.0.0.1:10000/health"
READY=0
for _ in $(seq 1 30); do
  if curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 2
done

if [ "$READY" -eq 1 ]; then
  echo "==> Bot berjalan. Health:"
  curl -fsS "$HEALTH_URL"
  echo
  $SUDO $COMPOSE ps
else
  echo "WARNING: health check belum merespon. Cek log:"
  $SUDO $COMPOSE logs --tail=50 bot-news
  exit 1
fi

echo "==> Selesai. Log: $COMPOSE logs -f"
