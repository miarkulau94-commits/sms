"""
Топ монет CoinMarketCap (снимок ~2026-12-06) → тикеры BingX USDT-M.

CMC_TOP200 — порядок по market cap.
BINGX_ALIASES — CMC-тикер → база на BingX (1000PEPE и т.п.).
STABLES — стейблы/фонды без смысла для SMS/Breakout (пропускаем).
"""

from __future__ import annotations

# Снимок топ-200 CMC (тикеры). Rank 8 FIGR_HELOC и подобные фонды отфильтруются.
CMC_TOP200: list[str] = [
    "BTC", "ETH", "USDT", "USDC", "BNB", "XRP", "SOL", "FIGR_HELOC", "TRX", "HYPE",
    "ZEC", "LEO", "DOGE", "USDS", "LINK", "WBT", "XMR", "USDE", "ADA", "DAI",
    "XLM", "NEAR", "BCH", "XAUT", "CC", "RLUSD", "BTW", "LTC", "USDG", "AVAX",
    "SUI", "UNI", "USDY", "PYUSD", "GRAM", "USYC", "HBAR", "EURSAFO", "USD1", "SHIB",
    "TAO", "CRO", "PAXG", "QNT", "BUIDL", "U", "OKB", "OUSD", "USDF", "PEPE",
    "USDD", "BFUSD", "AAVE", "ENA", "M", "VVV", "HTX", "JST", "ONDO", "ALGO",
    "SKY", "RAIN", "ASTER", "USDGO", "BGB", "ICP", "MNT", "DOT", "MORPHO", "PIEVERSE",
    "PUMP", "USTB", "GHO", "ARB", "WLD", "NIGHT", "GT", "ETC", "JUP", "KAS",
    "POL", "KCS", "JAAA", "RENDER", "BDX", "PI", "ATOM", "LIT", "PEARL", "USD0",
    "STRK", "INJ", "EURC", "TUSD", "NEXO", "XDC", "EUTBL", "BIANRENS", "CAKE", "A7A5",
    "SOFID", "DRV", "ETHFI", "STX", "DASH", "HASH", "VET", "FIL", "FLR", "KAU",
    "PYTH", "APEPE", "APT", "REUSD", "YLDS", "OUSG", "RAY", "ZRO", "FF", "BSV",
    "STABLE", "SAFO", "BTT", "FDUSD", "AERO", "ONYC", "TIA", "SUN", "MGLO", "APXUSD",
    "FET", "KITE", "SPX", "FRAX", "PENGU", "UB", "TRUMP", "SEI", "LUNC", "OHM",
    "XTZ", "CRV", "OZO", "BTSE", "GNO", "WLFI", "MON", "USX", "USAT", "EURCV",
    "GRASS", "USTBL", "BEAM", "VIRTUAL", "KAG", "NOPAL", "PENDLE", "NFT", "DCR",
    "GRT", "LDO", "KAIA", "BONK", "KOGE", "SHFL", "NVDAB", "BP", "AUSD", "GUSD",
    "OP", "SENT", "SOON", "RUNE", "O", "FLOKI", "GOMINING", "CASH", "ZBCN", "GEOD",
    "CAP", "CFX", "QRL", "IOTA", "CRVUSD", "JASMY", "VSN", "MX", "AR", "JPYSC",
    "USDAI", "DGAI", "WIF", "XPL", "NVDAX", "ENS", "CARDS",
]

# Добор до ~200 торгуемых, если после фильтра мало пересечений с BingX
CMC_EXTRA_FUTURES: list[str] = [
    "TON", "APT", "SUI", "SEI", "WIF", "PEPE", "BONK", "FLOKI", "ORDI", "SATS",
    "NOT", "MEW", "POPCAT", "PNUT", "GOAT", "ACT", "AI16Z", "VIRTUAL", "PENGU",
    "TRUMP", "MELANIA", "OM", "MOVE", "IP", "KAITO", "BERA", "IP", "LAYER",
]

STABLES_AND_FUNDS: set[str] = {
    "USDT", "USDC", "USDS", "USDE", "DAI", "RLUSD", "USDG", "PYUSD", "USDD", "BFUSD",
    "USDF", "OUSD", "USD0", "USD1", "GHO", "EURC", "TUSD", "FDUSD", "FRAX", "CRVUSD",
    "AUSD", "GUSD", "USDAI", "JPYSC", "EURCV", "USX", "USAT", "USDGO", "USDY", "USYC",
    "REUSD", "YLDS", "OUSG", "USTB", "USTBL", "SAFO", "EUTBL", "EURSAFO", "JAAA",
    "BUIDL", "SOFID", "APXUSD", "ONYC", "MGLO", "UB", "CASH", "FIGR_HELOC", "PC0000031",
    "PC0000033", "PC0000097", "XAUT", "PAXG", "KAU", "KAG",
}

# CMC / обычный тикер → база CSV на BingX
BINGX_ALIASES: dict[str, str] = {
    "PEPE": "1000PEPE",
    "SHIB": "1000SHIB",
    "BONK": "1000BONK",
    "LUNC": "1000LUNC",
    "XEC": "1000XEC",
    "SATS": "10000SATS",
    "RATS": "1000RATS",
    "CHEEMS": "1000CHEEMS",
    "CAT": "1000CAT",
    "BABYDOGE": "1000000BABYDOGE",
    "MOG": "1000000MOG",
    "MATIC": "POL",
}


def resolve_bingx_base(ticker: str, available: set[str]) -> str | None:
    """Найти базу тикера среди доступных BingX CSV (с учётом 1000x префиксов)."""
    t = ticker.upper().strip()
    if not t:
        return None
    preferred = BINGX_ALIASES.get(t, t)
    candidates = [preferred]
    if preferred == t:
        candidates.extend([f"1000{t}", f"10000{t}", f"1000000{t}"])
    for c in candidates:
        if c in available:
            return c
    return None


def cmc_bases_for_bingx() -> list[str]:
    """Упорядоченный список баз под BingX (без стейблов/фондов), с алиасами."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in CMC_TOP200 + CMC_EXTRA_FUTURES:
        t = raw.upper().strip()
        if not t or t in STABLES_AND_FUNDS:
            continue
        base = BINGX_ALIASES.get(t, t)
        if base in seen:
            continue
        seen.add(base)
        out.append(base)
    return out
