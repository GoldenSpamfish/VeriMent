#!/usr/bin/env bash
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive

echo "=== [1/4] Installing Docker Engine & Buildx inside WSL2 Ubuntu 24.04 ==="
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl gnupg sudo docker.io docker-buildx

WSL_USER="${WSL_USER:-veriment}"

echo "=== [2/4] Configuring default WSL user (${WSL_USER}) & systemd ==="
if ! id -u "${WSL_USER}" >/dev/null 2>&1; then
  useradd -m -s /bin/bash -G sudo,docker "${WSL_USER}"
else
  usermod -aG sudo,docker "${WSL_USER}"
fi
printf '%s ALL=(ALL) NOPASSWD:ALL\n' "${WSL_USER}" > "/etc/sudoers.d/90-${WSL_USER}"
chmod 440 "/etc/sudoers.d/90-${WSL_USER}"

cat <<EOF > /etc/wsl.conf
[boot]
systemd=true

[user]
default=${WSL_USER}
EOF

echo "=== [3/4] Installing NVIDIA Container Toolkit for GPU passthrough ==="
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
