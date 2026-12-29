"""T037 / PR #39. Keep the unfiltered audit. Unexpected output fails closed."""

import hashlib
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

START = datetime(2026, 12, 29, 2, 30, 46, tzinfo=UTC)
END = datetime(2027, 1, 1, 2, 30, 46, tzinfo=UTC)
API = "apps/api/src/yihe_api/"
REVIEWED = {
    "uv.lock": "ed5b0b592d5e354f60a8d1296fc4a6b7be9291f114945dc18796637a1ec73726",
    API + "files/validation.py": "671d516abcb5faf0ad49374a73a7ff079caacc0d591a7c73f0318d787157f964",
    API + "master_data/customer_spreadsheet.py": "d4930a6f09c41352b791a54f049cee02"
    "7f8ffbc32d79ab16594db4054301f71c",
    "apps/api/integration/test_file_storage.py": "1c6056de7bcfa60571667aa13712a8c2"
    "b1b62e95058a5643a77e75f32e43101e",
    "scripts/seed/brand_sample.py": "fe2213ca1f2d8e53f52a9ef5601fc4f5"
    "d8c611745b06727b7464eed3fcdcedab",
}
REPORT = (
    """Found 1 known vulnerability and no adverse project statuses in 52 packages
Vulnerabilities:
pillow 13.0.0 has 1 known vulnerability:
- GHSA-rr9w-vmjp-9cg9: Pillow: """
    """ImageMath integer division and modulo can trigger a hardware exception
  No fix versions available
  Advisory information: https://nvd.nist.gov/vuln/detail/CVE-2026-137940"""
)


def matches(output: str, now: datetime) -> bool:
    lines = [line.rstrip() for line in output.splitlines() if line.strip()]
    if lines and lines[0] == (
        "warning: `uv audit` is experimental and may "
        "change without warning. Pass `--preview-features audit-command` "
        "to disable this warning."
    ):
        lines.pop(0)
    if lines and re.fullmatch(r"Resolved 54 packages in [0-9.]+(?:ms|s|µs)", lines[0]):
        lines.pop(0)
    return START <= now < END and lines == REPORT.splitlines()


def unchanged() -> bool:
    for name, digest in REVIEWED.items():
        data = Path(name).read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(data).hexdigest() != digest:
            return False
    for root in ("apps", "scripts"):
        for path in Path(root).rglob("*.py"):
            if path.as_posix() not in REVIEWED and re.search(
                rb"\bPIL\b|ImageMath|_imagingmath", path.read_bytes()
            ):
                return False
    return True


def main() -> int:
    audit = subprocess.run(
        ["uv", "audit", "--locked"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={**os.environ, "NO_COLOR": "1"},
    )
    print(audit.stdout, flush=True)
    if audit.returncode == 0:
        return 0
    now = datetime.now(UTC)
    if audit.returncode != 1 or not matches(audit.stdout, now) or not unchanged():
        return 1
    message = (
        f"T037 PR #39 / Pillow 13.0.0 / CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9 "
        f"ImageMath unreachable. Exception applied at {now.isoformat()} until {END.isoformat()} "
        f"for {os.environ.get('GITHUB_SHA', 'local')}. See docs/T037.md."
    )
    print("::warning::" + message)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            print(message, file=summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
