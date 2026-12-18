"""Link website locations to CRM accounts, classify them, and turn every difference into a
reviewable proposal.

Nothing in this file talks to the network or writes anything. It takes plain data in
(locations, accounts, contacts) and returns proposals, which makes it easy to test and tweak.

Classification of each website location:
  confident_match  one CRM account, already correct -> no proposal
  needs_fix        matched, but name/address/care type/parent is wrong, or duplicates exist
  new              no CRM account -> propose creating one
And for CRM accounts under the Bellhaven parent that the website no longer lists:
  not_on_website   -> Inactive / Needs Review, or a CHOW link if another operator now has it

Proposal kinds (each becomes one card in the review app):
  update_fields    fix name / street / city / state / zip / care_type / status
  reparent         move the account under Bellhaven (no billing hold)
  chow_split       billing hold: keep old account untouched, create a new one, link them
  create           brand-new account for a website location
  duplicate        mark an extra copy Inactive and point it at the survivor
  not_on_website   account under Bellhaven that is no longer on the website
  chow_out         account under Bellhaven now run by another operator, with a billing hold
"""
import hashlib
import json
from collections import defaultdict

from . import config, normalize as norm

ADDRESS_FIELDS = ("billing_street", "billing_city", "billing_state", "billing_zip")


# Small helpers

def has_billing_hold(acct):
    """The SOP: revenue history AND money still owed -> billing must keep the old account."""
    return (acct.get("lifetime_revenue") or 0) > 0 and (acct.get("outstanding_ar") or 0) > 0


def billing_evidence(acct):
    hold = has_billing_hold(acct)
    return {
        "lifetime_revenue": acct.get("lifetime_revenue") or 0,
        "outstanding_ar": acct.get("outstanding_ar") or 0,
        "billing_hold": hold,
        "rule": ("Revenue history AND outstanding AR > 0, so per the SOP the old account is left as is "
                 "and linked to a new one with chow_current_account.")
                if hold else
                ("No billing hold (needs revenue history AND outstanding AR > 0), so the existing "
                 "account can be changed directly."),
    }


def contact_labels(acct, contacts_by_acct):
    return [f"{c['name']} ({c['title']})" for c in contacts_by_acct.get(acct["account_id"], [])]


def crm_snapshot(acct):
    keys = ("account_id", "name", "parent_id", "parent_name", "status", "care_type", "phone",
            *ADDRESS_FIELDS, "lifetime_revenue", "outstanding_ar", "chow_current_account",
            "duplicate_of_account", "note")
    return {k: acct.get(k, "") for k in keys}


def desired_fields(loc):
    """What a CRM account for this website location should look like."""
    return {
        "name": loc["name"],
        "billing_street": loc["street"],
        "billing_city": loc["city"],
        "billing_state": loc["state"],
        "billing_zip": loc["zip"],
        "care_type": norm.care_types(loc["care_offerings"]),
    }


def fingerprint(kind, key, steps):
    """Stable id for 'this exact change'. Notes and 'before' values are left out so that the
    same change proposed on another day gets the same fingerprint."""
    core = [{k: v for k, v in s.items() if k not in ("before", "note_append")} for s in steps]
    raw = json.dumps([kind, key, core], sort_keys=True)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def make_proposal(kind, title, key, steps, evidence, account_id=None, location_slug=None, confidence="high"):
    return {
        "fingerprint": fingerprint(kind, key, steps),
        "kind": kind,
        "title": title,
        "account_id": account_id,
        "location_slug": location_slug,
        "confidence": confidence,
        "steps": steps,
        "evidence": evidence,
    }


# Matching

def is_parent_account(acct, parent_ids):
    return acct["account_id"] in parent_ids or acct["name"].endswith("(Parent Account)")


def is_retired(acct):
    """Accounts that earlier decisions already closed out. They are never matched again."""
    return bool(acct.get("duplicate_of_account") or acct.get("chow_current_account"))


def match_reasons(loc, acct, contacts_by_acct):
    reasons = []
    if norm.address_key(loc["street"], loc["city"], loc["state"]) == norm.address_key(
            acct["billing_street"], acct["billing_city"], acct["billing_state"]):
        same = loc["street"] == acct["billing_street"]
        reasons.append(f"Street address matches{'' if same else ' after normalising'}: "
                       f"website '{loc['street']}' / CRM '{acct['billing_street']}'")
    sim = norm.name_similarity(loc["name"], acct["name"])
    reasons.append(f"Name similarity {sim:.0%}: website '{loc['name']}' / CRM '{acct['name']}'")
    if loc.get("phone") and norm.phone_digits(loc["phone"]) == norm.phone_digits(acct.get("phone")):
        reasons.append(f"Phone matches: {loc['phone']}")
    admin = (loc.get("administrator") or "").strip().lower()
    for c in contacts_by_acct.get(acct["account_id"], []):
        if admin and c["name"].strip().lower() == admin:
            reasons.append(f"Website administrator {loc['administrator']} is a contact on this account ({c['title']})")
    return reasons


def find_candidates(loc, facilities):
    """Accounts that are the same physical facility as this website location."""
    key = norm.address_key(loc["street"], loc["city"], loc["state"])
    by_address = [a for a in facilities
                  if norm.address_key(a["billing_street"], a["billing_city"], a["billing_state"]) == key]
    if by_address:
        return by_address, "address"

    # Fallback: street differs (e.g. the CRM holds a PO Box), but same city and near-identical name.
    same_city = [a for a in facilities
                 if norm.address_key("", a["billing_city"], a["billing_state"])[1:] == key[1:]]
    by_name = [a for a in same_city
               if norm.name_similarity(loc["name"], a["name"]) >= config.NAME_MATCH_THRESHOLD]
    return by_name, ("name" if by_name else None)


def near_misses(loc, facilities):
    """Accounts that look similar but were deliberately NOT matched. Shown as evidence."""
    out = []
    loc_city = norm.address_key("", loc["city"], loc["state"])[1:]
    for a in facilities:
        sim = norm.name_similarity(loc["name"], a["name"])
        same_city = norm.address_key("", a["billing_city"], a["billing_state"])[1:] == loc_city
        if (same_city and sim >= config.NEAR_MISS_THRESHOLD) or sim >= config.NAME_MATCH_THRESHOLD:
            why = ("same city, similar name, but a different street address" if same_city
                   else "similar name, but a different city/state")
            out.append({"account_id": a["account_id"], "name": a["name"],
                        "address": f"{a['billing_street']}, {a['billing_city']}, {a['billing_state']} {a['billing_zip']}",
                        "parent_name": a["parent_name"], "similarity": round(sim, 2), "why_not": why})
    return out


def survivor_rank(acct, loc, bellhaven_id, contacts_by_acct):
    """Higher sorts first. Decides which duplicate account to keep."""
    admin = (loc.get("administrator") or "").strip().lower()
    contacts = contacts_by_acct.get(acct["account_id"], [])
    return (
        acct["status"] == "Active",
        acct["parent_id"] == bellhaven_id,
        any(c["name"].strip().lower() == admin for c in contacts),
        norm.phone_digits(acct.get("phone")) == norm.phone_digits(loc.get("phone")),
        len(contacts),
        (acct.get("lifetime_revenue") or 0) > 0,
        acct.get("parent_name") in config.ACQUIRED_PARENT_NAMES,
        acct["billing_street"] == loc["street"],
        acct["account_id"],  # final deterministic tie-break
    )


# Proposal builders

def field_changes(loc, acct):
    want, changes = desired_fields(loc), {}
    if acct["name"] != want["name"]:
        changes["name"] = want["name"]
    if norm.street(acct["billing_street"]) != norm.street(want["billing_street"]) or norm.is_po_box(acct["billing_street"]):
        changes["billing_street"] = want["billing_street"]
    if norm.address_key("", acct["billing_city"], "")[1] != norm.address_key("", want["billing_city"], "")[1]:
        changes["billing_city"] = want["billing_city"]
    if acct["billing_state"].strip().upper() != want["billing_state"]:
        changes["billing_state"] = want["billing_state"]
    if norm.zip5(acct["billing_zip"]) != want["billing_zip"]:
        changes["billing_zip"] = want["billing_zip"]
    if want["care_type"] and not norm.same_care_types(acct["care_type"], want["care_type"]):
        changes["care_type"] = want["care_type"]
    if acct["status"] != "Active":
        changes["status"] = "Active"
    return changes


def build(locations, accounts, contacts):
    """Main entry point. Returns (proposals, summary)."""
    parent_ids = {a["parent_id"] for a in accounts if a.get("parent_id")}
    bellhaven = next(a for a in accounts if a["name"] == config.BELLHAVEN_PARENT_NAME)
    bh_id = bellhaven["account_id"]

    contacts_by_acct = defaultdict(list)
    for c in contacts:
        if c.get("is_active", True):
            contacts_by_acct[c["account_id"]].append(c)

    facilities = [a for a in accounts if not is_parent_account(a, parent_ids) and not is_retired(a)]
    proposals, summary = [], {"locations": [], "not_on_website": []}
    claimed = {}

    for loc in locations:
        candidates, how = find_candidates(loc, facilities)
        entry = {"slug": loc["slug"], "name": loc["name"], "url": loc["url"],
                 "city": loc["city"], "state": loc["state"], "accounts": [a["account_id"] for a in candidates]}

        if not candidates:
            entry["classification"] = "new"
            summary["locations"].append(entry)
            proposals.append(propose_create(loc, bh_id, near_misses(loc, facilities)))
            continue

        candidates.sort(key=lambda a: survivor_rank(a, loc, bh_id, contacts_by_acct), reverse=True)
        keep, extras = candidates[0], candidates[1:]
        for a in candidates:
            if a["account_id"] in claimed:
                entry.setdefault("warnings", []).append(
                    f"{a['account_id']} also matched {claimed[a['account_id']]}; check by hand")
            claimed[a["account_id"]] = loc["slug"]

        reasons = match_reasons(loc, keep, contacts_by_acct)
        if how == "name":
            reasons.insert(0, "Matched on name within the same city, because the CRM street address does not match the website")
        base_evidence = {"website": loc, "crm": crm_snapshot(keep), "match_reasons": reasons,
                         "billing": billing_evidence(keep), "contacts": contact_labels(keep, contacts_by_acct)}

        loc_props = []
        if keep["parent_id"] != bh_id:
            if has_billing_hold(keep):
                loc_props.append(propose_chow_split(loc, keep, bh_id, base_evidence))
            else:
                loc_props.append(propose_reparent(loc, keep, bellhaven, base_evidence))
        if not (keep["parent_id"] != bh_id and has_billing_hold(keep)):
            changes = field_changes(loc, keep)
            if changes:
                loc_props.append(propose_update(loc, keep, changes, base_evidence,
                                                confidence="medium" if how == "name" else "high"))
        for dup in extras:
            loc_props.append(propose_duplicate(loc, dup, keep, contacts_by_acct, match_reasons(loc, dup, contacts_by_acct)))

        entry["classification"] = "needs_fix" if loc_props else "confident_match"
        entry["kept_account"] = keep["account_id"]
        summary["locations"].append(entry)
        proposals += loc_props

    # CRM accounts under Bellhaven that the website no longer lists.
    for acct in facilities:
        if acct["parent_id"] != bh_id or acct["account_id"] in claimed:
            continue
        if acct["status"] == "Inactive":
            continue  # already closed out
        key = norm.address_key(acct["billing_street"], acct["billing_city"], acct["billing_state"])
        counterpart = next((a for a in facilities if a["account_id"] != acct["account_id"]
                            and a["parent_id"] not in ("", bh_id) and a["account_id"] not in claimed
                            and norm.address_key(a["billing_street"], a["billing_city"], a["billing_state"]) == key), None)
        summary["not_on_website"].append({"account_id": acct["account_id"], "name": acct["name"],
                                          "counterpart": counterpart["account_id"] if counterpart else None})
        proposals.append(propose_not_on_website(acct, counterpart, contacts_by_acct))

    return proposals, summary


def propose_update(loc, acct, changes, evidence, confidence="high"):
    before = {k: acct.get(k, "") for k in changes}
    pretty = ", ".join(changes)
    return make_proposal(
        "update_fields", f"Update {pretty} on '{acct['name']}' to match the website",
        acct["account_id"],
        [{"op": "update", "account_id": acct["account_id"], "fields": changes, "before": before}],
        evidence, account_id=acct["account_id"], location_slug=loc["slug"], confidence=confidence)


def propose_reparent(loc, acct, bellhaven, evidence):
    note = (f"Moved from '{acct['parent_name'] or 'no parent'}' to Bellhaven: listed on the Bellhaven website "
            f"({loc['url']}). No billing hold.")
    return make_proposal(
        "reparent", f"Move '{acct['name']}' under Bellhaven (currently: {acct['parent_name'] or 'no parent'})",
        acct["account_id"],
        [{"op": "update", "account_id": acct["account_id"], "fields": {"parent_id": bellhaven["account_id"]},
          "before": {"parent_id": acct["parent_id"]}, "note_append": note}],
        evidence, account_id=acct["account_id"], location_slug=loc["slug"])


def propose_chow_split(loc, acct, bh_id, evidence):
    fields = {**desired_fields(loc), "parent_id": bh_id, "status": "Active",
              "phone": loc.get("phone", "") or acct.get("phone", ""),
              "note": f"{config.NOTE_PREFIX} Created for change of ownership. Previous account "
                      f"{acct['account_id']} ('{acct['name']}', {acct['parent_name']}) kept for billing. Source: {loc['url']}"}
    return make_proposal(
        "chow_split",
        f"CHOW: create a new Bellhaven account for '{loc['name']}' and link the old {acct['parent_name']} account to it",
        acct["account_id"],
        [{"op": "create", "ref": "new", "fields": fields},
         {"op": "update", "account_id": acct["account_id"], "fields": {"chow_current_account": "$new"},
          "before": {"chow_current_account": acct.get("chow_current_account", "")}}],
        {**evidence, "sop": "Old account is left exactly as it is apart from chow_current_account."},
        account_id=acct["account_id"], location_slug=loc["slug"])


def propose_create(loc, bh_id, misses):
    fields = {**desired_fields(loc), "parent_id": bh_id, "status": "Active", "phone": loc.get("phone", ""),
              "note": f"{config.NOTE_PREFIX} Created from the Bellhaven website: {loc['url']}"}
    unknown = norm.unknown_care_types(loc["care_offerings"])
    evidence = {"website": loc, "match_reasons": ["No CRM account at this street address, and no same-city account with a near-identical name"],
                "near_misses": misses}
    if unknown:
        evidence["warnings"] = [f"Unmapped care offering(s): {unknown}"]
    return make_proposal(
        "create", f"Create account for new location '{loc['name']}' ({loc['city']}, {loc['state']})",
        loc["slug"], [{"op": "create", "ref": "new", "fields": fields}], evidence,
        location_slug=loc["slug"], confidence="medium" if misses else "high")


def propose_duplicate(loc, dup, keep, contacts_by_acct, reasons):
    hold = has_billing_hold(dup)
    status = "Needs Review" if hold else "Inactive"
    note = (f"Duplicate of {keep['account_id']} ('{keep['name']}'): same facility, {loc['url']}."
            + (" Has outstanding AR, so set to Needs Review instead of Inactive." if hold else ""))
    steps = [{"op": "update", "account_id": dup["account_id"],
              "fields": {"status": status, "duplicate_of_account": keep["account_id"]},
              "before": {"status": dup["status"], "duplicate_of_account": dup.get("duplicate_of_account", "")},
              "note_append": note}]
    for c in contacts_by_acct.get(dup["account_id"], []):
        steps.append({"op": "move_contact", "contact_id": c["contact_id"], "contact_name": c["name"],
                      "account_id": keep["account_id"], "before": {"account_id": dup["account_id"]}})
    return make_proposal(
        "duplicate", f"Mark '{dup['name']}' [{dup['account_id']}, {dup['parent_name'] or 'no parent'}] "
                     f"as a duplicate of '{keep['name']}' [{keep['account_id']}]",
        dup["account_id"], steps,
        {"website": loc, "crm": crm_snapshot(dup), "survivor": crm_snapshot(keep), "match_reasons": reasons,
         "billing": billing_evidence(dup), "contacts": contact_labels(dup, contacts_by_acct),
         "why_this_survivor": "The kept account ranks higher on: Active, already under Bellhaven, administrator "
                              "contact matches, phone matches, more contacts, revenue history, acquired-company parent, exact street."},
        account_id=dup["account_id"], location_slug=loc["slug"])


def propose_not_on_website(acct, counterpart, contacts_by_acct):
    evidence = {"crm": crm_snapshot(acct), "billing": billing_evidence(acct),
                "match_reasons": ["No location on the Bellhaven website matches this account's address or name"],
                "contacts": contact_labels(acct, contacts_by_acct)}
    if counterpart:
        evidence["counterpart"] = crm_snapshot(counterpart)
        evidence["match_reasons"].append(
            f"Another operator's account sits at the same address: '{counterpart['name']}' under {counterpart['parent_name']}")
        if has_billing_hold(acct):
            return make_proposal(
                "chow_out", f"CHOW: link '{acct['name']}' to {counterpart['parent_name']}'s account (billing hold)",
                acct["account_id"],
                [{"op": "update", "account_id": acct["account_id"],
                  "fields": {"chow_current_account": counterpart["account_id"]},
                  "before": {"chow_current_account": acct.get("chow_current_account", "")}}],
                {**evidence, "sop": "Facility moved to another parent, and the account has revenue AND AR > 0. "
                                    "The old account is left exactly as is apart from chow_current_account, "
                                    "which points at the new operator's existing account (no new account needed)."},
                account_id=acct["account_id"])
        note = (f"No longer on the Bellhaven website. Now operated under {counterpart['parent_name']} as "
                f"{counterpart['account_id']}; marked as a duplicate of that account.")
        return make_proposal(
            "not_on_website", f"'{acct['name']}' is now run by {counterpart['parent_name']}: mark Inactive, duplicate of their account",
            acct["account_id"],
            [{"op": "update", "account_id": acct["account_id"],
              "fields": {"status": "Inactive", "duplicate_of_account": counterpart["account_id"]},
              "before": {"status": acct["status"], "duplicate_of_account": acct.get("duplicate_of_account", "")},
              "note_append": note}],
            evidence, account_id=acct["account_id"], confidence="medium")

    has_history = (acct.get("lifetime_revenue") or 0) > 0 or (acct.get("outstanding_ar") or 0) > 0
    status = "Needs Review" if has_history else "Inactive"
    note = ("No longer listed on the Bellhaven website and no successor account found. "
            + ("Has billing history, so flagged for review instead of deactivated." if has_history
               else "No billing history; deactivated."))
    return make_proposal(
        "not_on_website", f"'{acct['name']}' is no longer on the Bellhaven website: set {status}",
        acct["account_id"],
        [{"op": "update", "account_id": acct["account_id"], "fields": {"status": status},
          "before": {"status": acct["status"]}, "note_append": note}],
        evidence, account_id=acct["account_id"], confidence="medium")
