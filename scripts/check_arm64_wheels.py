"""Verify every pinned runtime dependency resolves to an ARM64 wheel.

    uv run python -m scripts.check_arm64_wheels

The deployment target is an Oracle Cloud ARM64 VM. Several runtime dependencies
ship compiled extensions - psycopg[binary], bcrypt, pydantic-core, greenlet,
uvloop, httptools, watchfiles - and a missing aarch64 wheel turns an image build
into a source build needing a compiler toolchain, or fails outright.

This resolves the locked runtime set against an ARM64 platform with source
builds disabled, so a missing wheel is reported rather than silently compiled.
Exits non-zero on failure, which is what makes it usable in CI.
"""

import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

#: The platform that must resolve. python:3.12-slim is Debian 12 with glibc
#: 2.36, and the Oracle VM runs Ubuntu 22.04 with glibc 2.35; both satisfy
#: manylinux_2_28, which needs glibc 2.28 or newer.
REQUIRED_PLATFORM = "aarch64-manylinux_2_28"

#: Checked for information only. greenlet 3.5.6 publishes aarch64 wheels for
#: manylinux_2_28 but not for the older manylinux2014 tag, so this one is
#: expected to fail and says nothing about our target. It is reported because a
#: future move to an older base image would make it the binding constraint.
INFORMATIONAL_PLATFORM = "aarch64-manylinux2014"

PYTHON_VERSION = "3.12"


def export_runtime_requirements(destination: Path) -> int:
    """Write the locked runtime dependency set, returning the package count."""
    result = subprocess.run(
        [
            "uv",
            "export",
            "--no-dev",
            "--frozen",
            "--no-emit-project",
            "--format",
            "requirements-txt",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print("error: uv export failed", file=sys.stderr)
        print(result.stderr, file=sys.stderr)
        raise SystemExit(2)

    destination.write_text(result.stdout, encoding="utf-8")
    return len([line for line in result.stdout.splitlines() if re.match(r"^[A-Za-z]", line)])


def resolve_for(platform: str, requirements: Path) -> tuple[bool, str]:
    """True when every requirement has a wheel for `platform`."""
    result = subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--dry-run",
            "--no-installer-metadata",
            # The whole point: refuse to fall back to a source build.
            "--only-binary",
            ":all:",
            "--python-platform",
            platform,
            "--python-version",
            PYTHON_VERSION,
            "-r",
            str(requirements),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    output = f"{result.stdout}\n{result.stderr}"
    return result.returncode == 0, output


def main() -> int:
    with tempfile.TemporaryDirectory() as directory:
        requirements = Path(directory) / "runtime-requirements.txt"
        count = export_runtime_requirements(requirements)
        print(f"Checking {count} locked runtime packages for ARM64 wheels.\n")

        required_ok, required_output = resolve_for(REQUIRED_PLATFORM, requirements)
        print(f"  {'PASS' if required_ok else 'FAIL'}  {REQUIRED_PLATFORM}  (required)")
        if not required_ok:
            for cause in _causes(required_output):
                print(f"        {cause}")

        informational_ok, informational_output = resolve_for(INFORMATIONAL_PLATFORM, requirements)
        print(
            f"  {'pass' if informational_ok else 'note'}  {INFORMATIONAL_PLATFORM}  (informational)"
        )
        if not informational_ok:
            for cause in _causes(informational_output):
                print(f"        {cause}")
            print(
                "        Not a problem for this deployment: the base image and "
                "the VM both have glibc newer than 2.28."
            )

    print()
    if not required_ok:
        print(
            f"An ARM64 wheel is missing for {REQUIRED_PLATFORM}. Report it rather "
            "than switching to a source build: a source build needs a compiler in "
            "the image and turns a 30-second layer into several minutes on a "
            "2-OCPU VM.",
            file=sys.stderr,
        )
        return 1

    print(f"Every runtime dependency has an ARM64 wheel for {REQUIRED_PLATFORM}.")
    return 0


def _causes(output: str) -> list[str]:
    """The lines on which uv names the offending package."""
    return [
        line.strip()
        for line in output.splitlines()
        if "cause:" in line or "no usable wheels" in line
    ][:5]


if __name__ == "__main__":
    raise SystemExit(main())
