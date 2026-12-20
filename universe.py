"""
Вселенная скана top200: список монет из CoinMarketCap, пары BingX.

Кэш: data/universe_cache.json (не в git). Свечи по-прежнему качаются с BingX.
Стейблкоины исключаются по тегу CMC stablecoin и по STABLECOIN_SYMBOLS.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
UNIVERSE_CACHE_PATH = DATA_DIR / "universe_cache.json"

CMC_LISTINGS_URL = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/listings/latest"
CMC_TOP_LIMIT = 200

# Фолбэк, если CMC не отдал tags. Золото/фонды сюда не входят.
STABLECOIN_SYMBOLS: frozenset[str] = frozenset(
    {
        "USDT",
        "USDC",
        "DAI",
        "FDUSD",
        "USDE",
        "PYUSD",
        "TUSD",
        "USDP",
        "GUSD",
        "FRAX",
        "LUSD",
        "USDD",
        "USDS",
        "RLUSD",
        "BUSD",
        "USTC",
        "EURC",
        "EURT",
        "XSGD",
        "ZUSD",
        "USDJ",
        "UST",
        "USD1",
    }
)

# CMC-тикер → база на BingX. Как в тест стратегии/cmc_universe.py.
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

_lock = threading.Lock()
_last_stable_filtered = 0


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(str(raw).strip())
    except ValueError:
        return default


def universe_cache_ttl_hours() -> int:
    return max(1, _env_int("UNIVERSE_CACHE_TTL_HOURS", 336))


def universe_cache_ttl_ms() -> int:
    return universe_cache_ttl_hours() * 3600 * 1000


def _cmc_api_key() -> str:
    return str(os.getenv("CMC_API_KEY") or "").strip()


def cmc_api_key_set() -> bool:
    return bool(_cmc_api_key())


def last_stable_filtered_count() -> int:
    return int(_last_stable_filtered)


def _now_ms(now_ms: int | None = None) -> int:
    if now_ms is not None:
        return int(now_ms)
    return int(time.time() * 1000)


def _format_cache_date(updated_at_ms: int) -> str:
    dt = datetime.fromtimestamp(int(updated_at_ms) / 1000, tz=timezone.utc)
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def load_universe_cache(path: Path | None = None) -> dict:
    """Читает кэш. Битый JSON или неверный формат → {}."""
    p = path or UNIVERSE_CACHE_PATH
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    symbols_raw = raw.get("symbols")
    if not isinstance(symbols_raw, list):
        return {}
    symbols: list[str] = []
    seen: set[str] = set()
    for item in symbols_raw:
        sym = str(item).strip()
        if not sym or sym in seen:
            continue
        seen.add(sym)
        symbols.append(sym)
    try:
        updated = int(raw.get("updated_at_ms"))
    except (TypeError, ValueError):
        return {}
    return {"symbols": symbols, "updated_at_ms": updated}


def save_universe_cache(
    symbols: list[str],
    updated_at_ms: int | None = None,
    path: Path | None = None,
) -> dict:
    """Атомарная запись: tmp + os.replace."""
    p = path or UNIVERSE_CACHE_PATH
    payload = {
        "symbols": [str(s) for s in symbols],
        "updated_at_ms": _now_ms(updated_at_ms),
    }
    with _lock:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, p)
    return payload


def clear_universe_cache(path: Path | None = None) -> None:
    """Удаляет кэш (для force refresh снаружи, если нужно)."""
    p = path or UNIVERSE_CACHE_PATH
    with _lock:
        try:
            if p.exists():
                p.unlink()
        except OSError as exc:
            print(f"[warn] universe: не удалось удалить кэш: {exc}")


def _tags_have_stablecoin(tags) -> bool:
    if not isinstance(tags, list):
        return False
    for tag in tags:
        if isinstance(tag, str) and tag.strip().lower() == "stablecoin":
            return True
        if isinstance(tag, dict):
            name = str(tag.get("slug") or tag.get("name") or "").strip().lower()
            if name == "stablecoin":
                return True
    return False


def _is_stablecoin(symbol: str, tags=None) -> bool:
    sym = str(symbol or "").strip().upper()
    if not sym:
        return False
    if sym in STABLECOIN_SYMBOLS:
        return True
    if tags is None:
        return False
    return _tags_have_stablecoin(tags)


def fetch_top200_symbols() -> list[str] | None:
    """
    Топ-200 CMC без стейблкоинов (тикеры BTC, ETH, ...).
    Нет ключа / сеть / не 200 → None.
    """
    key = _cmc_api_key()
    if not key:
        print("[warn] universe: CMC_API_KEY не задан")
        return None
    try:
        resp = requests.get(
            CMC_LISTINGS_URL,
            params={"limit": CMC_TOP_LIMIT, "convert": "USD"},
            headers={
                "X-CMC_PRO_API_KEY": key,
                "Accept": "application/json",
            },
            timeout=20,
        )
    except requests.RequestException as exc:
        print(f"[warn] universe: CMC недоступен: {exc}")
        return None
    if getattr(resp, "status_code", None) != 200:
        print(f"[warn] universe: CMC HTTP {getattr(resp, 'status_code', '?')}")
        return None
    try:
        payload = resp.json()
    except (TypeError, ValueError) as exc:
        print(f"[warn] universe: CMC ответ не JSON: {exc}")
        return None
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        print("[warn] universe: CMC ответ без data")
        return None

    global _last_stable_filtered
    kept: list[str] = []
    seen: set[str] = set()
    skipped: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        sym = str(row.get("symbol") or "").strip().upper()
        if not sym or sym in seen:
            continue
        seen.add(sym)
        tags = row.get("tags") if "tags" in row else None
        if _is_stablecoin(sym, tags):
            skipped.append(sym)
            continue
        kept.append(sym)
    _last_stable_filtered = len(skipped)
    if skipped:
        shown = ", ".join(skipped[:8])
        print(f"[info] universe: отфильтровано {len(skipped)} стейблкоинов ({shown})")
    return kept


def map_cmc_to_bingx(cmc_symbols: list[str], bingx_symbols: set[str]) -> list[str]:
    """CMC-тикеры → пары BingX. Нет пары на BingX — пропуск. Стейблы не маппим."""
    available = set(bingx_symbols or ())
    out: list[str] = []
    seen: set[str] = set()
    for raw in cmc_symbols or []:
        sym = str(raw or "").strip().upper()
        if not sym or sym in STABLECOIN_SYMBOLS:
            continue
        bases: list[str] = []
        alias = BINGX_ALIASES.get(sym)
        if alias:
            bases.append(alias)
        bases.append(sym)
        bases.append(f"1000{sym}")
        chosen = None
        for base in bases:
            pair = f"{base}/USDT:USDT"
            if pair in available:
                chosen = pair
                break
        if chosen is None or chosen in seen:
            continue
        seen.add(chosen)
        out.append(chosen)
    return out


def _cache_is_fresh(cache: dict, now_ms: int) -> bool:
    if not cache or "symbols" not in cache or "updated_at_ms" not in cache:
        return False
    try:
        updated = int(cache["updated_at_ms"])
    except (TypeError, ValueError):
        return False
    return (now_ms - updated) < universe_cache_ttl_ms()


def get_top200_bingx_symbols(
    bingx_symbols: set[str],
    force_refresh: bool = False,
    *,
    path: Path | None = None,
    now_ms: int | None = None,
) -> list[str] | None:
    """
    BingX-символы top200 без стейблов.
    Свежий кэш возвращается без запроса к CMC.
    CMC недоступен: старый кэш, иначе None.
    """
    now = _now_ms(now_ms)
    cache = load_universe_cache(path)
    if (
        not force_refresh
        and _cache_is_fresh(cache, now)
        and isinstance(cache.get("symbols"), list)
    ):
        return list(cache["symbols"])

    cmc_symbols = fetch_top200_symbols()
    if cmc_symbols is None:
        if cache.get("symbols"):
            print(
                "[warn] universe: CMC недоступен, использую кэш от "
                f"{_format_cache_date(int(cache['updated_at_ms']))}"
            )
            return list(cache["symbols"])
        print("[warn] universe: CMC недоступен, кэша нет — работаю в all")
        return None

    mapped = map_cmc_to_bingx(cmc_symbols, set(bingx_symbols or ()))
    save_universe_cache(mapped, updated_at_ms=now, path=path)
    return mapped


def refresh_universe_from_cmc(
    bingx_symbols: set[str],
    *,
    path: Path | None = None,
    now_ms: int | None = None,
) -> list[str] | None:
    """
    Принудительно обновить кэш из CMC.
    При ошибке CMC кэш не меняется, возвращается None.
    """
    cmc_symbols = fetch_top200_symbols()
    if cmc_symbols is None:
        print("[warn] universe: CMC недоступен, кэш не изменён")
        return None
    mapped = map_cmc_to_bingx(cmc_symbols, set(bingx_symbols or ()))
    save_universe_cache(mapped, updated_at_ms=_now_ms(now_ms), path=path)
    return mapped
