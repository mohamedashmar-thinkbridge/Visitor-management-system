"""The audit dashboard: scoping, date windows, and the one property that matters --
the totals in the tiles agree with the rows you can page through underneath them."""

from datetime import timedelta

from app.models import FormSubmission, utcnow

from .conftest import VALID_VISITOR


async def _submit(client, template, department_id=None):
    payload = {"template_id": str(template.id), "data": VALID_VISITOR}
    if department_id:
        payload["department_id"] = department_id
    response = await client.post("/submissions", json=payload)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _today() -> str:
    return utcnow().date().isoformat()


def _window(days_back: int = 0, days_forward: int = 0) -> dict:
    today = utcnow().date()
    return {
        "date_from": (today - timedelta(days=days_back)).isoformat(),
        "date_to": (today + timedelta(days=days_forward)).isoformat(),
    }


async def test_report_scopes_to_the_admins_own_departments(desk, admin, hr, depts, seeded):
    hr_id, isms_id = str(depts["hr"].id), str(depts["isms"].id)
    for department_id in (hr_id, hr_id, isms_id):
        await _submit(desk, seeded, department_id)

    params = {"date_from": _today(), "date_to": _today()}

    everything = (await admin.get("/reports/visitors", params=params)).json()
    assert everything["total"] == 3
    assert {b["key"]: b["total"] for b in everything["departments"]} == {"HR": 2, "ISMS": 1}

    hr_only = (await hr.get("/reports/visitors", params=params)).json()
    assert hr_only["total"] == 2
    assert [b["key"] for b in hr_only["departments"]] == ["HR"]

    # An HR admin naming ISMS gets nothing, not ISMS's numbers.
    scoped = await hr.get("/reports/visitors", params={**params, "department_id": isms_id})
    assert scoped.json()["total"] == 0

    # A receptionist has no unscoped view worth reporting on -- see the module
    # docstring in routers/reports.py.
    assert (await desk.get("/reports/visitors", params=params)).status_code == 403


async def test_report_window_excludes_rows_outside_it(desk, admin, seeded):
    recent = await _submit(desk, seeded)
    old = await _submit(desk, seeded)

    # Backdate one row by three months. A "this month" window must not count it.
    stale = await FormSubmission.get(old)
    stale.created_at = utcnow() - timedelta(days=90)
    await stale.save()

    this_month = (await admin.get("/reports/visitors", params=_window(days_back=5))).json()
    assert this_month["total"] == 1
    assert this_month["granularity"] == "day"

    wider = (await admin.get("/reports/visitors", params=_window(days_back=120))).json()
    assert wider["total"] == 2
    # Past the day-bucket ceiling, so the trend rolls up to calendar months.
    assert wider["granularity"] == "month"
    assert len(wider["buckets"]) >= 4

    # The paginated log the tiles sit above is filtered identically.
    listing = await admin.get("/submissions", params={**_window(days_back=5), "page_size": 50})
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["id"] == recent


async def test_trend_buckets_cover_every_day_in_the_window(desk, admin, seeded):
    await _submit(desk, seeded)
    # Spans the site-local date whichever side of UTC midnight the test runs on.
    report = (await admin.get("/reports/visitors", params=_window(1, 1))).json()

    assert [b["total"] for b in report["buckets"]].count(1) == 1
    # Quiet days are present and zero, not missing -- a gap reads as lost data.
    assert len(report["buckets"]) == 3
    assert sum(b["total"] for b in report["buckets"]) == 1
    assert all(b["label"] for b in report["buckets"])


async def test_report_states_agree_with_the_log_filter(desk, admin, seeded):
    arrived = await _submit(desk, seeded)
    booked = await _submit(desk, seeded)
    await _submit(desk, seeded)  # left pending

    for submission_id in (arrived, booked):
        assert (
            await admin.post(f"/submissions/{submission_id}/approve", json={})
        ).status_code == 200
    assert (await desk.post(f"/submissions/{arrived}/check-in")).status_code == 200

    params = _window(1, 1)
    report = (await admin.get("/reports/visitors", params=params)).json()

    assert report["total"] == 3
    assert report["by_status"] == {"approved": 2, "pending": 1}
    assert report["by_state"] == {"on_site": 1, "not_checked_in": 1, "not_approved": 1}
    assert report["arrived"] == 1
    assert report["by_source"] == {"staff": 3}

    # Nobody has been checked out, so there is no stay to average yet.
    assert report["avg_minutes_on_site"] is None

    # Every state the report counts must return exactly that many rows from the log,
    # or a stat tile is a number you cannot click through to.
    for state, expected in report["by_state"].items():
        page = await admin.get("/submissions", params={**params, "visit_state": state})
        assert page.json()["total"] == expected, state
        assert all(row["visit_state"] == state for row in page.json()["items"]), state


async def test_no_show_is_an_approved_visit_whose_slot_has_passed(desk, admin, seeded):
    submission_id = await _submit(desk, seeded)
    assert (await admin.post(f"/submissions/{submission_id}/approve", json={})).status_code == 200

    submission = await FormSubmission.get(submission_id)
    submission.scheduled_at = utcnow() + timedelta(days=1)
    await submission.save()
    params = _window(1, 2)
    assert (await admin.get("/reports/visitors", params=params)).json()["no_show"] == 0

    # Same record, slot now in the past: nobody came.
    submission.scheduled_at = utcnow() - timedelta(hours=2)
    await submission.save()
    report = (await admin.get("/reports/visitors", params=params)).json()
    assert report["no_show"] == 1

    listed = await admin.get("/submissions", params={**params, "visit_state": "no_show"})
    assert listed.json()["total"] == 1


async def test_report_rejects_a_backwards_or_oversized_range(admin):
    backwards = await admin.get("/reports/visitors", params=_window(days_back=-1))
    assert backwards.status_code == 400

    huge = await admin.get("/reports/visitors", params=_window(days_back=400))
    assert huge.status_code == 400


async def test_unknown_filters_are_refused_not_ignored(admin):
    """A mistyped filter used to fall through to no filter at all, so the answer was
    every row in the window wearing a label that said otherwise."""
    for params in (
        {**_window(1, 1), "visit_state": "on_sight"},
        {**_window(1, 1), "date_field": "reviewed_at"},
        {**_window(1, 1), "source": "walk-in"},
    ):
        assert (await admin.get("/reports/visitors", params=params)).status_code == 422, params
        assert (await admin.get("/submissions", params=params)).status_code == 422, params


async def test_log_pagination_is_stable_and_sortable(desk, admin, seeded):
    for index in range(5):
        await desk.post(
            "/submissions",
            json={
                "template_id": str(seeded.id),
                "data": {**VALID_VISITOR, "visit_date": f"2026-09-0{index + 1}"},
            },
        )

    first = (await admin.get("/submissions", params={"page_size": 2, "page": 1})).json()
    second = (await admin.get("/submissions", params={"page_size": 2, "page": 2})).json()
    third = (await admin.get("/submissions", params={"page_size": 2, "page": 3})).json()

    assert first["total"] == second["total"] == 5
    assert [len(p["items"]) for p in (first, second, third)] == [2, 2, 1]
    # No row appears twice and none is skipped.
    seen = [row["id"] for page in (first, second, third) for row in page["items"]]
    assert len(set(seen)) == 5

    by_visit_date = await admin.get("/submissions", params={"sort": "+scheduled_at"})
    scheduled = [row["scheduled_at"] for row in by_visit_date.json()["items"]]
    assert scheduled == sorted(scheduled)

    # Only the two sortable columns, so `sort` cannot become an arbitrary field probe.
    assert (await admin.get("/submissions", params={"sort": "-data.email"})).status_code == 422
