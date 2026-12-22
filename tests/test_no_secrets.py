"""Guard: no credentials or account identifiers in any tracked file.

Runs in CI on every push, over the files git tracks. It looks for the shapes of
real credentials, not for words like "password", so configuration names and
test fixtures do not trip it.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

PATTERNS = {
    "AWS access key ID": r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    "AWS secret access key": r"(?i)aws_secret_access_key\s*[=:]\s*['\"]?[A-Za-z0-9/+=]{30,}",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "GitHub token": r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{40,}\b",
    "Hugging Face token": r"\bhf_[A-Za-z0-9]{30,}\b",
    "model provider API key": r"\bsk-(?:ant-)?[A-Za-z0-9_-]{24,}\b",
    "Slack token": r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b",
    "Google API key": r"\bAIza[0-9A-Za-z_-]{35}\b",
    "JSON web token": r"\beyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}\b",
    "URL with embedded credentials": r"[a-z][a-z0-9+.-]*://[^/\s:@'\"]+:[^/\s:@'\"]+@[^\s'\"]+",
}
# Account IDs AWS documentation uses as placeholders.
PLACEHOLDER_ACCOUNTS = {"123456789012", "111122223333", "000000000000"}
ACCOUNT_IN_ARN = re.compile(r"arn:aws[a-z-]*:[a-z0-9-]*:[a-z0-9-]*:(\d{12}):")
FORBIDDEN_FILES = re.compile(
    r"(^|/)(\.env(\..+)?|.*\.(pem|key|p12|pfx|jks|tfstate)|id_rsa.*|id_ed25519.*|"
    r"credentials(\.json)?|cdk\.context\.json)$"
)
ALLOWED_FILES = {".env.example"}
SKIP_SUFFIXES = (".png", ".jpg", ".ico", ".lock", "package-lock.json")


def tracked_files() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files"], cwd=REPO_ROOT, capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        pytest.skip("not a git checkout")
    return [line for line in result.stdout.splitlines() if line]


def test_no_credential_files_are_tracked():
    offenders = [
        path for path in tracked_files()
        if FORBIDDEN_FILES.search(path) and path not in ALLOWED_FILES
    ]
    assert not offenders, f"credential-type files are tracked: {offenders}"


def test_no_secrets_in_tracked_files():
    this_file = Path(__file__).resolve()
    findings = []
    for path in tracked_files():
        full = REPO_ROOT / path
        if path.endswith(SKIP_SUFFIXES) or not full.is_file() or full.resolve() == this_file:
            continue
        try:
            text = full.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            for name, pattern in PATTERNS.items():
                if re.search(pattern, line):
                    findings.append(f"{path}:{number}: {name}")
            for account in ACCOUNT_IN_ARN.findall(line):
                if account not in PLACEHOLDER_ACCOUNTS:
                    findings.append(f"{path}:{number}: real-looking AWS account ID in an ARN")
    assert not findings, "possible secrets committed:\n" + "\n".join(findings)


def test_env_example_holds_no_values_for_sensitive_settings():
    sensitive = re.compile(r"(?i)(secret|password|token|api_?key|private)")
    for line in (REPO_ROOT / ".env.example").read_text().splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        name, value = line.split("=", 1)
        if sensitive.search(name):
            assert not value.strip(), f"{name} must be left empty in .env.example"


def test_scanner_recognises_a_real_looking_key():
    """The patterns must actually fire, or a clean result means nothing."""
    planted = "AKIA" + "ABCDEFGHIJKLMNOP"
    assert re.search(PATTERNS["AWS access key ID"], f'key = "{planted}"')
    assert ACCOUNT_IN_ARN.findall("arn:aws:iam::" + "210987654321" + ":role/x") == ["210987654321"]
