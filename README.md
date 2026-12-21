# Bellhaven CRM Sync

Keeps the CRM in line with the Bellhaven Senior Living website. Every day it scrapes the
website, compares each community with the CRM, and queues proposed fixes. A person approves or
rejects each one in a small local web app. **Nothing is written to the CRM without an approval.**

```
website ──scrape──▶ locations ─┐
                               ├─▶ matcher ─▶ proposals (SQLite) ─▶ review app ──approve──▶ CRM API
CRM API ──read────▶ accounts ──┘                                         └──reject──▶ (nothing written)
```

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                    # then put your token in .env

python -m bellhaven_sync.pipeline    # scrape + match + queue proposals (read-only on the CRM)
python -m bellhaven_sync.app         # open http://127.0.0.1:5000 and review
python -m pytest -q                  # tests (fake in-memory CRM, never touch the real one)
```

## What's where

| File | What it does |
|---|---|
| `bellhaven_sync/scraper.py` | Walks the paginated directory **and** the homepage/About links (a new community can be linked from the homepage before it reaches the directory), then reads every community page. |
| `bellhaven_sync/normalize.py` | Makes addresses, names and care types comparable (`1250 Northwest Franklin Street` = `1250 NW Franklin St`). |
| `bellhaven_sync/matcher.py` | **The rules.** Matches locations to accounts, classifies them, applies the CHOW SOP, and builds proposals with evidence. Pure functions, no I/O. |
| `bellhaven_sync/db.py` | SQLite decision log. The `fingerprint` column is what makes re-runs safe. |
| `bellhaven_sync/apply.py` | The only code that writes to the CRM. Re-checks the CRM before writing and refuses if it changed. |
| `bellhaven_sync/app.py` + `templates/index.html` | Review app (Flask). |
| `bellhaven_sync/config.py` | Every setting and threshold. |
| `deploy/crontab`, `.github/workflows/daily-sync.yml` | Daily schedule. |
| `WRITEUP.md` | Approach, judgment calls, and what was changed in the CRM. |

## How matching works (short version)

1. **Same street address** (after normalisation) in the same city and state means same facility.
   Zip is not part of the key, so a wrong zip becomes a fix instead of a miss.
2. If no address matches: **same city plus a near-identical name** (≥ 90%). This catches the CRM
   holding a PO Box instead of a street. These come out as *medium confidence*.
3. Several accounts on one location means **duplicates**. One is kept by a fixed ranking (Active,
   already under Bellhaven, administrator is a contact, phone matches, more contacts, revenue
   history, acquired-company parent, exact street). The rest become `Inactive` with
   `duplicate_of_account` set, and their contacts move to the kept account.
4. The kept account is then checked against the website: **parent**, **name / address / care type**, **status**.
5. Accounts under Bellhaven that no website location claimed are flagged **not on website**.

### The CHOW rule

When an account must change parent:

* `lifetime_revenue > 0` **and** `outstanding_ar > 0` → **don't touch it**. Create a new account under
  the right parent, then set `chow_current_account` on the old one to the new id. That pointer is
  the only change to the old account.
* Otherwise, update `parent_id` directly.

The same rule applies to an account leaving Bellhaven. If another operator already has an account
at that address, `chow_current_account` points at that account and no new one is created.

## Why re-runs are safe

* Each proposal has a **fingerprint**: a hash of *what* it would change (kind, target, fields and values).
  If a run produces a fingerprint that is already pending, applied or rejected, it is skipped. A
  rejected change never comes back. A different change for the same account (e.g. the website
  renames a community again) gets a new fingerprint and is proposed afresh.
* Applied changes fix the data, so the matcher simply stops producing them.
* Pending proposals that a later run no longer produces (someone fixed it by hand) become
  **superseded**, so nobody approves out-of-date changes.
* At approve time, `apply.py` checks the CRM still has the values the reviewer saw. If not, the
  proposal is marked **stale** and nothing is written. Creates first check that the account doesn't already exist.
* If a scrape finds fewer than 80% of last run's locations, the run stops rather than
  reporting mass closures.

## Changing the rules

| To change… | Edit |
|---|---|
| Name-match threshold / near-miss threshold | `NAME_MATCH_THRESHOLD`, `NEAR_MISS_THRESHOLD` in `config.py` |
| Care-type vocabulary | `CARE_TYPE_MAP` in `config.py` |
| Street abbreviations | `STREET_WORDS` in `normalize.py` |
| Which duplicate survives | `survivor_rank()` in `matcher.py` |
| Which fields are compared | `field_changes()` in `matcher.py` |
| The billing rule | `has_billing_hold()` in `matcher.py` |

After a change, run `python -m pytest -q`, then `python -m bellhaven_sync.pipeline` (or the
**Run pipeline now** button).

## Scheduling

* **Recommended:** `deploy/crontab` on the machine that runs the review app, so both share one database.
* **GitHub Actions:** `.github/workflows/daily-sync.yml` runs the same job (manual trigger for now; schedule is commented out) and keeps the
  decision log on a `sync-state` branch. Needs the `BELLHAVEN_TOKEN` repo secret. It isn't needed for the exercise.
