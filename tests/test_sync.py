"""Run with:  python -m pytest -q

Uses an in-memory fake CRM, so the tests never touch the real one.
"""
import copy

import pytest

from bellhaven_sync import apply as applier, db, matcher, normalize as norm, pipeline

BH = "P_BELL"


def acct(account_id, name, street, city, state, zip_, parent=BH, parent_name="Bellhaven Senior Living (Parent Account)",
         care="Assisted Living", status="Active", rev=0, ar=0, phone=""):
    return {"account_id": account_id, "name": name, "parent_id": parent, "parent_name": parent_name,
            "billing_street": street, "billing_city": city, "billing_state": state, "billing_zip": zip_,
            "care_type": care, "status": status, "phone": phone, "lifetime_revenue": rev, "outstanding_ar": ar,
            "chow_current_account": "", "duplicate_of_account": "", "note": ""}


def loc(slug, name, street, city, state, zip_, care=("Assisted Living",), admin="", phone=""):
    return {"slug": slug, "url": f"https://site/communities/{slug}", "name": name, "street": street, "city": city,
            "state": state, "zip": zip_, "care_offerings": list(care), "administrator": admin, "phone": phone}


PARENTS = [
    acct(BH, "Bellhaven Senior Living (Parent Account)", "", "", "", "", parent="", parent_name=""),
    acct("P_CEDAR", "Cedar Trail Communities (Parent Account)", "", "", "", "", parent="", parent_name=""),
]
CEDAR = dict(parent="P_CEDAR", parent_name="Cedar Trail Communities (Parent Account)")


class FakeCRM:
    def __init__(self, accounts, contacts=()):
        self.accounts = {a["account_id"]: copy.deepcopy(a) for a in accounts}
        self.contacts = {c["contact_id"]: dict(c) for c in contacts}
        self.writes = 0
        self._n = 0

    def list_accounts(self):
        return [copy.deepcopy(a) for a in self.accounts.values()]

    def list_contacts(self):
        return [dict(c) for c in self.contacts.values()]

    def get_account(self, account_id):
        return copy.deepcopy(self.accounts[account_id])

    def create_account(self, fields):
        self._n += 1
        new_id = f"NEW{self._n}"
        parent = self.accounts.get(fields.get("parent_id"), {})
        self.accounts[new_id] = {**acct(new_id, "", "", "", "", ""), **fields, "parent_name": parent.get("name", "")}
        self.writes += 1
        return {"account_id": new_id}

    def update_account(self, account_id, fields):
        self.accounts[account_id].update(fields)
        if "parent_id" in fields:
            self.accounts[account_id]["parent_name"] = self.accounts[fields["parent_id"]]["name"]
        self.writes += 1

    def update_contact(self, contact_id, fields):
        self.contacts[contact_id].update(fields)
        self.writes += 1


# Normalisation

def test_street_normalisation():
    assert norm.street("1250 Northwest Franklin Street") == norm.street("1250 NW Franklin St")
    assert norm.street("3313 Wilmington Pk") == norm.street("3313 Wilmington Pike")
    assert norm.street("199 Barks Road West") == norm.street("199 Barks Rd W")


def test_care_type_mapping():
    assert norm.care_types(["Short-Term Rehabilitation & Nursing"]) == "Skilled Nursing"
    assert norm.care_types(["Assisted Living", "Memory Support"]) == "Assisted Living; Memory Care"


# Matching and the CHOW SOP

def kinds(proposals):
    return sorted(p["kind"] for p in proposals)


def test_wrong_parent_with_billing_hold_is_chow_split():
    a = acct("A1", "Bellhaven of Tiffin", "45 St Lawrence Dr", "Tiffin", "OH", "44883", rev=84000, ar=12400, **CEDAR)
    props, _ = matcher.build([loc("t", "Bellhaven of Tiffin", "45 St Lawrence Dr", "Tiffin", "OH", "44883")],
                             PARENTS + [a], [])
    assert kinds(props) == ["chow_split"]
    steps = props[0]["steps"]
    assert steps[0]["op"] == "create" and steps[0]["fields"]["parent_id"] == BH
    # The old account only gets the CHOW pointer. Parent, name and status are untouched.
    assert steps[1]["fields"] == {"chow_current_account": "$new"}


@pytest.mark.parametrize("rev,ar", [(0, 0), (50000, 0), (0, 500)])
def test_wrong_parent_without_hold_is_reparented(rev, ar):
    a = acct("A1", "Cedar Trail of Zanesville", "2680 Maple Avenue", "Zanesville", "OH", "43701", rev=rev, ar=ar, **CEDAR)
    props, _ = matcher.build([loc("z", "Bellhaven of Zanesville", "2680 Maple Ave", "Zanesville", "OH", "43701")],
                             PARENTS + [a], [])
    assert kinds(props) == ["reparent", "update_fields"]


def test_duplicates_keep_bellhaven_account():
    keep = acct("K", "Bellhaven of Port Clinton", "1420 Harbor Point Dr", "Port Clinton", "OH", "43452")
    dup = acct("D", "Harborview of Port Clinton", "1420 Harbor Point Drive", "Port Clinton", "OH", "43452", **CEDAR)
    props, _ = matcher.build([loc("p", "Bellhaven of Port Clinton", "1420 Harbor Point Dr", "Port Clinton", "OH", "43452")],
                             PARENTS + [keep, dup], [])
    assert kinds(props) == ["duplicate"]
    assert props[0]["steps"][0]["fields"] == {"status": "Inactive", "duplicate_of_account": "K"}


def test_same_name_other_city_is_not_matched():
    other = acct("X", "Amberly Manor", "918 S Nevada Ave", "Colorado Springs", "CO", "80903", **CEDAR)
    props, summary = matcher.build([loc("a", "Amberly Manor", "4390 Darrow Rd", "Hudson", "OH", "44236")],
                                   PARENTS + [other], [])
    assert kinds(props) == ["create"]
    assert props[0]["evidence"]["near_misses"][0]["account_id"] == "X"


def test_po_box_matches_by_name_and_fixes_street():
    a = acct("A", "Bellhaven of Ashtabula", "PO Box 517", "Ashtabula", "OH", "44004")
    props, _ = matcher.build([loc("x", "Bellhaven of Ashtabula", "3156 W Prospect Rd", "Ashtabula", "OH", "44004")],
                             PARENTS + [a], [])
    assert props[0]["steps"][0]["fields"] == {"billing_street": "3156 W Prospect Rd"}


def test_not_on_website():
    gone = acct("G", "Bellhaven of Coldwater", "90 N Michigan Ave", "Coldwater", "MI", "49036")
    props, _ = matcher.build([], PARENTS + [gone], [])
    assert props[0]["kind"] == "not_on_website" and props[0]["steps"][0]["fields"] == {"status": "Inactive"}


# End to end: approve, then re-run proposes nothing already decided

def test_rerun_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "_save_snapshot", lambda *a: None)
    crm = FakeCRM(PARENTS + [
        acct("A1", "Bellhaven of Tiffin", "45 St Lawrence Dr", "Tiffin", "OH", "44883", rev=84000, ar=12400, **CEDAR),
        acct("A2", "Old Name", "1 Main St", "Lima", "OH", "45801"),
        acct("A3", "Bellhaven of Coldwater", "90 N Michigan Ave", "Coldwater", "MI", "49036"),
    ])
    locations = [loc("t", "Bellhaven of Tiffin", "45 St Lawrence Dr", "Tiffin", "OH", "44883"),
                 loc("l", "Bellhaven of Lima", "1 Main Street", "Lima", "OH", "45801"),
                 loc("n", "Bellhaven of Batavia", "2000 Hospital Dr", "Batavia", "OH", "45103")]
    dbfile = tmp_path / "t.db"

    first = pipeline.run(db_path=dbfile, crm=crm, locations=locations)
    assert first["new"] == 4 and crm.writes == 0  # proposing never writes

    with db.connect(dbfile) as conn:
        pending = db.list_proposals(conn, "pending")
        for p in pending:
            if p["kind"] == "not_on_website":
                db.record_decision(conn, p["id"], "rejected", "test")
            else:
                applier.apply_steps(p["steps"], crm=crm)
                db.record_decision(conn, p["id"], "applied", "test")

    assert crm.accounts["A1"]["parent_id"] == "P_CEDAR"            # CHOW: old parent untouched
    new_tiffin = crm.accounts["A1"]["chow_current_account"]
    assert crm.accounts[new_tiffin]["parent_id"] == BH

    second = pipeline.run(db_path=dbfile, crm=crm, locations=locations)
    assert second["new"] == 0  # nothing re-proposed: applied ones are fixed, the rejected one stays rejected


def test_stale_proposal_writes_nothing():
    crm = FakeCRM(PARENTS + [acct("A", "Old", "1 Main St", "Lima", "OH", "45801")])
    steps = [{"op": "update", "account_id": "A", "fields": {"name": "New"}, "before": {"name": "Something else"}}]
    with pytest.raises(applier.StaleProposal):
        applier.apply_steps(steps, crm=crm)
    assert crm.writes == 0
