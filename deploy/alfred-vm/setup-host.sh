#!/bin/sh
# Przygotowanie VM 107 (Debian 13) pod Docker Compose. Uruchomić raz:
#   sudo sh setup-host.sh
# 1. mniejszy bufor zapisu — duże zapisy nie zatykają wspólnego dysku NVMe hosta,
# 2. konfiguracja Dockera — przed instalacją, żeby obowiązywała od pierwszego startu,
# 3. Docker Engine i Compose z oficjalnego repozytorium (klucz sprawdzany po odcisku),
# 4. użytkownik w grupie docker (uwaga: to uprawnienia równe rootowi).
set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "Uruchom przez sudo: sudo sh $0" >&2
  exit 1
fi

# Odcisk klucza repozytorium Dockera (https://docs.docker.com/engine/install/debian/)
DOCKER_KEY_FPR=9DC858229FC7DD38854AE2D88D81803C0EBFCD88

echo "== 1. Bufor zapisu"
cat > /etc/sysctl.d/90-alfred-writeback.conf <<'EOF'
# Duże zapisy (pobieranie modeli, odtwarzanie kopii) idą na dysk równomiernie,
# a nie dziesiątkami GB naraz — dysk NVMe hosta jest wspólny dla wszystkich maszyn.
vm.dirty_background_bytes = 268435456
vm.dirty_bytes = 1073741824
EOF
sysctl -p /etc/sysctl.d/90-alfred-writeback.conf

echo "== 2. Konfiguracja Dockera"
# Sieci Dockera w 10.217.0.0/16: domyślne 172.17-31.x mogłyby się pokryć z siecią
# maszyn (172.23.0.0/16) albo z sieciami mieszkania za VPN. Dzienniki z limitem,
# live-restore: kontenery działają dalej przy restarcie lub aktualizacji Dockera.
install -d -m 0755 /etc/docker
if [ -e /etc/docker/daemon.json ]; then
  cp /etc/docker/daemon.json /etc/docker/daemon.json.bak
fi
cat > /etc/docker/daemon.json <<'EOF'
{
  "bip": "10.217.255.1/24",
  "default-address-pools": [{ "base": "10.217.0.0/17", "size": 24 }],
  "log-driver": "local",
  "log-opts": { "max-size": "20m", "max-file": "5" },
  "live-restore": true
}
EOF

echo "== 3. Docker z oficjalnego repozytorium"
apt-get update
apt-get install -y ca-certificates curl gnupg
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
if ! gpg --show-keys --with-colons /etc/apt/keyrings/docker.asc | grep -q "^fpr:::::::::${DOCKER_KEY_FPR}:"; then
  echo "Klucz Dockera ma inny odcisk niż ${DOCKER_KEY_FPR} - przerywam." >&2
  rm -f /etc/apt/keyrings/docker.asc
  exit 1
fi
. /etc/os-release
cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/debian
Suites: ${VERSION_CODENAME}
Components: stable
Signed-By: /etc/apt/keyrings/docker.asc
EOF
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable docker
systemctl restart docker

echo "== 4. Grupa docker"
if [ -n "${SUDO_USER:-}" ] && [ "${SUDO_USER}" != root ]; then
  usermod -aG docker "${SUDO_USER}"
  echo "Dodano ${SUDO_USER} do grupy docker - wyloguj się i zaloguj ponownie."
fi

echo "== Gotowe"
docker --version
docker compose version
docker info --format 'dzienniki: {{.LoggingDriver}}, live-restore: {{.LiveRestoreEnabled}}, cgroup v{{.CgroupVersion}}'
ip -br addr show docker0
sysctl vm.dirty_background_bytes vm.dirty_bytes
