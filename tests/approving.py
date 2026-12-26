"""Approve as the review page does: with the fingerprint of what it was shown."""

from typing import Any

from httpx import AsyncClient, Response


async def approve(client: AsyncClient, endpoint: str, **fields: Any) -> Response:
    shown = (await client.get(endpoint)).json()
    return await client.post(
        f"{endpoint}/review",
        json={"approve": True, "review_fingerprint": shown.get("review_fingerprint"), **fields},
    )
