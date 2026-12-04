"""The owner's Steam profile: a link or an id from the /start wizard to a SteamID64.

Accepted: https://steamcommunity.com/profiles/7656119..., https://steamcommunity.com/id/<name>, a bare SteamID64 or
a bare custom name. A custom name is resolved through the profile's public XML, no Web API key needed.
"""

import re
import xml.etree.ElementTree as ET

import httpx

from steam_topup.steam.client import HEADERS

BASE_URL = "https://steamcommunity.com"
_ID64 = re.compile(r"7656119\d{10}")
_PROFILES = re.compile(r"(?:https?://)?(?:www\.)?steamcommunity\.com/profiles/(\d+)/?", re.IGNORECASE)
_VANITY_URL = re.compile(r"(?:https?://)?(?:www\.)?steamcommunity\.com/id/([\w-]+)/?", re.IGNORECASE)
_VANITY = re.compile(r"[\w-]{2,32}")


class ProfileError(ValueError):
    pass


def parse(text: str) -> tuple[str, str]:
    """("id64", "7656119...") or ("vanity", "name"); ProfileError when it looks like neither."""
    text = text.strip().split("?")[0]
    if _ID64.fullmatch(text):
        return "id64", text
    if m := _PROFILES.fullmatch(text):
        if not _ID64.fullmatch(m[1]):
            raise ProfileError(f"not a SteamID64: {m[1]}")
        return "id64", m[1]
    if m := _VANITY_URL.fullmatch(text):
        return "vanity", m[1]
    if _VANITY.fullmatch(text):
        return "vanity", text
    raise ProfileError(f"not a Steam profile link: {text!r}")


def parse_profile_xml(content: bytes) -> str:
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        raise ProfileError("Steam answered with something other than a profile") from None
    id64 = root.findtext("steamID64")
    if id64 and _ID64.fullmatch(id64.strip()):
        return id64.strip()
    error = root.findtext("error")
    raise ProfileError(error.strip() if error else "no SteamID64 in the profile")


async def resolve(http: httpx.AsyncClient, text: str, base_url: str = BASE_URL) -> str:
    """SteamID64 of a profile link, id or custom name."""
    kind, value = parse(text)
    if kind == "id64":
        return value
    try:
        response = await http.get(f"{base_url}/id/{value}/", params={"xml": 1}, headers=HEADERS, timeout=20)
    except httpx.HTTPError as e:
        raise ProfileError(f"Steam did not answer: {e}") from None
    if response.status_code != 200:
        raise ProfileError(f"Steam answered HTTP {response.status_code}")
    return parse_profile_xml(response.content)


def profile_url(id64: str) -> str:
    return f"{BASE_URL}/profiles/{id64}"
