"""Read-only Tradier market-data adapter. Contains no order-placement methods."""
import os
import requests

class TradierData:
    BASE_URL = "https://api.tradier.com/v1"

    def __init__(self, token=None, paper=True):
        self.token = token or os.getenv("TRADIER_SANDBOX_TOKEN")
        if not self.token:
            raise ValueError("Set TRADIER_SANDBOX_TOKEN; never put credentials in source code.")
        self.base_url = self.BASE_URL
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        })

    def _get(self, path, params=None):
        response = self.session.get(self.base_url + path, params=params, timeout=20)
        response.raise_for_status()
        return response.json()

    def expirations(self, symbol):
        return self._get("/markets/options/ expirations".replace(" ", ""),
                         {"symbol": symbol, "includeAllRoots": "true", "strikes": "false"})

    def chain(self, symbol, expiration):
        return self._get("/markets/options/chains",
                         {"symbol": symbol, "expiration": expiration, "greeks": "true"})

    def quotes(self, symbols):
        return self._get("/markets/quotes", {"symbols": ",".join(symbols), "greeks": "true"})
