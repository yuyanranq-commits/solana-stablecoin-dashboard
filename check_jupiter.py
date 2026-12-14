"""
Check that the Jupiter quote API answers from this computer, before running fetch.py.
Asks for a quote to sell 100 USDC for USDT. Nothing is traded and no wallet is needed.
Run: python check_jupiter.py
"""
from fetch import JUP_QUOTE, USDC_MINT, USDT_MINT, jupiter_quote

print("Endpoint:", JUP_QUOTE)
status, out_raw, impact = jupiter_quote(USDC_MINT, USDT_MINT, 100 * 10 ** 6)
print("Status:", status)
if status == "OK":
    print(f"100 USDC -> {out_raw / 1e6:.4f} USDT (Jupiter price impact: {impact})")
else:
    print("Jupiter did not return a quote. Check the network or try again later.")
