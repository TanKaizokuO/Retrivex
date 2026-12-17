"""Project CRUD, ownership and pagination. covers: F-PRJ-01, X-AUTH-01"""

import uuid

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

P = "/api/v1/projects"


async def test_create_and_read_project(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    created = await client.post(P, json={"name": "X", "description": "d"}, headers=h)
    assert created.status_code == 201
    body = created.json()
    assert body["status"] == "active"
    assert body["total_files"] == body["total_chunks"] == 0
    assert body["dominant_doc_type"] is None
    assert body["created_at"].endswith(("Z", "+00:00"))

    detail = await client.get(f"{P}/{body['id']}", headers=h)
    assert detail.status_code == 200
    assert detail.json()["files"] == []
    assert detail.json()["name"] == "X"


async def test_name_validation(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    assert (await client.post(P, json={"name": "n" * 255}, headers=h)).status_code == 201
    assert (await client.post(P, json={"name": "n" * 256}, headers=h)).status_code == 422
    assert (await client.post(P, json={"name": ""}, headers=h)).status_code == 422
    assert (await client.post(P, json={}, headers=h)).status_code == 422
    assert (await client.post(P, json={"name": "x", "owner_id": "z"}, headers=h)).status_code == 422


async def test_update_project(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    pid = (await client.post(P, json={"name": "old"}, headers=h)).json()["id"]
    before = (await client.get(f"{P}/{pid}", headers=h)).json()
    resp = await client.patch(f"{P}/{pid}", json={"name": "new", "status": "archived"}, headers=h)
    assert resp.status_code == 200
    assert resp.json()["name"] == "new" and resp.json()["status"] == "archived"
    assert resp.json()["updated_at"] > before["updated_at"]

    bad = await client.patch(f"{P}/{pid}", json={"status": "paused"}, headers=h)
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "BAD_REQUEST"
    assert (await client.get(f"{P}/{pid}", headers=h)).json()["status"] == "archived"
    assert (await client.patch(f"{P}/{pid}", json={"name": None}, headers=h)).status_code == 400
    cleared = await client.patch(f"{P}/{pid}", json={"description": None}, headers=h)
    assert cleared.status_code == 200 and cleared.json()["description"] is None


async def test_other_users_projects_are_404(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    alice = await signup("alice@example.com")
    bob = await signup("bob@example.com")
    pid = (await client.post(P, json={"name": "secret"}, headers=alice)).json()["id"]

    for method, kwargs in (("GET", {}), ("PATCH", {"json": {"name": "hacked"}}), ("DELETE", {})):
        resp = await client.request(method, f"{P}/{pid}", headers=bob, **kwargs)
        assert resp.status_code == 404, method
        err = resp.json()["error"]
        assert err["code"] == "NOT_FOUND"
        assert err["details"] == {"resource": "project", "id": pid}
    listing = (await client.get(P, headers=bob)).json()
    assert listing["total"] == 0 and listing["items"] == []
    # the owner still has it untouched
    mine = await client.get(f"{P}/{pid}", headers=alice)
    assert mine.status_code == 200 and mine.json()["name"] == "secret"
    # same shape as a genuinely unknown id
    unknown = await client.get(f"{P}/{uuid.uuid4()}", headers=bob)
    assert unknown.status_code == 404


async def test_malformed_uuid_is_422_and_unauthenticated_is_401(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
) -> None:
    h = await signup()
    assert (await client.get(f"{P}/not-a-uuid", headers=h)).status_code == 422
    pid = (await client.post(P, json={"name": "x"}, headers=h)).json()["id"]
    assert (await client.post(P, json={"name": "x"})).status_code == 401
    assert (await client.get(f"{P}/{pid}")).status_code == 401
    assert (await client.patch(f"{P}/{pid}", json={"name": "y"})).status_code == 401
    assert (await client.delete(f"{P}/{pid}")).status_code == 401


async def test_list_pagination_order_and_status_filter(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
) -> None:
    h = await signup()
    ids = []
    for i in range(5):
        ids.append((await client.post(P, json={"name": f"p{i}"}, headers=h)).json()["id"])
    await client.patch(f"{P}/{ids[1]}", json={"status": "archived"}, headers=h)
    await client.patch(f"{P}/{ids[0]}", json={"description": "touched"}, headers=h)

    page1 = (await client.get(P, params={"per_page": 2}, headers=h)).json()
    assert (page1["total"], page1["page"], page1["per_page"]) == (5, 1, 2)
    # newest first by updated_at: p0 was updated last, then p1, then p4
    assert [p["name"] for p in page1["items"]] == ["p0", "p1"]
    page2 = (await client.get(P, params={"per_page": 2, "page": 2}, headers=h)).json()
    assert [p["name"] for p in page2["items"]] == ["p4", "p3"]
    page3 = (await client.get(P, params={"per_page": 2, "page": 3}, headers=h)).json()
    assert [p["name"] for p in page3["items"]] == ["p2"]
    past = (await client.get(P, params={"per_page": 2, "page": 9}, headers=h)).json()
    assert past["items"] == [] and past["total"] == 5

    archived = (await client.get(P, params={"status": "archived"}, headers=h)).json()
    assert archived["total"] == 1 and archived["items"][0]["name"] == "p1"
    active = (await client.get(P, params={"status": "active"}, headers=h)).json()
    assert active["total"] == 4


async def test_invalid_list_parameters_are_422(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    for params in (
        {"status": "paused"},
        {"status": ""},
        {"page": 0},
        {"per_page": 0},
        {"per_page": 101},
        {"page": "x"},
    ):
        resp = await client.get(P, params=params, headers=h)
        assert resp.status_code == 422, params
        assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_delete_project(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    pid = (await client.post(P, json={"name": "gone"}, headers=h)).json()["id"]
    resp = await client.delete(f"{P}/{pid}", headers=h)
    assert resp.status_code == 200 and resp.json()["message"]
    assert (await client.get(f"{P}/{pid}", headers=h)).status_code == 404
    assert (await client.delete(f"{P}/{pid}", headers=h)).status_code == 404


async def test_deleting_a_user_cascades_to_projects(
    client: httpx.AsyncClient,
    signup,
    database_url: str,  # type: ignore[no-untyped-def]
) -> None:
    h = await signup()
    await client.post(P, json={"name": "x"}, headers=h)
    engine = create_async_engine(database_url)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM users"))
        left = (await conn.execute(text("SELECT count(*) FROM projects"))).scalar_one()
    await engine.dispose()
    assert left == 0
