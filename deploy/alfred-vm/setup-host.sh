#!/bin/sh
# Prepares VM 107 (Debian 13) for Docker Compose. Run once:
#   sudo sh setup-host.sh
# 1. smaller write buffer — large writes do not clog the host's shared NVMe disk,
# 2. Docker configuration — before installation, so that it applies from the first start,
# 3. Docker Engine and Compose from the official repository (key checked by fingerprint),
# 4. user in the docker group (note: this is equivalent to root privileges).
set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "Run with sudo: sudo sh $0" >&2
  exit 1
fi

# Docker repository key fingerprint (https://docs.docker.com/engine/install/debian/)
DOCKER_KEY_FPR=9DC858229FC7DD38854AE2D88D81803C0EBFCD88

echo "== 1. Write buffer"
cat > /etc/sysctl.d/90-alfred-writeback.conf <<'EOF'
# Large writes (model downloads, backup restores) go to disk evenly,
# not tens of GB at once — the host's NVMe disk is shared by all machines.
vm.dirty_background_bytes = 268435456
vm.dirty_bytes = 1073741824
EOF
sysctl -p /etc/sysctl.d/90-alfred-writeback.conf

echo "== 2. Docker configuration"
# Docker networks in 10.217.0.0/16: avoids Docker's default 172.17-31.x / 192.168.x pools
# and guarantees zero overlap with LAN/VPN/reserved CIDRs:
#   172.20.0.0/20, 172.30.0.0/20, 192.168.0.0/16, 10.2.0.0/16, 10.255.0.0/16, 172.23.0.0/16.
# Logs with a size limit; live-restore: containers keep running while Docker is
# restarted or upgraded.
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

echo "== 3. Docker from the official repository"
apt-get update
apt-get install -y ca-certificates curl gnupg
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
if ! gpg --show-keys --with-colons /etc/apt/keyrings/docker.asc | grep -q "^fpr:::::::::${DOCKER_KEY_FPR}:"; then
  echo "Docker key fingerprint does not match ${DOCKER_KEY_FPR} - aborting." >&2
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

echo "== 4. docker group"
if [ -n "${SUDO_USER:-}" ] && [ "${SUDO_USER}" != root ]; then
  usermod -aG docker "${SUDO_USER}"
  echo "Added ${SUDO_USER} to the docker group - log out and log back in."
fi

echo "== Done"
docker --version
docker compose version
docker info --format 'log driver: {{.LoggingDriver}}, live-restore: {{.LiveRestoreEnabled}}, cgroup v{{.CgroupVersion}}'
ip -br addr show docker0
sysctl vm.dirty_background_bytes vm.dirty_bytes
