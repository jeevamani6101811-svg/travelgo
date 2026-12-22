#!/usr/bin/env bash
# Amazon EC2 (Amazon Linux 2023) bootstrap script for TravelGo.
# Attach an IAM Instance Role with deploy/iam_policy.json attached.
set -euo pipefail

APP_DIR="/opt/travelgo"

echo "[1/5] Installing system packages..."
dnf update -y
dnf install -y python3 python3-pip git nginx

echo "[2/5] Setting up Python virtual environment..."
mkdir -p "$APP_DIR"
chown -R ec2-user:ec2-user "$APP_DIR"
cd "$APP_DIR"

if [ ! -d "venv" ]; then
  sudo -u ec2-user python3 -m venv venv
fi
sudo -u ec2-user ./venv/bin/pip install --upgrade pip
sudo -u ec2-user ./venv/bin/pip install -r requirements.txt

echo "[3/5] Checking environment configuration..."
if [ ! -f "$APP_DIR/.env" ]; then
  cp "$APP_DIR/.env.example" "$APP_DIR/.env"
  SECRET=$(python3 -c "import secrets; print(secrets.token_hex(32))")
  sed -i "s|replace-with-a-strong-random-64-char-secret|$SECRET|" "$APP_DIR/.env"
  chown ec2-user:ec2-user "$APP_DIR/.env"
  chmod 600 "$APP_DIR/.env"
  echo "Created .env — update SNS_TOPIC_ARN and AWS_REGION before restarting."
fi

echo "[4/5] Configuring systemd service for Gunicorn..."
cp "$APP_DIR/deploy/travelgo.service" /etc/systemd/system/travelgo.service
systemctl daemon-reload
systemctl enable travelgo
systemctl restart travelgo

echo "[5/5] Configuring Nginx reverse proxy..."
cp "$APP_DIR/deploy/nginx.conf" /etc/nginx/conf.d/travelgo.conf
rm -f /etc/nginx/conf.d/default.conf || true
nginx -t
systemctl enable nginx
systemctl restart nginx

echo "TravelGo deployment complete! Check status with: systemctl status travelgo nginx"
