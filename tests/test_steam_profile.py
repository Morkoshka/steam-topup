import asyncio

import httpx
import pytest

from steam_topup.steam import profile

ID = "76561197960287930"


@pytest.mark.parametrize(
    "text, expected",
    [
        (ID, ("id64", ID)),
        (f"https://steamcommunity.com/profiles/{ID}/", ("id64", ID)),
        (f"steamcommunity.com/profiles/{ID}", ("id64", ID)),
        (f" https://steamcommunity.com/profiles/{ID}?l=russian ", ("id64", ID)),
        ("https://steamcommunity.com/id/gabelogannewell/", ("vanity", "gabelogannewell")),
        ("http://www.steamcommunity.com/id/some-name", ("vanity", "some-name")),
        ("gabelogannewell", ("vanity", "gabelogannewell")),
    ],
)
def test_parse(text, expected):
    assert profile.parse(text) == expected


@pytest.mark.parametrize(
    "text", ["", "https://steamcommunity.com/profiles/123", "https://example.com/id/x", "two words", "a"]
)
def test_parse_rejects(text):
    with pytest.raises(profile.ProfileError):
        profile.parse(text)


XML = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<profile><steamID64>{ID}</steamID64><steamID><![CDATA[Rabscuttle]]></steamID></profile>"""
NOT_FOUND = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<response><error><![CDATA[The specified profile could not be found.]]></error></response>"""


def resolve(text, answer: str, status=200):
    seen = []

    def handler(request):
        seen.append(request.url)
        return httpx.Response(status, text=answer)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await profile.resolve(http, text)

    return asyncio.run(run()), seen


def test_resolve_a_custom_name():
    id64, seen = resolve("https://steamcommunity.com/id/gabelogannewell", XML)
    assert id64 == ID
    assert str(seen[0]) == "https://steamcommunity.com/id/gabelogannewell/?xml=1"


def test_resolve_an_id_needs_no_request():
    id64, seen = resolve(ID, "")
    assert id64 == ID and seen == []


def test_resolve_errors():
    with pytest.raises(profile.ProfileError, match="could not be found"):
        resolve("nobody-here", NOT_FOUND)
    with pytest.raises(profile.ProfileError, match="HTTP 429"):
        resolve("somebody", "", status=429)
    with pytest.raises(profile.ProfileError, match="other than a profile"):
        resolve("somebody", "<html>")
