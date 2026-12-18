"""Thin client for the CRM REST API."""
import requests

from . import config


class CRMError(RuntimeError):
    pass


class CRM:
    def __init__(self, api_url=config.API_URL, token=config.TOKEN):
        if not token:
            raise CRMError("BELLHAVEN_TOKEN is not set (see .env.example)")
        self.api_url = api_url
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {token}", "Content-Type": "application/json"})

    def _request(self, method, path, **kwargs):
        resp = self.session.request(method, self.api_url + path, timeout=30, **kwargs)
        if resp.status_code >= 400:
            raise CRMError(f"{method} {path} -> {resp.status_code}: {resp.text}")
        return resp.json()

    def _list_all(self, path, **params):
        items, page = [], 1
        while True:
            data = self._request("GET", path, params={**params, "page": page, "page_size": 100})
            items += data["data"]
            if len(items) >= data.get("total", 0) or not data["data"]:
                return items
            page += 1

    # Accounts
    def list_accounts(self):
        return self._list_all("/accounts")

    def get_account(self, account_id):
        return self._request("GET", f"/accounts/{account_id}")

    def create_account(self, fields):
        return self._request("POST", "/accounts", json=fields)

    def update_account(self, account_id, fields):
        return self._request("PATCH", f"/accounts/{account_id}", json=fields)

    # Contacts
    def list_contacts(self):
        return self._list_all("/contacts")

    def update_contact(self, contact_id, fields):
        return self._request("PATCH", f"/contacts/{contact_id}", json=fields)
