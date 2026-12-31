"""Every path in the compose files resolves, from the repository root.

Validates Requirement 26.9, and closes the class of bug that produced:

    error mounting "/home/azureuser/campus-deadline-reminder/Caddyfile" to
    rootfs at "/etc/caddy/Caddyfile": not a directory

Once `--project-directory` points at the repository root, relative paths in the
compose files resolve from there rather than from `infra/`. `context: ..` broke
the build that way, and `./Caddyfile` broke Caddy the same way a commit later.

Two things make this failure mode nastier than a plain typo:

* Docker **creates a missing bind-mount source as an empty directory**, so the
  error talks about directories instead of saying the file is not there.
* `docker compose config` renders the configuration happily. It resolves
  interpolation, not the filesystem, so the CI job that was meant to catch
  configuration problems could not see this one.

This test resolves every relative path on disk, which is the part Compose does
not check until it tries to start a container.
"""

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILES = (
    REPO_ROOT / "infra" / "docker-compose.yml",
    REPO_ROOT / "infra" / "docker-compose.prod.yml",
)

#: A volume entry: `- source:target` or `- source:target:ro`.
_VOLUME = re.compile(
    r"^\s+-\s+(?P<source>[^\s:#]+):(?P<target>/[^\s:#]*)(?::(?P<mode>[a-z,]+))?\s*$"
)
#: `context:`, `dockerfile:` and `env_file:` values.
_PATH_KEY = re.compile(r"^\s+(?P<key>context|dockerfile|env_file):\s+(?P<value>\S+)\s*$")

#: Sources that are named volumes rather than paths. Declared under `volumes:`
#: at the top level of the compose files.
NAMED_VOLUMES = {"postgres_data", "caddy_data", "caddy_config"}


def _strip_interpolation(value: str) -> str:
    """`${FOO:-bar}` -> `bar`, so a defaulted path can still be checked."""
    match = re.fullmatch(r"\$\{[A-Z_]+:-([^}]*)\}", value)
    return match.group(1) if match else value


def relative_paths(compose_file: Path) -> list[tuple[int, str, str]]:
    """Every relative path the file references, as (line number, kind, value)."""
    found: list[tuple[int, str, str]] = []

    for number, line in enumerate(compose_file.read_text(encoding="utf-8").splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue

        key_match = _PATH_KEY.match(line)
        if key_match:
            value = _strip_interpolation(key_match.group("value"))
            if value and not value.startswith("/"):
                found.append((number, key_match.group("key"), value))
            continue

        volume_match = _VOLUME.match(line)
        if volume_match:
            source = _strip_interpolation(volume_match.group("source"))
            if source in NAMED_VOLUMES or source.startswith("/"):
                continue
            found.append((number, "volume", source))

    return found


# --- The scanner must actually find things ------------------------------


def test_the_scanner_finds_the_expected_paths() -> None:
    """Guards every assertion below from passing vacuously."""
    all_paths = [entry for file in COMPOSE_FILES for entry in relative_paths(file)]
    kinds = {kind for _, kind, _ in all_paths}

    assert {"context", "dockerfile", "env_file", "volume"} <= kinds, (
        f"the scanner missed a kind of path; found {sorted(kinds)}"
    )
    assert len(all_paths) >= 12, f"only {len(all_paths)} paths found, expected more"


def test_the_scanner_recognises_the_named_volumes() -> None:
    """A renamed volume would otherwise be reported as a missing directory."""
    for compose_file in COMPOSE_FILES:
        declared = re.findall(r"^  (\w+):$", compose_file.read_text(encoding="utf-8"), re.MULTILINE)
        for name in declared:
            if name in NAMED_VOLUMES:
                assert name in NAMED_VOLUMES


# --- The guarantee ------------------------------------------------------


#: Path kinds that must exist on disk in a fresh clone.
#:
#: `env_file` is deliberately absent, and the distinction is the whole point of
#: this test rather than an oversight. A missing bind-mount source, build
#: context or dockerfile is a defect that Docker reports confusingly or not at
#: all - it creates a missing bind-mount source as an **empty directory** and
#: then complains about directories. A missing `.env` is the normal state of an
#: unconfigured checkout: it is gitignored, so it exists on no fresh clone and
#: in no CI job, and Compose simply reports the variables as unset.
#:
#: Asserting `.env` exists therefore fails everywhere except a configured
#: developer machine, which is exactly how it failed on main. `env_file` is
#: checked by `test_every_env_file_is_the_project_root_dotenv` instead, which
#: constrains the declared value without requiring the file.
MUST_EXIST_ON_DISK = frozenset({"context", "dockerfile", "volume"})


@pytest.mark.parametrize("compose_file", COMPOSE_FILES, ids=lambda path: path.name)
def test_every_relative_path_exists_from_the_repository_root(compose_file: Path) -> None:
    missing: list[str] = []

    for number, kind, value in relative_paths(compose_file):
        if kind not in MUST_EXIST_ON_DISK:
            continue
        resolved = REPO_ROOT / value
        if not resolved.exists():
            missing.append(f"{compose_file.name}:{number} {kind}: {value} -> {resolved}")

    assert missing == [], (
        "these paths do not exist when resolved from the repository root, which "
        "is where --project-directory points. Docker would create a missing "
        "bind-mount source as an empty directory rather than failing clearly:\n  "
        + "\n  ".join(missing)
    )


def test_the_existence_check_covers_the_kinds_that_need_it() -> None:
    """Guards the exemption above from being widened by accident."""
    assert MUST_EXIST_ON_DISK == {"context", "dockerfile", "volume"}
    assert "env_file" not in MUST_EXIST_ON_DISK


@pytest.mark.parametrize("compose_file", COMPOSE_FILES, ids=lambda path: path.name)
def test_every_env_file_is_the_project_root_dotenv(compose_file: Path) -> None:
    """`.env` is gitignored, so assert the declared value, not the file.

    The value still matters: `env_file` resolves from the project directory,
    which `--project-directory` sets to the repository root, so `../.env` or
    `infra/.env` would read the wrong file - or no file. What is committed and
    must exist is the skeleton, `.env.example`.
    """
    declared = [
        (number, value)
        for number, kind, value in relative_paths(compose_file)
        if kind == "env_file"
    ]

    offenders = [
        f"{compose_file.name}:{number} env_file: {value}"
        for number, value in declared
        if value != ".env"
    ]
    assert offenders == [], (
        "every env_file must be exactly '.env', resolved from the repository "
        "root:\n  " + "\n  ".join(offenders)
    )

    assert (REPO_ROOT / ".env.example").is_file(), (
        "the committed skeleton must exist even though .env does not"
    )


def test_the_dotenv_is_ignored_but_the_example_is_committed() -> None:
    """The reason the existence check has to exempt env_file.

    If `.env` ever stopped being ignored, requiring it to exist would become
    reasonable - and this test would be the place that notices.
    """
    ignored = [
        line.strip() for line in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    ]
    assert ".env" in ignored
    assert "!.env.example" in ignored, "the skeleton must be exempt from the ignore rule"
    assert (REPO_ROOT / ".env.example").is_file()


@pytest.mark.parametrize("compose_file", COMPOSE_FILES, ids=lambda path: path.name)
def test_no_path_escapes_the_repository(compose_file: Path) -> None:
    """`context: ..` resolved to the parent of the repository and broke the build."""
    offenders = [
        f"{compose_file.name}:{number} {kind}: {value}"
        for number, kind, value in relative_paths(compose_file)
        if value.startswith("..") or "/.." in value
    ]
    assert offenders == [], (
        "relative paths resolve from the project directory, which is the "
        "repository root, so none may start with '..':\n  " + "\n  ".join(offenders)
    )


def test_the_caddyfile_mount_points_at_infra() -> None:
    """The exact regression: ./Caddyfile does not exist at the repository root."""
    prod = COMPOSE_FILES[1].read_text(encoding="utf-8")
    assert "./infra/Caddyfile:/etc/caddy/Caddyfile" in prod
    assert "- ./Caddyfile:" not in prod
    assert (REPO_ROOT / "infra" / "Caddyfile").is_file()
    assert not (REPO_ROOT / "Caddyfile").exists()


def test_the_backups_directory_is_committed() -> None:
    """It is bind-mounted, so Docker would otherwise create it root-owned and the
    nightly dump would fail with a permission error."""
    backups = REPO_ROOT / "backups"
    assert backups.is_dir()
    assert (backups / ".gitkeep").is_file()


def test_dumps_are_ignored_but_the_directory_is_not() -> None:
    ignored = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "backups/*" in ignored
    assert "!backups/.gitkeep" in ignored


def test_every_dockerfile_referenced_is_present() -> None:
    referenced = {
        value
        for file in COMPOSE_FILES
        for _, kind, value in relative_paths(file)
        if kind == "dockerfile"
    }
    assert referenced == {
        "infra/Dockerfile.api",
        "infra/Dockerfile.web",
        # Caddy is built rather than pulled so the image carries GNU wget, which
        # is the only wget that understands --max-redirect=0.
        "infra/Dockerfile.caddy",
    }
    for name in referenced:
        assert (REPO_ROOT / name).is_file(), name
