"""Review app. Run with:  python -m bellhaven_sync.app   then open http://127.0.0.1:5000

Every proposal waits here until a reviewer clicks Approve (which writes to the CRM) or
Reject (which writes nothing and keeps it from being proposed again).
"""
import json
import os

from flask import Flask, flash, redirect, render_template, request, url_for

from . import apply as applier, config, db, pipeline

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET", "local-review-app")

KIND_LABELS = {
    "update_fields": "Field fix",
    "reparent": "Re-parent",
    "chow_split": "CHOW (billing hold)",
    "chow_out": "CHOW out (billing hold)",
    "create": "New account",
    "duplicate": "Duplicate",
    "not_on_website": "Not on website",
}
TABS = ["pending", "applied", "rejected", "failed", "stale", "superseded"]


def account_names():
    """id -> name, from the latest CRM snapshot, so the diffs can show names instead of bare ids."""
    snaps = sorted(config.SNAPSHOT_DIR.glob("*_crm_accounts.json"))
    if not snaps:
        return {}
    return {a["account_id"]: a["name"] for a in json.loads(snaps[-1].read_text())}


@app.context_processor
def helpers():
    names = account_names()

    def label(field, value):
        if field in ("parent_id", "duplicate_of_account", "chow_current_account") and value:
            if value == "$new":
                return "(the new account created above)"
            return f"{names.get(value, '?')} [{value}]"
        return value if value not in ("", None) else "(blank)"

    return {"kind_labels": KIND_LABELS, "label": label, "crm_url": config.crm_browser_url}


@app.route("/")
def index():
    status = request.args.get("status", "pending")
    with db.connect() as conn:
        proposals = db.list_proposals(conn, status)
        counts = db.status_counts(conn)
        run = db.last_run(conn)
    return render_template("index.html", proposals=proposals, counts=counts, run=run, status=status, tabs=TABS)


@app.post("/proposals/<int:pid>/approve")
def approve(pid):
    reviewer = request.form.get("reviewer", "").strip() or "reviewer"
    note = request.form.get("note", "").strip()
    with db.connect() as conn:
        p = db.get_proposal(conn, pid)
        if not p or p["status"] not in ("pending", "failed"):
            flash(f"Proposal {pid} is not awaiting review.", "error")
            return redirect(url_for("index"))
        try:
            log = applier.apply_steps(p["steps"])
            db.record_decision(conn, pid, "applied", reviewer, note, {"log": log})
            flash(f"Approved and written to CRM: {p['title']}", "ok")
        except applier.StaleProposal as exc:
            db.record_decision(conn, pid, "stale", reviewer, note, {"error": str(exc)})
            flash(f"Not applied, the CRM changed underneath this proposal: {exc}", "error")
        except Exception as exc:
            db.record_decision(conn, pid, "failed", reviewer, note, {"error": str(exc)})
            flash(f"CRM write failed: {exc}", "error")
    return redirect(url_for("index", status=request.args.get("status", "pending")) + f"#p{pid}")


@app.post("/proposals/<int:pid>/reject")
def reject(pid):
    reviewer = request.form.get("reviewer", "").strip() or "reviewer"
    with db.connect() as conn:
        p = db.get_proposal(conn, pid)
        if p and p["status"] in ("pending", "failed"):
            db.record_decision(conn, pid, "rejected", reviewer, request.form.get("note", "").strip())
            flash(f"Rejected (nothing written): {p['title']}", "ok")
    return redirect(url_for("index", status=request.args.get("status", "pending")))


@app.post("/run")
def run_now():
    try:
        result = pipeline.run()
        flash(f"Pipeline ran: {result['locations']} locations, {result['new']} new proposals, "
              f"{result['already_known']} already known, {result['superseded']} superseded.", "ok")
    except Exception as exc:
        flash(f"Pipeline failed: {exc}", "error")
    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", 5000)))
