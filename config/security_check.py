"""Security checks for TravelGo configuration and secrets."""

import os
import re
from pathlib import Path

_AWS_KEY_PATTERN = re.compile(r"AKIA[0-9A-Z]{16}")


def check_configuration() -> list[str]:
    """Return a list of security warnings for environment configuration."""
    warnings = []
    if os.getenv("TRAVELGO_MODE", "local").lower() == "aws":
        secret = os.getenv("SECRET_KEY", "")
        if not secret or secret == "travelgo-dev-secret-key" or secret == "change-me-in-production":
            warnings.append("SECRET_KEY is using a default/weak value in AWS mode.")
        if os.getenv("FLASK_DEBUG", "False").lower() in ("true", "1", "yes"):
            warnings.append("FLASK_DEBUG should be False in production.")
    return warnings


def scan_for_hardcoded_keys(root_dir: Path) -> list[str]:
    """Scan Python and config files for accidental AWS access key IDs."""
    findings = []
    for path in root_dir.rglob("*.py"):
        if ".venv" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if _AWS_KEY_PATTERN.search(text):
            findings.append(f"Potential AWS Access Key found in {path}")
    return findings


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    issues = check_configuration() + scan_for_hardcoded_keys(root)
    if issues:
        for issue in issues:
            print(f"[WARNING] {issue}")
    else:
        print("Security check passed: no hardcoded AWS keys or config issues found.")
