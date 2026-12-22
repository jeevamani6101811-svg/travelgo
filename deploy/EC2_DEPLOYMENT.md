# TravelGo AWS EC2 Deployment Guide (Ubuntu Linux)

## 1. Launch EC2 Instance & Security Group
- **AMI**: Ubuntu Server 24.04 LTS (or 22.04 LTS).
- **IAM Role**: Attach `TravelGoEC2Role` (see [IAM_SETUP.md](IAM_SETUP.md)).
- **Security Group Inbound Rules (Minimum Required)**:
  - **SSH (22)**: Your IP only.
  - **HTTP (80)**: `0.0.0.0/0` (public web access).
  - **HTTPS (443)**: `0.0.0.0/0` (optional, for SSL/TLS).

## 2. Configure Environment Variables
Copy `.env.example` to `.env` in `/opt/travelgo/.env` and set production values:
```bash
SECRET_KEY=<strong-random-secret>
FLASK_DEBUG=False
TRAVELGO_MODE=aws
AWS_REGION=us-east-1
DYNAMODB_TABLE_USERS=Users
DYNAMODB_TABLE_BOOKINGS=Bookings
SNS_TOPIC_ARN=arn:aws:sns:us-east-1:<ACCOUNT_ID>:travelgo-notifications
```

## 3. Run Deployment Script
```bash
chmod +x /opt/travelgo/deploy/deployment.sh
sudo /opt/travelgo/deploy/deployment.sh
```
This configures:
- Python virtual environment (`.venv`) and `requirements.txt`
- `travelgo.service` (Gunicorn on `127.0.0.1:8000` with auto-start and logging to `/var/log/travelgo-*.log`)
- Nginx reverse proxy on port `80`

## 4. Access & Optional HTTPS
- **Public IP**: Open `http://<EC2_PUBLIC_IP>` in your browser.
- **Optional Domain & HTTPS**: Point your domain's A record to `<EC2_PUBLIC_IP>`, then run:
  ```bash
  sudo apt-get install -y certbot python3-certbot-nginx
  sudo certbot --nginx -d yourdomain.com
  ```
