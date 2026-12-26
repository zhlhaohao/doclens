# -*- coding: utf-8 -*-
"""关于对话框测速端点的 HTTP 层回归。"""
import pytest
from fastapi.testclient import TestClient

from doclens.web_v2.api.network import DEFAULT_TRANSFER_BYTES, MAX_TRANSFER_BYTES
from doclens.web_v2.app import create_app


@pytest.fixture()
def client():
    return TestClient(create_app(), client=("127.0.0.1", 50000))


def test_ping_is_empty_and_uncached(client):
    response = client.get("/api/network/ping")
    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["cache-control"] == "no-store"


def test_download_returns_requested_uncompressed_bytes(client):
    response = client.get(
        "/api/network/download?bytes=4096",
        headers={"Accept-Encoding": "gzip"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers.get("content-encoding") is None
    assert len(response.content) == 4096


def test_download_default_is_four_mib(client):
    response = client.get("/api/network/download", headers={"Accept-Encoding": "identity"})
    assert response.status_code == 200
    assert len(response.content) == DEFAULT_TRANSFER_BYTES


def test_upload_reports_exact_byte_count(client):
    payload = b"x" * 4096
    response = client.post("/api/network/upload", content=payload)
    assert response.status_code == 200
    assert response.json() == {"received_bytes": len(payload)}


def test_transfer_size_is_bounded(client):
    assert client.get(f"/api/network/download?bytes={MAX_TRANSFER_BYTES + 1}").status_code == 422
    response = client.post(
        "/api/network/upload",
        content=b"x" * (MAX_TRANSFER_BYTES + 1),
    )
    assert response.status_code == 413
    assert response.json()["code"] == "PAYLOAD_TOO_LARGE"
