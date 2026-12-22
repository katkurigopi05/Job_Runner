"""Offers routes and arithmetic (contract §C), against the test database."""

from decimal import Decimal
from uuid import uuid4

import pytest
from httpx import AsyncClient
from pydantic import ValidationError

from packages.career.contracts import Criterion, OfferScoreIn
from packages.career.offers import (
    check_scores,
    first_year_total,
    known_scores,
    steady_state_total,
    weighted_total,
)

ACME = {
    "company": "Acme",
    "title": "Engineer",
    "base": "150000.00",
    "bonus_target_pct": "10.00",
    "equity_per_year": "25000.00",
    "sign_on": "20000.00",
    "deadline": "2027-01-15",
}


def test_totals_are_decimal_sums() -> None:
    # 150000 + 15000 + 25000 (+ 20000 in the first year)
    assert steady_state_total(Decimal(150000), Decimal(10), Decimal(25000)) == Decimal("190000.00")
    assert first_year_total(
        Decimal(150000), Decimal(10), Decimal(25000), Decimal(20000)
    ) == Decimal("210000.00")
    # A cent-exact bonus: 123456.78 x 7.5% = 9259.2585 -> 9259.26
    assert steady_state_total(Decimal("123456.78"), Decimal("7.5"), Decimal(0)) == Decimal(
        "132716.04"
    )


def test_matrix_arithmetic() -> None:
    criteria = [Criterion(name="pay", weight=3), Criterion(name="team", weight=2)]
    assert weighted_total({"pay": 4, "team": 5}, criteria) == 22.0
    assert weighted_total({"pay": 4}, criteria) == 12.0
    assert known_scores({"pay": 4, "gone": 2}, criteria) == {"pay": 4}
    with pytest.raises(ValueError, match="Unknown criterion"):
        check_scores({"commute": 3}, criteria)
    for bad in (0, 6, True):
        with pytest.raises(ValueError, match="1-5"):
            check_scores({"pay": bad}, criteria)
    for flag in (True, False):
        with pytest.raises(ValidationError):
            OfferScoreIn.model_validate({"scores": {"pay": flag}})


async def test_offer_crud_returns_totals(client: AsyncClient) -> None:
    created = await client.post("/offers", json=ACME)
    assert created.status_code == 201, created.text
    offer = created.json()
    assert Decimal(offer["first_year_total"]) == Decimal("210000.00")
    assert Decimal(offer["steady_state_total"]) == Decimal("190000.00")
    assert offer["currency"] == "USD" and offer["deadline"] == "2027-01-15"

    updated = await client.put(f"/offers/{offer['id']}", json={**ACME, "sign_on": "0"})
    assert updated.status_code == 200
    assert Decimal(updated.json()["first_year_total"]) == Decimal("190000.00")

    listing = await client.get("/offers")
    assert [o["id"] for o in listing.json()] == [offer["id"]]
    assert (await client.get(f"/offers/{offer['id']}")).json()["sign_on"] in ("0.00", "0")

    assert (await client.delete(f"/offers/{offer['id']}")).status_code == 204
    missing = await client.get(f"/offers/{offer['id']}")
    assert missing.status_code == 404


async def test_offer_validation(client: AsyncClient) -> None:
    assert (await client.post("/offers", json={**ACME, "base": "-1"})).status_code == 400
    assert (await client.post("/offers", json={**ACME, "currency": "usd"})).status_code == 400
    assert (await client.post("/offers", json={**ACME, "extra": 1})).status_code == 400
    unknown_app = await client.post("/offers", json={**ACME, "application_id": str(uuid4())})
    assert unknown_app.status_code == 400
    assert (await client.put(f"/offers/{uuid4()}", json=ACME)).status_code == 404


async def test_criteria_scores_and_matrix(client: AsyncClient) -> None:
    first = (await client.post("/offers", json=ACME)).json()
    second = (await client.post("/offers", json={**ACME, "company": "Globex"})).json()

    criteria = await client.put(
        "/offers/criteria",
        json={"criteria": [{"name": "pay", "weight": 3}, {"name": "team", "weight": 2}]},
    )
    assert criteria.status_code == 200
    assert criteria.json() == [{"name": "pay", "weight": 3}, {"name": "team", "weight": 2}]

    scored = await client.put(
        f"/offers/{first['id']}/scores", json={"scores": {"pay": 4, "team": 5}}
    )
    assert scored.status_code == 200
    assert scored.json()["weighted_total"] == 22.0

    bad = await client.put(f"/offers/{first['id']}/scores", json={"scores": {"pay": 9}})
    assert bad.status_code == 400 and "1-5" in bad.json()["error"]["message"]
    bool_true = await client.put(f"/offers/{first['id']}/scores", json={"scores": {"pay": True}})
    assert bool_true.status_code == 400
    assert bool_true.json()["error"]["code"] == "invalid_request"
    bool_false = await client.put(f"/offers/{first['id']}/scores", json={"scores": {"pay": False}})
    assert bool_false.status_code == 400
    unknown = await client.put(f"/offers/{first['id']}/scores", json={"scores": {"vibes": 3}})
    assert unknown.status_code == 400

    matrix = (await client.get("/offers/matrix")).json()
    assert {row["offer_id"]: row["weighted_total"] for row in matrix} == {
        first["id"]: 22.0,
        second["id"]: 0.0,
    }

    # Dropping a criterion drops its score from the matrix.
    await client.put("/offers/criteria", json={"criteria": [{"name": "pay", "weight": 3}]})
    matrix = (await client.get("/offers/matrix")).json()
    row = next(r for r in matrix if r["offer_id"] == first["id"])
    assert row == {"offer_id": first["id"], "weighted_total": 12.0, "scores": {"pay": 4}}


async def test_criteria_must_be_distinct(client: AsyncClient) -> None:
    dup = await client.put(
        "/offers/criteria",
        json={"criteria": [{"name": "pay", "weight": 3}, {"name": "pay ", "weight": 1}]},
    )
    assert dup.status_code == 400
    assert (await client.get("/offers/criteria")).json() == []
