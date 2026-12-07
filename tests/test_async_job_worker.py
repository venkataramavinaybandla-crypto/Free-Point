"""Test that POST /v1/jobs returns 202 QUEUED immediately and the background worker completes the job."""

import asyncio
import time

import httpx
import pytest

from harness.app.auth.tokens import generate_api_key
from harness.app.core.worker import run_job_consumer
from harness.app.main import app
from harness.app.store.factory import get_api_key_store, get_job_store, reset_stores


async def _create_test_key(user_id: str = "usr-worker-test") -> str:
    full_key, key_id, prefix, key_hash = generate_api_key()
    store = get_api_key_store()
    await store.create_key(
        key_id=key_id,
        user_id=user_id,
        prefix=prefix,
        key_hash=key_hash,
        created_at=int(time.time()),
    )
    return full_key


@pytest.mark.asyncio
async def test_submit_returns_queued_immediately_and_worker_completes():
    """POST /v1/jobs returns 202 QUEUED in under 1s; polling later shows COMPLETED."""
    reset_stores()
    api_key = await _create_test_key()
    headers = {"Authorization": f"Bearer {api_key}"}

    t0 = time.monotonic()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/v1/jobs",
            json={"task": "Please echo something", "tools": ["echo"]},
            headers=headers,
        )
    elapsed = time.monotonic() - t0

    assert resp.status_code == 202, f"expected 202, got {resp.status_code}"
    data = resp.json()
    job_id = data["id"]
    assert data["status"] == "QUEUED"
    assert elapsed < 1.0, f"POST took {elapsed:.2f}s, expected < 1s"

    # Run one iteration of the job consumer to process the queued job
    await run_job_consumer(poll_timeout=0.5, max_messages=1)

    # Poll and verify the job completed
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        get_resp = await client.get(f"/v1/jobs/{job_id}", headers=headers)
    assert get_resp.status_code == 200
    result = get_resp.json()
    assert result["status"] == "COMPLETED", f"expected COMPLETED, got {result['status']}"

    reset_stores()
