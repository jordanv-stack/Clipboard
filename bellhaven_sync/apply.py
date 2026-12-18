"""Carry out an approved proposal against the CRM.

This is the ONLY module that writes to the CRM, and it is only called from the review app's
Approve button.

Safety checks before writing:
  * Every 'update' step checks that the CRM still holds the 'before' values the reviewer saw.
    If someone changed the account since, the proposal is marked 'stale' and nothing is written.
  * A 'create' step first looks for an existing account at the same address, so a double click
    or a re-run cannot create the same facility twice.
"""
from datetime import date

from . import config, normalize as norm
from .crm import CRM


class StaleProposal(RuntimeError):
    pass


def _check_before(current, before):
    drift = {k: (v, current.get(k, "")) for k, v in (before or {}).items() if (current.get(k) or "") != (v or "")}
    if drift:
        detail = "; ".join(f"{k}: expected '{a}', CRM now has '{b}'" for k, (a, b) in drift.items())
        raise StaleProposal(f"CRM changed since this was proposed ({detail})")


def _with_note(current_note, text):
    line = f"{config.NOTE_PREFIX} {date.today().isoformat()}: {text}"
    return f"{current_note}\n{line}" if current_note else line


def preflight(crm, steps):
    """Check every step before writing anything, so a stale proposal changes nothing."""
    accounts = None
    for step in steps:
        if step["op"] == "update":
            _check_before(crm.get_account(step["account_id"]), step.get("before"))
        elif step["op"] == "create":
            accounts = accounts or crm.list_accounts()
            f = step["fields"]
            key = norm.address_key(f["billing_street"], f["billing_city"], f["billing_state"])
            clash = [a for a in accounts if a.get("parent_id") == f.get("parent_id")
                     and norm.address_key(a["billing_street"], a["billing_city"], a["billing_state"]) == key]
            if clash:
                raise StaleProposal(f"An account already exists under this parent at this address: {clash[0]['account_id']}")


def apply_steps(steps, crm=None):
    """Run the steps in order. Returns a log of what was written."""
    crm = crm or CRM()
    preflight(crm, steps)
    refs, log = {}, []
    for step in steps:
        op = step["op"]
        if op == "create":
            created = crm.create_account(step["fields"]) or {}
            new_id = created.get("account_id") or created.get("id") or (created.get("data") or {}).get("account_id")
            if not new_id:  # response didn't include the id: find the account we just made
                f = step["fields"]
                key = norm.address_key(f["billing_street"], f["billing_city"], f["billing_state"])
                found = [a for a in crm.list_accounts() if a.get("parent_id") == f.get("parent_id")
                         and norm.address_key(a["billing_street"], a["billing_city"], a["billing_state"]) == key]
                if not found:
                    raise RuntimeError(f"Created account but could not determine its id: {created}")
                new_id = found[0]["account_id"]
            refs["$" + step["ref"]] = new_id
            log.append({"op": "create", "account_id": new_id, "fields": step["fields"]})
        elif op == "update":
            fields = {k: refs.get(v, v) if isinstance(v, str) else v for k, v in step["fields"].items()}
            if step.get("note_append"):
                current = crm.get_account(step["account_id"])
                fields["note"] = _with_note(current.get("note", ""), step["note_append"])
            crm.update_account(step["account_id"], fields)
            log.append({"op": "update", "account_id": step["account_id"], "fields": fields})
        elif op == "move_contact":
            crm.update_contact(step["contact_id"], {"account_id": step["account_id"]})
            log.append({"op": "move_contact", "contact_id": step["contact_id"], "account_id": step["account_id"]})
        else:
            raise ValueError(f"Unknown step op: {op}")
    return log
