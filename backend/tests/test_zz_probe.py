"""TEMPORARY review probe -- delete after running."""

import pytest

pytestmark = pytest.mark.anyio


async def test_probe_can_office_admin_be_unset(admin, public):
    users = (await admin.get("/users")).json()
    office_admin_id = next(u["id"] for u in users if u["email"] == "admin@example.com")
    set_it = await admin.patch(
        "/notifications/settings", json={"office_admin_user_id": office_admin_id}
    )
    print("\n=== after set:", set_it.json()["office_admin_user_id"])
    print("=== portal offers:", (await public.get("/public/portal-options")).json())

    clear = await admin.patch("/notifications/settings", json={"office_admin_user_id": None})
    print("=== PATCH null status:", clear.status_code)
    print("=== after clear:", clear.json()["office_admin_user_id"])
    read_back = await admin.get("/notifications/settings")
    print("=== read back:", read_back.json()["office_admin_user_id"])
    print("=== portal still offers:", (await public.get("/public/portal-options")).json())

    off = await admin.patch("/notifications/settings", json={"teams_enabled": False})
    print("=== teams_enabled after PATCH false:", off.json()["teams_enabled"])
    off2 = await admin.patch("/notifications/settings", json={"notify_visitor_on_request": False})
    print("=== notify_visitor_on_request after PATCH false:", off2.json()["notify_visitor_on_request"])
    empty = await admin.patch("/notifications/settings", json={"allowed_host_email_domains": []})
    print("=== domains after PATCH []:", empty.json()["allowed_host_email_domains"])
