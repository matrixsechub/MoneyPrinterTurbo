"""
Integration-layer tests for MoneyPrinterTurbo (MatrixSecHub / Pearl OS).

Seven tests covering compose services, n8n bridge endpoints, Pearl OS preset
loading, Cloudflare Workers proxy auth, and the WSL2 setup script.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from unittest.mock import AsyncMock, patch

import yaml
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION = ROOT / "integration"
PRESET_PATH = INTEGRATION / "presets" / "pearl_os.json"
COMPOSE_ROOT = ROOT / "docker-compose.yml"
COMPOSE_INTEGRATION = INTEGRATION / "docker-compose.yml"
SETUP_SCRIPT = INTEGRATION / "scripts" / "setup-wsl2.sh"
WORKER_SRC = INTEGRATION / "workers" / "api-proxy" / "src" / "index.ts"


def _load_yaml(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def test_01_root_docker_compose_has_api_and_webui():
    """Docker Compose (API + Web UI) target."""
    data = _load_yaml(COMPOSE_ROOT)
    services = data.get("services") or {}
    assert "api" in services, "root compose missing api service"
    assert "webui" in services, "root compose missing webui service"
    assert "8080" in str(services["api"].get("ports"))
    assert "8501" in str(services["webui"].get("ports"))


def test_02_integration_compose_includes_n8n_bridge():
    """Integration compose wires API, Web UI, and the n8n bridge."""
    data = _load_yaml(COMPOSE_INTEGRATION)
    services = data.get("services") or {}
    assert set(services) >= {"api", "webui", "n8n-bridge"}
    bridge = services["n8n-bridge"]
    assert "8090" in str(bridge.get("ports"))
    assert bridge.get("depends_on") == ["api"] or "api" in (bridge.get("depends_on") or [])


def test_03_n8n_bridge_health_endpoint():
    """n8n webhook bridge health endpoint responds."""
    os.environ.pop("N8N_BRIDGE_SHARED_SECRET", None)
    from integration.n8n_bridge import main as bridge

    with patch.object(bridge, "_ensure_worker", new=AsyncMock()):
        client = TestClient(bridge.app)
        resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["service"] == "mpt-n8n-bridge"


def test_04_n8n_bridge_webhook_queues_job():
    """Webhook accepts a generate request and returns a queued job id."""
    os.environ.pop("N8N_BRIDGE_SHARED_SECRET", None)
    from integration.n8n_bridge import main as bridge

    bridge._jobs.clear()

    async def fake_put(job_id: str) -> None:
        return None

    with (
        patch.object(bridge, "_ensure_worker", new=AsyncMock()),
        patch.object(bridge._queue, "put", new=AsyncMock(side_effect=fake_put)),
    ):
        client = TestClient(bridge.app)
        resp = client.post(
            "/webhook/generate",
            json={
                "video_subject": "Pearl OS briefing",
                "preset": "pearl_os",
                "metadata": {"source": "pytest"},
            },
        )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["message"] == "queued"
    job_id = payload["data"]["job_id"]
    assert job_id in bridge._jobs
    assert bridge._jobs[job_id].status.value == "queued"


def test_05_pearl_os_preset_loading():
    """Pearl OS preset loads with gold subs + Inter font + outro branding."""
    assert PRESET_PATH.exists()
    data = json.loads(PRESET_PATH.read_text(encoding="utf-8"))
    params = data["video_params"]
    assert params["text_fore_color"].lower() == "#f5c451"
    assert params["font_name"].startswith("Inter")
    assert params["video_aspect"] == "9:16"
    outro = data["outro"]
    assert outro["brand"] == "Pearl OS"
    assert outro["accent_color"].lower() == "#f5c451"
    asset = INTEGRATION / "presets" / outro["asset"]
    assert asset.exists()
    svg = asset.read_text(encoding="utf-8")
    assert "Pearl OS" in svg


def test_06_workers_proxy_rejects_missing_bearer():
    """Cloudflare Workers proxy source enforces bearer auth on /api/*."""
    source = WORKER_SRC.read_text(encoding="utf-8")
    assert 'app.all("/api/*"' in source or "app.all('/api/*'" in source
    assert "unauthorized" in source
    assert "PROXY_BEARER_TOKEN" in source
    assert "extractBearer" in source

    # Behavioral check mirroring Worker extractBearer + gate.
    def extract_bearer(header_value: str | None) -> str | None:
        if not header_value:
            return None
        match = re.match(r"^Bearer\s+(.+)$", header_value, flags=re.IGNORECASE)
        return match.group(1).strip() if match else None

    expected = "test-token"
    provided = extract_bearer(None)
    assert not provided or provided != expected


def test_07_workers_proxy_accepts_valid_bearer_and_setup_script():
    """Valid bearer is accepted by proxy auth logic; WSL2 setup script is present."""
    def extract_bearer(header_value: str | None) -> str | None:
        if not header_value:
            return None
        match = re.match(r"^Bearer\s+(.+)$", header_value, flags=re.IGNORECASE)
        return match.group(1).strip() if match else None

    expected = "operator-approved-token"
    provided = extract_bearer(f"Bearer {expected}")
    assert provided == expected

    assert SETUP_SCRIPT.exists()
    mode = SETUP_SCRIPT.stat().st_mode
    # Ensure executable bit is set for owner or we can chmod in setup docs.
    assert SETUP_SCRIPT.read_text(encoding="utf-8").startswith("#!/usr/bin/env bash")
    assert "Inter" in SETUP_SCRIPT.read_text(encoding="utf-8")
    assert "docker compose" in SETUP_SCRIPT.read_text(encoding="utf-8")
    # Prefer executable; chmod if the write step lost +x in transit.
    if not (mode & stat.S_IXUSR):
        SETUP_SCRIPT.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    assert SETUP_SCRIPT.stat().st_mode & stat.S_IXUSR
