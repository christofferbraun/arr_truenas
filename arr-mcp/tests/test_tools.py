import json

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from arr_mcp.arr import ArrClient
from arr_mcp.server import build_server
from tests.conftest import RADARR_KEY, SONARR_KEY, Recorder, arr_client, make_settings

PROFILES = [{"id": 4, "name": "HD-1080p"}, {"id": 1, "name": "Any"}]
SONARR_ROOTS = [
    {"path": "/tv", "accessible": True, "freeSpace": 1024**3},
    {"path": "/anime", "accessible": True, "freeSpace": 2 * 1024**3},
]
RADARR_ROOTS = [{"path": "/movies", "accessible": True, "freeSpace": 5 * 1024**3}]

MATRIX = {
    "title": "The Matrix",
    "year": 1999,
    "tmdbId": 603,
    "overview": "A hacker learns the world is a simulation.",
    "status": "released",
    "id": 0,
}
OFFICE = {
    "title": "The Office",
    "year": 2005,
    "tvdbId": 73244,
    "overview": "A mockumentary about office workers.",
    "status": "ended",
    "seriesType": "standard",
    "network": "NBC",
    "id": 0,
    "seasons": [{"seasonNumber": 1, "monitored": False}],
}
COWBOY = {
    "title": "Cowboy Bebop",
    "year": 1998,
    "tvdbId": 76885,
    "overview": "Bounty hunters in space.",
    "status": "ended",
    "seriesType": "anime",
    "id": 0,
}


def route(table: dict[tuple[str, str], object]):
    def handler(request: httpx.Request) -> httpx.Response:
        key = (request.method, request.url.path)
        if key not in table:
            return httpx.Response(404, json={"message": f"unexpected {key}"})
        body = table[key]
        if callable(body):
            body = body(request)
        return httpx.Response(200, json=body)

    return handler


def stack(sonarr_routes: dict, radarr_routes: dict):
    sonarr_rec = Recorder(route(sonarr_routes))
    radarr_rec = Recorder(route(radarr_routes))
    sonarr = arr_client("Sonarr", "http://sonarr.test", SONARR_KEY, sonarr_rec)
    radarr = arr_client("Radarr", "http://radarr.test", RADARR_KEY, radarr_rec)
    server = build_server(make_settings(), sonarr, radarr)
    return server, sonarr_rec, radarr_rec, sonarr, radarr


async def call(server, name: str, arguments: dict):
    result = await server.call_tool(name, arguments)
    assert result.structured_content is not None, result
    return result.structured_content


async def test_api_key_is_a_header_not_a_url() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[])

    client = ArrClient(
        "Sonarr",
        "http://sonarr.test",
        SONARR_KEY,
        client=httpx.AsyncClient(base_url="http://sonarr.test", transport=httpx.MockTransport(handler)),
    )
    await client.get("/api/v3/series/lookup", {"term": "test"})
    assert seen[0].headers["x-api-key"] == SONARR_KEY
    assert "apikey" not in str(seen[0].url)
    await client.aclose()


async def test_search_movies_marks_library() -> None:
    library = dict(MATRIX, id=12, monitored=True)
    server, _sonarr, _radarr, sonarr, radarr = stack(
        {},
        {("GET", "/api/v3/movie/lookup"): [MATRIX, library | {"title": "The Matrix Reloaded", "tmdbId": 604, "year": 2003}]},
    )
    try:
        body = await call(server, "search_movies", {"query": "matrix"})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert body["results"][0]["in_library"] is False
    assert body["results"][0]["tmdb_id"] == 603
    assert body["results"][1]["in_library"] is True
    assert "simulation" in body["results"][0]["overview"]


async def test_add_movie_posts_defaults_and_skips_duplicates() -> None:
    posted: list[dict] = []

    def capture(request: httpx.Request) -> dict:
        posted.append(json.loads(request.content))
        return {"id": 9, "title": "The Matrix"}

    server, _s, radarr_rec, sonarr, radarr = stack(
        {},
        {
            ("GET", "/api/v3/movie/lookup"): [MATRIX],
            ("GET", "/api/v3/qualityprofile"): PROFILES,
            ("GET", "/api/v3/rootfolder"): RADARR_ROOTS,
            ("POST", "/api/v3/movie"): capture,
        },
    )
    try:
        added = await call(server, "add_movie", {"tmdb_id": 603})
        assert added["added"] is True
        assert added["search_started"] is True
        assert added["root_folder"] == "/movies"
        assert added["quality_profile"] == "Any"
        body = posted[0]
        assert body["tmdbId"] == 603
        assert body["qualityProfileId"] == 1
        assert body["rootFolderPath"] == "/movies"
        assert body["monitored"] is True
        assert body["addOptions"] == {"searchForMovie": True, "monitor": "movieOnly"}
        assert "id" not in body
        assert radarr_rec.requests[-1].headers["x-api-key"] == RADARR_KEY
    finally:
        await sonarr.aclose()
        await radarr.aclose()

    server, _s, _r, sonarr, radarr = stack(
        {},
        {
            ("GET", "/api/v3/movie/lookup"): [dict(MATRIX, id=9)],
            ("GET", "/api/v3/qualityprofile"): PROFILES,
            ("GET", "/api/v3/rootfolder"): RADARR_ROOTS,
        },
    )
    try:
        again = await call(server, "add_movie", {"tmdb_id": 603})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert again["already_in_library"] is True
    assert again["added"] is False
    assert again["search_started"] is False


async def test_add_series_anime_uses_anime_root_and_future_monitor() -> None:
    posted: list[dict] = []

    def capture(request: httpx.Request) -> dict:
        posted.append(json.loads(request.content))
        return {"id": 3}

    server, sonarr_rec, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/series/lookup"): [COWBOY],
            ("GET", "/api/v3/qualityprofile"): PROFILES,
            ("GET", "/api/v3/rootfolder"): SONARR_ROOTS,
            ("POST", "/api/v3/series"): capture,
        },
        {},
    )
    try:
        added = await call(
            server,
            "add_series",
            {"tvdb_id": 76885, "anime": True, "monitor": "future", "quality_profile": "HD-1080p"},
        )
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert added["added"] is True
    assert added["series_type"] == "anime"
    assert added["root_folder"] == "/anime"
    assert added["monitor"] == "future"
    assert added["quality_profile"] == "HD-1080p"
    body = posted[0]
    assert body["tvdbId"] == 76885
    assert body["seriesType"] == "anime"
    assert body["rootFolderPath"] == "/anime"
    assert body["qualityProfileId"] == 4
    assert body["addOptions"] == {"searchForMissingEpisodes": True, "monitor": "future"}
    assert sonarr_rec.requests[0].headers["x-api-key"] == SONARR_KEY


async def test_add_series_default_is_tv_all_and_search() -> None:
    posted: list[dict] = []

    def capture(request: httpx.Request) -> dict:
        posted.append(json.loads(request.content))
        return {"id": 4}

    server, _s, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/series/lookup"): [OFFICE],
            ("GET", "/api/v3/qualityprofile"): PROFILES,
            ("GET", "/api/v3/rootfolder"): SONARR_ROOTS,
            ("POST", "/api/v3/series"): capture,
        },
        {},
    )
    try:
        added = await call(server, "add_series", {"tvdb_id": 73244, "search": False})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert added["root_folder"] == "/tv"
    assert added["series_type"] == "standard"
    assert added["monitor"] == "all"
    assert added["search_started"] is False
    assert posted[0]["addOptions"]["searchForMissingEpisodes"] is False
    assert posted[0]["addOptions"]["monitor"] == "all"


async def test_unknown_profile_and_missing_root() -> None:
    server, _s, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/series/lookup"): [OFFICE],
            ("GET", "/api/v3/qualityprofile"): PROFILES,
            ("GET", "/api/v3/rootfolder"): SONARR_ROOTS,
        },
        {},
    )
    try:
        with pytest.raises(ToolError, match="No quality profile"):
            await call(server, "add_series", {"tvdb_id": 73244, "quality_profile": "4K"})
        with pytest.raises(ToolError, match="/does-not-exist"):
            await call(server, "add_series", {"tvdb_id": 73244, "root_folder": "/does-not-exist"})
    finally:
        await sonarr.aclose()
        await radarr.aclose()


async def test_profiles_roots_queue_and_calendar() -> None:
    server, _s, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/qualityprofile"): PROFILES,
            ("GET", "/api/v3/rootfolder"): SONARR_ROOTS,
            ("GET", "/api/v3/queue"): {
                "totalRecords": 1,
                "records": [
                    {
                        "seriesId": 5,
                        "title": "Show.S01E02",
                        "status": "downloading",
                        "trackedDownloadStatus": "ok",
                        "trackedDownloadState": "downloading",
                        "size": 1000,
                        "sizeleft": 250,
                        "timeleft": "00:05:00",
                        "indexer": "1337x",
                        "protocol": "torrent",
                        "series": {"title": "The Office", "tvdbId": 73244},
                        "episode": {"title": "Diversity Day", "seasonNumber": 1, "episodeNumber": 2},
                    }
                ],
            },
            ("GET", "/api/v3/calendar"): [
                {
                    "title": "The Coup",
                    "seasonNumber": 1,
                    "episodeNumber": 3,
                    "airDateUtc": "2026-12-20T01:00:00Z",
                    "hasFile": False,
                    "monitored": True,
                    "series": {"title": "The Office", "tvdbId": 73244},
                }
            ],
        },
        {
            ("GET", "/api/v3/qualityprofile"): PROFILES,
            ("GET", "/api/v3/rootfolder"): RADARR_ROOTS,
            ("GET", "/api/v3/queue"): {"totalRecords": 0, "records": []},
            ("GET", "/api/v3/calendar"): [
                {
                    "title": "Upcoming",
                    "year": 2026,
                    "tmdbId": 1,
                    "hasFile": False,
                    "monitored": True,
                    "digitalRelease": "2026-12-18T00:00:00Z",
                }
            ],
        },
    )
    try:
        profiles = await call(server, "list_quality_profiles", {})
        assert profiles["sonarr"][0]["name"] == "HD-1080p"
        assert profiles["radarr"][1]["name"] == "Any"
        roots = await call(server, "list_root_folders", {"source": "sonarr"})
        assert [folder["path"] for folder in roots["sonarr"]] == ["/tv", "/anime"]
        assert roots["radarr"] is None
        assert roots["sonarr"][0]["free_space"] == "1.0 GiB"
        queue = await call(server, "get_queue", {})
        assert queue["items"][0]["title"] == "The Office S01E02 Diversity Day"
        assert queue["items"][0]["progress_percent"] == 75.0
        assert queue["items"][0]["time_left"] == "00:05:00"
        calendar = await call(server, "get_calendar", {"days": 7})
        titles = [entry["title"] for entry in calendar["entries"]]
        assert "The Office" in titles
        assert "Upcoming (2026)" in titles
    finally:
        await sonarr.aclose()
        await radarr.aclose()


async def test_title_status_series_and_ambiguous_movie() -> None:
    series = dict(
        OFFICE,
        id=5,
        monitored=True,
        path="/tv/The Office",
        rootFolderPath="/tv",
        statistics={
            "episodeFileCount": 8,
            "episodeCount": 10,
            "totalEpisodeCount": 12,
            "sizeOnDisk": 5 * 1024**3,
            "percentOfEpisodes": 80,
        },
    )
    server, _s, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/series/lookup"): [series],
            ("GET", "/api/v3/series/5"): series,
            ("GET", "/api/v3/queue"): {
                "records": [
                    {
                        "seriesId": 5,
                        "status": "queued",
                        "size": 100,
                        "sizeleft": 100,
                        "series": {"title": "The Office"},
                        "episode": {"seasonNumber": 2, "episodeNumber": 1, "title": "The Dundies"},
                    },
                    {
                        "seriesId": 9,
                        "status": "downloading",
                        "size": 100,
                        "sizeleft": 0,
                        "series": {"title": "Other"},
                        "episode": {"seasonNumber": 1, "episodeNumber": 1, "title": "Pilot"},
                    },
                ]
            },
        },
        {
            ("GET", "/api/v3/movie/lookup"): [
                MATRIX,
                dict(MATRIX, title="The Matrix Reloaded", tmdbId=604, year=2003),
            ]
        },
    )
    try:
        status = await call(server, "get_title_status", {"kind": "series", "tvdb_id": 73244})
        assert status["in_library"] is True
        assert status["episode_file_count"] == 8
        assert status["episode_count"] == 10
        assert status["percent_of_episodes"] == 80
        assert status["size"] == "5.0 GiB"
        assert len(status["queue"]) == 1
        assert "Dundies" in status["queue"][0]["title"]
        ambiguous = await call(server, "get_title_status", {"kind": "movie", "title": "matrix"})
        assert ambiguous["ambiguous"] is True
        assert len(ambiguous["candidates"]) == 2
    finally:
        await sonarr.aclose()
        await radarr.aclose()


async def test_unreachable_arr_is_a_tool_error() -> None:
    def explode(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    server, _s, _r, sonarr, radarr = stack({}, {("GET", "/api/v3/movie/lookup"): explode})
    try:
        with pytest.raises(ToolError, match="Could not reach Radarr"):
            await call(server, "search_movies", {"query": "matrix"})
    finally:
        await sonarr.aclose()
        await radarr.aclose()


async def test_one_down_app_does_not_hide_the_other_queue() -> None:
    def explode(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    server, _s, _r, sonarr, radarr = stack(
        {("GET", "/api/v3/queue"): explode},
        {("GET", "/api/v3/queue"): {"records": []}},
    )
    try:
        queue = await call(server, "get_queue", {})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert queue["items"] == []
    assert any("Sonarr" in error for error in queue["errors"])
