"""Read-only alerts for the phone page. Showing one never sends, spends or changes a plan."""

from __future__ import annotations


def alerts(app) -> list[dict]:
    app.coach.review()
    items: list[dict] = []
    brief = app.briefer.today()
    if brief:
        items.append({
            "id": f"brief:{brief['day']}",
            "kind": "brief",
            "title": "Morning brief",
            "body": brief["greeting"],
            "url": "/#brief",
        })
    for approval in app.gate.pending():
        items.append({
            "id": f"approval:{approval['id']}",
            "kind": "approval",
            "title": "Approval waiting",
            "body": f"{approval['label']}: {approval['summary']}",
            "url": "/#approvals",
        })
    for item in app.store.attention():
        items.append({
            "id": f"attention:{item['id']}",
            "kind": "attention",
            "title": "Needs your attention",
            "body": item["title"],
            "url": "/#tasks",
        })
    for item in app.store.signoffs():
        items.append({
            "id": f"signoff:{item['id']}",
            "kind": "attention",
            "title": "Finished work awaiting sign-off",
            "body": item["title"],
            "url": "/#tasks",
        })
    return items
