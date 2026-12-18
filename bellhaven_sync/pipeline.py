"""Daily job: scrape -> read CRM -> match -> queue new proposals. Never writes to the CRM.

    python -m bellhaven_sync.pipeline
"""
import json
import sys
from datetime import datetime, timezone

from . import config, db, matcher, scraper
from .crm import CRM


def _save_snapshot(name, data):
    config.SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (config.SNAPSHOT_DIR / f"{stamp}_{name}.json").write_text(json.dumps(data, indent=1))


def run(db_path=None, crm=None, locations=None):
    crm = crm or CRM()
    with db.connect(db_path) as conn:
        run_id = db.start_run(conn)
        conn.commit()
        try:
            if locations is None:
                found, info = scraper.scrape()
                locations = [l.to_dict() for l in found]
            else:
                info = {"stated_count": None, "found": len(locations)}

            # Safety valve: a broken page must not look like mass closures.
            prev = db.last_run_with_locations(conn, exclude_id=run_id)
            if prev and len(locations) < config.MIN_SCRAPE_RATIO * prev:
                raise RuntimeError(f"Scrape found {len(locations)} locations vs {prev} last run; refusing to continue")
            if not locations:
                raise RuntimeError("Scrape found no locations")

            accounts, contacts = crm.list_accounts(), crm.list_contacts()
            _save_snapshot("website", locations)
            _save_snapshot("crm_accounts", accounts)

            proposals, summary = matcher.build(locations, accounts, contacts)
            summary["scrape"] = info
            if info.get("stated_count") and info["stated_count"] != len(locations):
                summary.setdefault("warnings", []).append(
                    f"Homepage says {info['stated_count']} communities but {len(locations)} were scraped")

            new, skipped, superseded = db.save_proposals(conn, run_id, proposals)
            db.finish_run(conn, run_id, locations_found=len(locations), proposals_new=new,
                          proposals_skipped=skipped, proposals_superseded=superseded,
                          summary_json=json.dumps(summary))
            return {"run_id": run_id, "locations": len(locations), "proposals_total": len(proposals),
                    "new": new, "already_known": skipped, "superseded": superseded}
        except Exception as exc:
            db.finish_run(conn, run_id, error=str(exc))
            raise


if __name__ == "__main__":
    try:
        print(json.dumps(run(), indent=2))
    except Exception as exc:  # non-zero exit so cron / GitHub Actions reports the failure
        print(f"Pipeline failed: {exc}", file=sys.stderr)
        sys.exit(1)
