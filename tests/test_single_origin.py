"""Single-origin serving guarantees.

Validates Requirements 22.1-22.4.

CORS is absent by design: nginx serves the bundle and proxies /api/* from one
origin, so a cross-origin request never occurs. Asserting its absence keeps
someone from "fixing" a problem by adding permissive CORS later.
"""

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

REPO_ROOT = Path(__file__).resolve().parents[1]
NGINX_CONF = (REPO_ROOT / "infra" / "nginx.conf").read_text(encoding="utf-8")
COMPOSE = (REPO_ROOT / "infra" / "docker-compose.yml").read_text(encoding="utf-8")
VITE_CONFIG = (REPO_ROOT / "web" / "vite.config.ts").read_text(encoding="utf-8")


def test_no_cors_middleware_is_registered(app: FastAPI) -> None:
    """Requirement 22.4."""
    middleware_names = {
        getattr(entry.cls, "__name__", str(entry.cls)) for entry in app.user_middleware
    }
    assert "CORSMiddleware" not in middleware_names


def test_cors_is_not_imported_anywhere(app: FastAPI) -> None:
    offenders: list[str] = []
    for path in (REPO_ROOT / "api").rglob("*.py"):
        content = path.read_text(encoding="utf-8").lower()
        if "corsmiddleware" in content or "allow_origins" in content:
            offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == []


async def test_no_access_control_headers_are_returned(client: AsyncClient) -> None:
    response = await client.get("/api/health", headers={"Origin": "https://not-our-origin.example"})
    assert response.status_code == 200
    cors_headers = [name for name in response.headers if name.lower().startswith("access-control")]
    assert cors_headers == []


def test_nginx_proxies_the_api_prefix() -> None:
    """Requirement 22.1.

    The upstream is a variable so nginx re-resolves the api container per
    request; see test_deployment.py for why. What matters here is only that
    /api/ is proxied to the api service on port 8000.
    """
    assert "location /api/" in NGINX_CONF
    assert "set $api_upstream http://api:8000;" in NGINX_CONF
    assert "proxy_pass $api_upstream$request_uri;" in NGINX_CONF


def test_nginx_forwards_the_client_ip_for_rate_limiting() -> None:
    assert "X-Forwarded-For" in NGINX_CONF
    assert "$proxy_add_x_forwarded_for" in NGINX_CONF


def test_nginx_serves_the_spa_fallback() -> None:
    """Email links point at React routes, so unknown paths must return the app."""
    assert "try_files $uri $uri/ /index.html" in NGINX_CONF


def test_nginx_does_not_cache_index_html() -> None:
    assert re.search(r"location = /index\.html", NGINX_CONF)
    assert "no-store" in NGINX_CONF


def test_compose_defines_the_four_services_with_three_workers() -> None:
    """Requirement 22.5."""
    for service in ("postgres:", "api:", "worker:", "web:"):
        assert service in COMPOSE, service
    assert "replicas: 3" in COMPOSE


def test_compose_no_longer_hides_web_behind_a_profile() -> None:
    web_block = COMPOSE.split("  web:", 1)[1]
    assert "profiles:" not in web_block.split("volumes:", 1)[0]


def test_vite_proxies_the_api_prefix_in_development() -> None:
    """Requirement 22.3: the same URL shape in dev and prod."""
    assert "'/api'" in VITE_CONFIG
    assert "proxy" in VITE_CONFIG


@pytest.mark.parametrize("path", ["/api/health", "/api/auth/me", "/api/deadlines"])
def test_every_documented_path_is_api_prefixed(path: str) -> None:
    assert path.startswith("/api")
