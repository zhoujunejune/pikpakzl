"""Single supported contract for the user strategy."""
ALLOWED_SYMBOLS=("BTCUSDC",)
DEFAULT_SYMBOLS="BTCUSDC"

def margin_asset(symbol):
    if symbol != "BTCUSDC":
        raise ValueError("Only BTCUSDC is supported")
    return "USDC"
