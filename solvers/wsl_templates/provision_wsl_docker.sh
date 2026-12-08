#!/usr/bin/env bash
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive

echo "=== [1/4] Installing Docker Engine & Buildx inside WSL2 Ubuntu 24.04 ==="
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl gnupg sudo docker.io docker-buildx

echo "=== [2/4] Configuring default WSL user (ryan) & systemd ==="
if ! id -u ryan >/dev/null 2>&1; then
  useradd -m -s /bin/bash -G sudo,docker ryan
else
  usermod -aG sudo,docker ryan
fi
printf 'ryan ALL=(ALL) NOPASSWD:ALL\n' > /etc/sudoers.d/90-ryan
chmod 440 /etc/sudoers.d/90-ryan

cat <<'EOF' > /etc/wsl.conf
[boot]
systemd=true

[user]
default=ryan
EOF

echo "=== [3/4] Installing NVIDIA Container Toolkit for TITAN RTX GPU passthrough ==="
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | gpg --dearmor --yes -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  > /etc/apt/sources.list.d/nvidia-container-toolkit.list
apt-get update
apt-get install -y --no-install-recommends nvidia-container-toolkit
nvidia-ctk runtime configure --runtime=docker

echo "=== [4/4] Enabling docker.service ==="
systemctl enable docker 2>/dev/null || true
echo "WSL_DOCKER_PROVISION_OK"
