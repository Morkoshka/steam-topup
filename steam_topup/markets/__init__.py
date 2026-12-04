"""Market adapters. Each market is one module implementing markets.base.Market."""

import httpx

from steam_topup.config import Config
from steam_topup.markets.avan import Avan
from steam_topup.markets.base import Market
from steam_topup.markets.lisskins import LisSkins

ADAPTERS = {"lisskins": LisSkins, "avan": Avan}


def enabled(config: Config, http: httpx.AsyncClient) -> list[Market]:
    """Adapters of the markets switched on in the config."""
    return [ADAPTERS[mid](m, http) for mid, m in config.markets.items() if m.enabled and mid in ADAPTERS]
