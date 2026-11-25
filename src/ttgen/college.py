"""The college's lists of teachers and rooms, and checking a setup against them.

Departments share teachers and rooms, and the only way the site knows that
"SUGANTHI S D" in AMCS and "Dr. Suganthi S.D." in CSE are one person is that
both setups give her the same id.  A typed name that comes out as a different
id silently makes two people of one -- and then nothing stops her being
timetabled in both departments at once.  So the college keeps one list, and
every setup is checked against it: an id the college does not know, or a name
that matches someone on the list under another id, is pointed out before
generating.
"""

from __future__ import annotations

import re
from typing import Any

from .data import Instance

_TITLES = {"dr", "mr", "mrs", "ms", "prof", "professor", "miss", "sir"}


def name_key(name: str) -> str:
    """A spelling-insensitive key: case, dots, titles and word order ignored.

    "Dr. Suganthi S.D.", "SUGANTHI S D" and "S D Suganthi" all give one key.
    """
    words = [w for w in re.findall(r"[a-z0-9]+", str(name).casefold()) if w not in _TITLES]
    has_long = any(len(w) > 3 for w in words)
    letters: list[str] = []
    for w in words:
        # "SD" next to a full name is two initials, the same as "S D"
        letters.extend(w if has_long and len(w) == 2 and w.isalpha() else [w])
    return " ".join(sorted(letters))


def _id_key(ident: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(ident).casefold())


def check(inst: Instance, staff: list[dict[str, Any]],
          rooms: list[dict[str, Any]]) -> dict[str, Any]:
    """How the setup's teachers and rooms line up with the college's lists.

    Returns ``warnings`` (sentences) and the ids not on the lists.  Nothing is
    reported while the college has no list yet.
    """
    out: dict[str, Any] = {"warnings": [], "unknown_staff": [], "unknown_rooms": [],
                           "listed": bool(staff or rooms)}
    if staff:
        by_id = {s["id"].casefold(): s for s in staff}
        by_name: dict[str, list[dict[str, Any]]] = {}
        for s in staff:
            by_name.setdefault(name_key(s["name"]), []).append(s)
        for sid, member in inst.staff.items():
            known = by_id.get(sid.casefold())
            if known:
                if not known["active"]:
                    out["warnings"].append(
                        f"{member.name} ({sid}) is marked as no longer on the college list")
                continue
            out["unknown_staff"].append(sid)
            twins = [s for s in by_name.get(name_key(member.name), []) if s["id"] != sid]
            if twins:
                t = twins[0]
                out["warnings"].append(
                    f"teacher {member.name} ({sid}) looks like {t['name']} ({t['id']}) on the "
                    f"college list -- use {t['id']} so their periods in other departments are "
                    f"kept clear")
            else:
                out["warnings"].append(
                    f"teacher {member.name} ({sid}) is not on the college list -- if they also "
                    f"teach elsewhere, ask for them to be added so clashes are caught")
    if rooms:
        by_id = {r["id"].casefold(): r for r in rooms}
        by_key: dict[str, list[dict[str, Any]]] = {}
        for r in rooms:
            by_key.setdefault(_id_key(r["id"]), []).append(r)
        for rid in inst.rooms:
            if rid.casefold() in by_id:
                continue
            out["unknown_rooms"].append(rid)
            twins = [r for r in by_key.get(_id_key(rid), []) if r["id"] != rid]
            if twins:
                out["warnings"].append(
                    f"room {rid} looks like {twins[0]['id']} on the college list -- use "
                    f"{twins[0]['id']} so other departments' bookings of it are seen")
            else:
                out["warnings"].append(f"room {rid} is not on the college list")
    return out
