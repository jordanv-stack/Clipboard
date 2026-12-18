"""Scrape every Bellhaven community from the public website.

How it finds locations:
  1. Walk the paginated directory (/communities?page=N) until there is no "Next" link.
  2. Also collect community links from the home and About pages. This matters: a new community
     can be linked from the homepage before it is added to the directory (Findlay is).
  3. Open every /communities/<slug> page and read the details from it. The detail page is
     treated as the source of truth.
"""
import re
from dataclasses import asdict, dataclass, field
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from . import config

DETAIL_LINK = re.compile(r"^/communities/[a-z0-9-]+$")
CITY_STATE_ZIP = re.compile(r"^(?P<city>.+?),\s*(?P<state>[A-Z]{2})\s+(?P<zip>\d{5})(?:-\d{4})?$")


@dataclass
class Location:
    slug: str
    url: str
    name: str
    street: str
    city: str
    state: str
    zip: str
    care_offerings: list = field(default_factory=list)
    administrator: str = ""
    phone: str = ""

    def to_dict(self):
        return asdict(self)


def _get(session, url):
    resp = session.get(url, timeout=30)
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")


def _community_links(soup):
    return {a["href"] for a in soup.find_all("a", href=True) if DETAIL_LINK.match(a["href"])}


def discover_slugs(session, site_url=config.SITE_URL):
    """Return (set of detail paths, stated community count from the homepage or None)."""
    links = set()
    stated_count = None

    home = _get(session, site_url + "/")
    links |= _community_links(home)
    m = re.search(r"serve\s+(\d+)\s+communities", home.get_text(" "))
    if m:
        stated_count = int(m.group(1))

    for extra in ("/about",):
        try:
            links |= _community_links(_get(session, site_url + extra))
        except requests.HTTPError:
            pass

    url, seen_pages = site_url + "/communities", set()
    while url and url not in seen_pages:
        seen_pages.add(url)
        page = _get(session, url)
        links |= _community_links(page)
        nxt = page.find("a", string=re.compile(r"Next", re.I))
        url = urljoin(site_url + "/", nxt["href"]) if nxt else None

    return links, stated_count


def parse_detail(html, path, site_url=config.SITE_URL):
    soup = BeautifulSoup(html, "html.parser")
    name = soup.find("h1").get_text(strip=True)

    fields = {}
    for dt in soup.select("dl.detail dt"):
        dd = dt.find_next_sibling("dd")
        fields[dt.get_text(strip=True).lower()] = dd

    # Address is "<street><br><city>, <ST> <zip>"
    addr_lines = [s.strip() for s in fields["address"].stripped_strings]
    street = addr_lines[0]
    m = CITY_STATE_ZIP.match(addr_lines[-1])
    if not m:
        raise ValueError(f"Unrecognised address line on {path}: {addr_lines}")

    care_dd = fields.get("care offerings")
    care = [b.get_text(strip=True) for b in care_dd.select(".badge")] if care_dd else []

    def text(key):
        return fields[key].get_text(" ", strip=True) if key in fields else ""

    return Location(
        slug=path.rsplit("/", 1)[-1],
        url=site_url + path,
        name=name,
        street=street,
        city=m["city"].strip(),
        state=m["state"],
        zip=m["zip"],
        care_offerings=care,
        administrator=text("administrator"),
        phone=text("phone"),
    )


def scrape(site_url=config.SITE_URL):
    """Return (list[Location], info dict)."""
    session = requests.Session()
    session.headers["User-Agent"] = "bellhaven-crm-sync/1.0"
    paths, stated_count = discover_slugs(session, site_url)

    locations = []
    for path in sorted(paths):
        resp = session.get(site_url + path, timeout=30)
        if resp.status_code == 404:
            continue  # stale link
        resp.raise_for_status()
        locations.append(parse_detail(resp.text, path, site_url))

    info = {"stated_count": stated_count, "found": len(locations)}
    return locations, info


if __name__ == "__main__":
    import json

    locs, info = scrape()
    print(json.dumps([l.to_dict() for l in locs], indent=2))
    print(info)
