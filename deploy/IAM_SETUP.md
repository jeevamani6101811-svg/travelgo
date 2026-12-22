# TravelGo AWS IAM & EC2 Instance Role Setup

TravelGo uses the **boto3 default credential provider chain**. On Amazon EC2, credentials are automatically obtained from the attached **IAM Instance Profile**—no access keys or root credentials are stored in code or `.env`.

## 1. Create the Least-Privilege IAM Policy
1. Open the **AWS IAM Console** → **Policies** → **Create policy** (JSON tab).
2. Paste the contents of [deploy/iam_policy.json](iam_policy.json), replacing `REGION`, `ACCOUNT_ID`, and the SNS topic name with your values.
3. Name the policy `TravelGoEC2LeastPrivilegePolicy` and create it.

## 2. Create & Attach the EC2 IAM Role
1. Go to **IAM** → **Roles** → **Create role**.
2. Select **AWS service** → **EC2** → **Next**.
3. Attach `TravelGoEC2LeastPrivilegePolicy` (do **not** attach `AdministratorAccess`).
4. Name the role `TravelGoEC2Role` and create it.
5. Open the **EC2 Console** → select your TravelGo instance → **Actions** → **Security** → **Modify IAM role** → select `TravelGoEC2Role` → **Update IAM role**.
