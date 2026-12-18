# Writeup: Bellhaven website → CRM sync

## Approach in one paragraph

The website is the source of truth for **which communities Bellhaven runs today** and how they
are named and addressed. The CRM is the source of truth for **history and billing**. The pipeline
scrapes the site, matches every location to CRM accounts by normalised street address (falling
back to same-city near-identical names), and turns each difference into a separate, reviewable
proposal with its evidence attached. A reviewer approves or rejects each one. Only approvals
call the API, and each write is re-checked against live CRM values first. Matching is plain,
deterministic Python (no ML, no LLM calls), so every decision can be explained and tested.

## What the data contained

* **Website:** 35 communities. The directory only lists 34. *Bellhaven Meadows of Findlay* is linked
  only from the homepage ("new this year"), so the scraper also follows homepage and About links.
  The About page says Harborview joined in 2025 and some Cedar Trail communities in 2026, which
  explains most of the wrong-parent findings.
* **CRM:** 121 accounts (7 parents, 114 facilities, of which 29 are under Bellhaven).

## Classification of the 35 website locations

| Result | Count | Locations |
|---|---|---|
| Confident match, already correct | 12 | Altoona, Defiance, Goshen, Kalamazoo, Maplewood, Marion, Meadville, New Carlisle, Saline, Akron, Toledo, Wooster |
| Matched, needs a fix | 19 | see below |
| New, no CRM account | 4 | Amberly Manor (Hudson OH), Bellhaven at Union Square, Bellhaven of Batavia, Bellhaven of Carlisle (PA) |
| CRM accounts under Bellhaven not on the website | 3 | Alliance, Coldwater, Sandusky |

## Judgment calls

### Wrong parent and the CHOW SOP

| Facility | Current parent | Revenue / AR | Action |
|---|---|---|---|
| Bellhaven of Marietta | Cedar Trail | $51,250 / $3,800 | **CHOW split:** new account under Bellhaven, old account untouched apart from `chow_current_account` |
| Bellhaven of Tiffin | Cedar Trail | $84,000 / $12,400 | **CHOW split** (same) |
| Bellhaven Crossings of Lima | Harborview | $47,000 / $0 | Re-parent directly (AR is 0) |
| Cedar Trail of Zanesville | Cedar Trail | $0 / $0 | Re-parent and rename to *Bellhaven of Zanesville* |
| Bellhaven Meadows of Findlay | *none* | $22,000 / $0 | Re-parent (it had no parent at all); care type becomes *Assisted Living; Memory Care* |
| Kettering (3 accounts) | Harborview / none / Cedar Trail | all $0 | Keep the Harborview account, re-parent it, rename to *Bellhaven of Kettering*; the other two are duplicates |

For a CHOW split I give the old account no rename, no status change and no note, because the
SOP says to leave it exactly as it is. The new account carries a note pointing back at the old one.

### Leaving Bellhaven: Sandusky

*Bellhaven of Sandusky* is no longer on the website, and *Millstone Care of Sandusky* (Millstone
Health Partners) sits at the same address, so the facility changed hands. It has $130,000
revenue and $5,200 AR, so the SOP applies in reverse. I don't re-parent it. I set
`chow_current_account` to the **existing** Millstone account rather than create a third copy of
the facility. Nothing else on the old account changes.

### Not on the website, no successor

*Bellhaven Care Center of Alliance* and *Bellhaven of Coldwater* have no website page, no other
account at their address, and no billing history, so they go to **Inactive** with an explanatory note.
They keep their Bellhaven parent, since we don't know a new owner. If either had any revenue or
AR, the rule would set **Needs Review** instead, because finance should see it before it
disappears from active lists.

### Duplicates (no merge in the API)

The kept account is chosen by a fixed ranking: Active, already under Bellhaven, website
administrator is a contact, phone matches, more contacts, revenue history, acquired-company
parent, exact street spelling. Each loser gets `status = Inactive`,
`duplicate_of_account = <kept id>` and a note. Any **contacts** on it move to the kept account so
nothing useful is stranded on an Inactive record. A loser with a billing hold would get
*Needs Review* instead of Inactive (none in this data).

| Facility | Kept | Marked duplicate |
|---|---|---|
| Monroe (750 Stewart Rd) | Bellhaven Gardens of Monroe | Cedar Trail of Monroe, Monroe Gardens Care Center (Harborview) |
| Port Clinton | Bellhaven of Port Clinton | Harborview Nursing & Rehab of Port Clinton |
| Erie | Bellhaven Shores of Erie | Harborview Shores of Erie |
| Owosso (two Bellhaven accounts) | the one whose phone and administrator (Gloria Lambert) match the website | the other; its Admissions Director contact moves over |
| Kettering | Kettering Care Centre (Harborview) | Kettering Nursing & Rehabilitation (no parent), Kettering Senior Campus (Cedar Trail) |

### Field fixes on matched accounts

* **Outdated names:** Riverbend Manor Care Center → *Bellhaven of Chagrin Falls*; Sunny Acres Retirement
  Home → *Bellhaven Willow Creek* (Portage); Chesterton Senior Commons → *Bellhaven of Chesterton*;
  plus small wording fixes (Sycamore Ridge "of"→"at", Ashland "Health Care Center"→"Healthcare Centre",
  Grove City "Rehab and"→"Rehabilitation &", Dayton "The Arbors at Bellhaven - Dayton").
* **Ashtabula:** CRM street is "PO Box 517". It's matched on name within the same city (hence medium
  confidence), and the street is set to the website's physical address.
* **Portsmouth:** zip 45626 → 45662, per the website.
* **Care types:** website wording maps to the CRM vocabulary (*Short-Term Rehabilitation & Nursing* →
  Skilled Nursing, *Memory Support* → Memory Care). Communities offering two services (Findlay, Erie) get
  both, joined with "; ". `care_type` is free text in the API, so the vocabulary is enforced in code.

### Deliberately NOT matched

* **Amberly Manor:** the CRM has an *Amberly Manor* in Colorado Springs under Juniper Point. Same name,
  different state, so I create a new account and list the Colorado one in the evidence as a near miss.
* **Bellhaven at Union Square (New Albany):** Juniper's *Union Square Senior Living* is in the same city
  but at a different street (240 Market St vs 118 Union Square Dr), with a different phone and
  administrator. I treat it as a different facility, create a new account, and leave Juniper's
  untouched. This is the most debatable call, so it's medium confidence and the near miss is shown on the card.
* **Bellhaven of Carlisle, PA** is not *Bellhaven of New Carlisle, OH*. The near-miss list shows why.

### Things I chose not to change

* **Phone numbers.** Most CRM phones differ from the website's. Phone isn't in the requested field list
  and could be a billing or back-office line, so I use it as **matching evidence** only. It would be a one-line
  addition to `field_changes()`.
* **Accounts under other operators** that have nothing to do with Bellhaven locations are left alone.

## Safety and re-run design

* The pipeline is read-only. `apply.py` is the only writer and is only reached from the Approve button.
* **Fingerprints** (hash of kind + target + exact field values) make re-runs idempotent: pending,
  applied and rejected fingerprints are never queued again. Tested in `tests/test_sync.py`
  (second run → 0 new proposals).
* **Stale check:** before writing, each update confirms the CRM still holds the "before" values the
  reviewer saw. Creates first confirm there's no account at that address under that parent.
* **Superseded:** pending proposals that a later run no longer produces are retired automatically.
* **Scrape guard:** a run that finds fewer than 80% of the previous run's locations aborts.

## What I'd do next with more time

* Give a CHOW split's two steps (create, then link) a transaction-style retry: if the link fails after
  the create succeeds, the clash check blocks a second create but the link needs a manual retry.
* Put the decision log in a shared database so the scheduled job and the review app can run on different machines.
* Add a "bulk approve high-confidence field fixes" button, with an audit trail, for large portfolios.

## Note

While probing API validation I found `care_type` accepts any string. My probe briefly set one Owosso
account to an invalid value; I restored it to "Assisted Living" immediately.
