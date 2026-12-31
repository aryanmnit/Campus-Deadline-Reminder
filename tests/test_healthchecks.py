"""Every healthcheck probes the thing it claims to probe.

This closes a class of bug, not a single instance. Four healthchecks in this
project have now been aimed at the wrong target, and each one cost real time:

1. `web` probed `http://localhost/`, which resolves to `::1` first in that
   image while nginx binds `0.0.0.0:80` only. Connection refused against a
   perfectly healthy server.
2. `migrate` ran from a per-service image tag that could go stale, so the
   healthy-looking container was running code nobody had deployed.
3. `caddy` probed `http://127.0.0.1:80/`, which Caddy answers with its
   automatic HTTP->HTTPS redirect. wget followed the 308 back into Caddy over
   TLS with no usable SNI, the handshake failed, and FailingStreak reached
   **300** while the site served correctly over HTTPS the whole time.

The shape is always the same: the probe exercises something adjacent to
liveness - name resolution, a stale image, a redirect chain - and reports on
that instead. A probe that fails against a healthy server is worse than no
probe, because it trains everyone to ignore the health column.

Two invariants make the whole class unrepresentable:

* **An explicit `127.0.0.1` literal.** Never `localhost`, which depends on the
  image's resolver order and the server's bind address agreeing.
* **`--max-redirect=0`.** A probe must grade the server it is pointed at. With
  redirects followed, a 200 can come from somewhere else entirely and a failure
  can come from a hop the probe was never meant to test.

Both compose files are parsed, and so are the `HEALTHCHECK` instructions in the
Dockerfiles - otherwise the rule could be dodged by moving a probe from one to
the other.

Parsed by text rather than with PyYAML deliberately: `tests/test_dependency_policy.py`
pins the declared dependencies to an exact set, and `tests/test_compose_paths.py`
already set the precedent of scanning these files line by line.
"""

import re
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

COMPOSE_FILES = (
    REPO_ROOT / "infra" / "docker-compose.yml",
    REPO_ROOT / "infra" / "docker-compose.prod.yml",
)
DOCKERFILES = (
    REPO_ROOT / "infra" / "Dockerfile.api",
    REPO_ROOT / "infra" / "Dockerfile.web",
    REPO_ROOT / "infra" / "Dockerfile.caddy",
)

#: A service key, at two spaces under the top-level `services:` mapping.
_SERVICE = re.compile(r"^  (?P<name>[A-Za-z0-9_-]+):\s*$")
#: The `healthcheck:` key, at four spaces inside a service.
_HEALTHCHECK = re.compile(r"^    healthcheck:\s*$")
#: Its `test:` key, at six spaces. The value may continue onto later lines.
_TEST = re.compile(r"^      test:(?P<rest>.*)$")
#: Any other service-level key, which ends the healthcheck block.
_SERVICE_LEVEL_KEY = re.compile(r"^    \S")


@dataclass(frozen=True)
class Probe:
    """One healthcheck command, and where it came from."""

    source: str
    service: str
    line: int
    command: str

    def __str__(self) -> str:
        return f"{self.source}:{self.line} ({self.service}): {self.command}"

    @property
    def is_http(self) -> bool:
        return "http://" in self.command or "https://" in self.command


def _collect_value(lines: list[str], index: int, rest: str) -> tuple[str, int]:
    """The full `test:` value, which may be a flow sequence spanning lines.

    Returns the joined text and how many lines it occupied.
    """
    value = rest.strip()
    # A scalar, or a flow sequence that closes on the same line.
    if value and value.count("[") == value.count("]"):
        return value, 1

    consumed = 1
    for line in lines[index + 1 :]:
        value = f"{value} {line.strip()}"
        consumed += 1
        if value.count("[") > 0 and value.count("[") == value.count("]"):
            break
    return value, consumed


def _command(value: str) -> str:
    """The probe as a single command string.

    `["CMD", "wget", "--spider", "http://..."]` and
    `["CMD-SHELL", "pg_isready ..."]` both flatten to their arguments joined by
    spaces, which is what the assertions below search.
    """
    tokens = re.findall(r'"([^"]*)"', value)
    if tokens:
        return " ".join(tokens)
    return value.strip("[] ")


def compose_probes(compose_file: Path) -> list[Probe]:
    """Every healthcheck declared in one compose file."""
    lines = compose_file.read_text(encoding="utf-8").splitlines()
    probes: list[Probe] = []
    service = ""
    in_healthcheck = False
    index = 0

    while index < len(lines):
        line = lines[index]
        if not line.strip() or line.lstrip().startswith("#"):
            index += 1
            continue

        service_match = _SERVICE.match(line)
        if service_match:
            service = service_match.group("name")
            in_healthcheck = False
            index += 1
            continue

        if _HEALTHCHECK.match(line):
            in_healthcheck = True
            index += 1
            continue

        if in_healthcheck and _SERVICE_LEVEL_KEY.match(line):
            in_healthcheck = False

        if in_healthcheck:
            test_match = _TEST.match(line)
            if test_match:
                value, consumed = _collect_value(lines, index, test_match.group("rest"))
                probes.append(Probe(compose_file.name, service, index + 1, _command(value)))
                index += consumed
                continue

        index += 1

    return probes


def dockerfile_probes(dockerfile: Path) -> list[Probe]:
    """Every `HEALTHCHECK` instruction in one Dockerfile, continuations joined."""
    lines = dockerfile.read_text(encoding="utf-8").splitlines()
    probes: list[Probe] = []

    for number, line in enumerate(lines, 1):
        if not line.startswith("HEALTHCHECK"):
            continue
        command = line
        offset = number
        while command.rstrip().endswith("\\") and offset < len(lines):
            joined = command.rstrip().removesuffix("\\").rstrip()
            command = f"{joined} {lines[offset].strip()}"
            offset += 1
        probes.append(Probe(dockerfile.name, dockerfile.suffix.lstrip("."), number, command))

    return probes


def all_probes() -> list[Probe]:
    return [probe for file in COMPOSE_FILES for probe in compose_probes(file)] + [
        probe for file in DOCKERFILES for probe in dockerfile_probes(file)
    ]


def http_probes() -> list[Probe]:
    return [probe for probe in all_probes() if probe.is_http]


# --- The scanner must actually find things ----------------------------------
#
# Without these, every assertion below would pass against an empty list, which
# is precisely how a healthcheck test would fail to notice a deleted
# healthcheck.


def test_the_scanner_finds_every_declared_healthcheck() -> None:
    found = {(probe.source, probe.service) for probe in all_probes()}
    assert found == {
        ("docker-compose.yml", "postgres"),
        ("docker-compose.prod.yml", "caddy"),
        ("Dockerfile.web", "web"),
    }, f"the scanner found {sorted(found)}"


def test_the_scanner_parses_the_flow_sequence_and_the_scalar_forms() -> None:
    """postgres uses a one-line CMD-SHELL list; caddy's CMD list spans lines."""
    by_service = {probe.service: probe.command for probe in all_probes()}

    assert by_service["postgres"].startswith("CMD-SHELL pg_isready")
    assert by_service["caddy"].startswith("CMD wget")
    assert by_service["caddy"].endswith("http://127.0.0.1:80/healthz")
    # The multi-line form must not have been truncated at the first line.
    assert "--spider" in by_service["caddy"]


def test_at_least_one_probe_is_an_http_probe() -> None:
    assert len(http_probes()) >= 2, "the HTTP assertions below would be vacuous"


# --- The two invariants -----------------------------------------------------


def test_every_http_probe_uses_the_ipv4_loopback_literal() -> None:
    """`localhost` resolved to ::1 while nginx bound 0.0.0.0, and the probe
    reported connection refused against a healthy server."""
    offenders = [str(probe) for probe in http_probes() if "127.0.0.1" not in probe.command]
    assert offenders == [], (
        "every HTTP healthcheck must name 127.0.0.1 explicitly. A hostname "
        "depends on the image's resolver order agreeing with the server's bind "
        "address, and when they disagree the probe fails against a healthy "
        "server:\n  " + "\n  ".join(offenders)
    )


@pytest.mark.parametrize("hostname", ["localhost", "[::1]", "0.0.0.0", "host.docker.internal"])
def test_no_http_probe_uses_a_resolvable_hostname(hostname: str) -> None:
    offenders = [str(probe) for probe in http_probes() if f"//{hostname}" in probe.command]
    assert offenders == [], f"{hostname!r} must not appear in a healthcheck URL:\n  " + "\n  ".join(
        offenders
    )


def test_every_http_probe_refuses_to_follow_redirects() -> None:
    """Caddy's probe followed a 308 into a TLS handshake with no usable SNI and
    failed 300 times in a row while the site served correctly."""
    offenders = [str(probe) for probe in http_probes() if "--max-redirect=0" not in probe.command]
    assert offenders == [], (
        "every HTTP healthcheck must pass --max-redirect=0, so a redirect is "
        "reported as a failure instead of being followed. A probe that follows "
        "redirects grades whatever it lands on, which is not the service it was "
        "pointed at:\n  " + "\n  ".join(offenders)
    )


def test_no_probe_follows_redirects_by_another_name() -> None:
    """curl's spelling of the same mistake, in case a probe is ever rewritten."""
    for probe in http_probes():
        assert " -L" not in probe.command, f"curl -L follows redirects: {probe}"
        assert "--location" not in probe.command, f"curl --location follows redirects: {probe}"


# --- The Caddy probe specifically -------------------------------------------


def test_the_caddy_probe_targets_the_dedicated_health_route() -> None:
    """Not `/`, which Caddy answers with the automatic HTTPS redirect."""
    caddy = next(probe for probe in all_probes() if probe.service == "caddy")
    assert caddy.command.endswith("/healthz")
    assert not caddy.command.endswith("127.0.0.1:80/")


def test_the_caddy_health_route_exists_in_the_caddyfile() -> None:
    """A probe pointed at a route that does not exist is the same bug again."""
    caddyfile = (REPO_ROOT / "infra" / "Caddyfile").read_text(encoding="utf-8")
    caddy = next(probe for probe in all_probes() if probe.service == "caddy")
    path = caddy.command.rsplit("127.0.0.1:80", 1)[1]

    assert f"handle {path} {{" in caddyfile, (
        f"the probe asks for {path}, which the Caddyfile does not route"
    )
    # On an http:// block, so it is not subject to the HTTPS redirect.
    assert "http://:80 {" in caddyfile


def test_the_https_redirect_preserves_the_request_method() -> None:
    """308, not 301, and the CI assertion must agree with the Caddyfile.

    CI checks that `/` answers 308; the Caddyfile said `permanent`, which is
    301, so the two disagreed and the job failed. The status matters on its own
    terms: 301 allows a client to rewrite a POST as a GET when it follows the
    redirect, so an http:// POST to /api/* would arrive as a GET and fail
    somewhere far from the cause. 308 keeps the method and body intact, which
    is why Caddy's own automatic redirect uses it.
    """
    caddyfile = (REPO_ROOT / "infra" / "Caddyfile").read_text(encoding="utf-8")
    assert "redir https://{$SITE_DOMAIN}{uri} 308" in caddyfile

    # Directives only. The comment above the redirect explains why `permanent`
    # is wrong, so searching the whole file would match the explanation.
    directives = [
        line.strip()
        for line in caddyfile.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    offenders = [line for line in directives if "permanent" in line]
    assert offenders == [], (
        "`permanent` is 301, which may turn a POST into a GET:\n  " + "\n  ".join(offenders)
    )

    workflow = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert 'test "$status" = "308"' in workflow, "CI must assert the same status"


def test_the_caddy_probe_has_a_start_period() -> None:
    """Caddy may be issuing a certificate on first boot; failing during that
    window would restart it mid-issuance and risk the rate limit."""
    prod = COMPOSE_FILES[1].read_text(encoding="utf-8")
    caddy_block = prod[prod.index("  caddy:") :]
    assert "start_period:" in caddy_block
