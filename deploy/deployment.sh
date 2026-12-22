#!/usr/bin/env bash
# TravelGo Ubuntu EC2 Deployment Script
set -euo pipefail

APP_DIR="/opt/travelgo"
APP_USER="www-data"

echo "==> Installing system packages..."
sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip nginx

echo "==> Setting up Python virtual environment..."
cd "$APP_DIR"
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

echo "==> Creating systemd service for Gunicorn..."
sudo tee /etc/systemd/system/travelgo.service > /dev/null <<EOF
[Unit]
Description=TravelGo Gunicorn Service
After=network.target

[Service]
User=$APP_USER
Group=$APP_USER
WorkingDirectory=$APP_DIR
EnvironmentFile=$APP_DIR/.env
ExecStart=$APP_DIR/.venv/bin/gunicorn --workers 3 --bind 127.0.0.1:8000 --access-logfile /var/log/travelgo-access.log --error-logfile /var/log/travelgo-error.log run:app
Restart=always

[Install]
WantedBy=multi-user.target
EOF

sudo touch /var/log/travelgo-access.log /var/log/travelgo-error.log
sudo chown $APP_USER:$APP_USER /var/log/travelgo-access.log /var/log/travelgo-error.log

echo "==> Configuring Nginx reverse proxy..."
sudo tee /etc/nginx/sites-available/travelgo > /dev/null <<'EOF'
server {
    listen 80;
    server_name _;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
EOF

sudo ln -sf /etc/nginx/sites-available/travelgo /etc/nginx/sites-enabled/travelgo
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t

echo "==> Enabling and starting services..."
sudo systemctl daemon-reload
sudo systemctl enable travelgo
sudo systemctl restart travelgo
sudo systemctl restart nginx

echo "==> TravelGo deployment setup complete!"
