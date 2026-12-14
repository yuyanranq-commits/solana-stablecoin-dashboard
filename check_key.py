"""
Check which CoinGecko endpoint accepts the key in .env.
Prints only status codes and basic facts about the key, never the key itself.
Run: python check_key.py
"""
import os

import requests
from dotenv import load_dotenv

load_dotenv()
key = os.getenv("COINGECKO_API_KEY", "")

print("Key found:", bool(key))
print("Key length:", len(key.strip()))
print("Has spaces or quotes at the ends:", key != key.strip() or key.strip()[:1] in "\"'")
print("Starts with 'CG-':", key.strip().startswith("CG-"))

tests = [
    ("pro  (Analyst)", "https://pro-api.coingecko.com/api/v3/ping", "x-cg-pro-api-key"),
    ("demo (free)   ", "https://api.coingecko.com/api/v3/ping", "x-cg-demo-api-key"),
]
for name, url, header in tests:
    r = requests.get(url, headers={header: key.strip()}, timeout=30)
    print(f"{name} header: status {r.status_code}  {r.text[:120]}")
    # Same test with the key in the URL instead of a header
    r = requests.get(url, params={header.replace("-", "_"): key.strip()}, timeout=30)
    print(f"{name} query : status {r.status_code}  {r.text[:120]}")
