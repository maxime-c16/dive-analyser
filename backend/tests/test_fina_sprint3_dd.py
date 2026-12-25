"""The DD lookup endpoints."""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.main import app


client = TestClient(app)


def test_lookup_endpoint(test_db: Session):
    response = client.get("/api/v1/dd/lookup/101B/1m")
    assert response.status_code == 200
    data = response.json()
    assert (data["dive_code"], data["height"], data["dd_value"]) == ("101B", "1m", 1.3)


def test_the_whole_table_matches_the_lookup_and_never_guesses(test_db: Session):
    """The DD lookup's offline table: the same values as /lookup, and a dive
    the formula does not define at a height is simply absent there."""
    response = client.get("/api/v1/dd/table")
    assert response.status_code == 200
    assert "max-age" in response.headers["cache-control"]
    table = response.json()
    assert table["heights"] == ["1m", "3m", "5m", "7.5m", "10m"]
    dives = table["dives"]
    assert dives["107B"]["3m"] == 3.1 and dives["107C"]["3m"] == 2.8
    for code, height in (("5253B", "3m"), ("626C", "10m"), ("405C", "1m")):
        assert dives[code][height] == client.get(f"/api/v1/dd/lookup/{code}/{height}").json()["dd_value"]
    assert "5m" not in dives["109C"]  # 4½ somersaults are not defined from 5 m
    assert "3m" not in dives["626C"]  # armstands are platform only
    assert "101D" not in dives and "100A" not in dives
