import os
import time
import uuid
from datetime import datetime, timezone
from dotenv import load_dotenv
import requests

load_dotenv()

ABDM_GATEWAY_URL = os.getenv(
    "ABDM_GATEWAY_URL",
    "https://dev.abdm.gov.in/api/hiecm/gateway/v3/sessions",
)
ABDM_DR_BASE_URL = os.getenv(
    "ABDM_DR_BASE_URL",
    "https://drugregistrysbx.abdm.gov.in/dr/v3",
).rstrip("/")
ABDM_DR_SEARCH_PATH = os.getenv("ABDM_DR_SEARCH_PATH", "/drugs/search")
ABDM_CLIENT_ID = os.getenv("ABDM_CLIENT_ID", "")
ABDM_CLIENT_SECRET = os.getenv("ABDM_CLIENT_SECRET", "")


class ABDMDrugRegistryClient:
    def __init__(self) -> None:
        self.access_token: str | None = None
        self.expires_at: float = 0.0

    def is_configured(self) -> bool:
        return bool(
            ABDM_CLIENT_ID
            and ABDM_CLIENT_SECRET
            and not ABDM_CLIENT_ID.startswith("your_")
        )

    def authenticate(self) -> str:
        if self.access_token and time.time() < self.expires_at - 60:
            return self.access_token

        headers = {
            "Content-Type": "application/json",
            "REQUEST-ID": str(uuid.uuid4()),
            "TIMESTAMP": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "X-CM-ID": "sbx",
        }
        resp = requests.post(
            ABDM_GATEWAY_URL,
            headers=headers,
            json={
                "clientId": ABDM_CLIENT_ID,
                "clientSecret": ABDM_CLIENT_SECRET,
                "grantType": "client_credentials",
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        self.access_token = data["accessToken"]
        self.expires_at = time.time() + int(data.get("expiresIn", 1200))
        return self.access_token

    def search_drug(self, query: str) -> dict:
        if not self.is_configured():
            return {}

        token = self.authenticate()
        url = f"{ABDM_DR_BASE_URL}{ABDM_DR_SEARCH_PATH}"
        resp = requests.get(
            url,
            params={"q": query},
            headers={
                "Authorization": f"Bearer {token}",
                "REQUEST-ID": str(uuid.uuid4()),
                "TIMESTAMP": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            },
            timeout=15,
        )
        resp.raise_for_status()
        return resp.json()


if __name__ == "__main__":
    import json
    import sys

    client = ABDMDrugRegistryClient()
    if not client.is_configured():
        print("Set ABDM_CLIENT_ID and ABDM_CLIENT_SECRET in .env first.")
    else:
        q = " ".join(sys.argv[1:]) or "Pantoprazole"
        print(json.dumps(client.search_drug(q), indent=2))