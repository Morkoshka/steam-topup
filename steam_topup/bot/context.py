"""What every handler gets: `app` (shared objects), `cfg` (config with /settings applied), `tr` (texts)."""

import asyncio
import sqlite3
from dataclasses import dataclass, field

import httpx

from steam_topup import settings
from steam_topup.config import Config
from steam_topup.steam.market import SteamMarket


@dataclass
class App:
    config: Config  # config.toml and .env; handlers use `cfg`, the one with the stored settings applied
    conn: sqlite3.Connection
    steam: SteamMarket  # shares the request queue with the scheduler
    http: httpx.AsyncClient
    owner_id: int
    plan_lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # one plan at a time: they share Steam's limits

    def cfg(self) -> Config:
        return settings.effective(self.config, self.conn)
