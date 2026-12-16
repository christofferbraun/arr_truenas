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
        assert queue["items"][0]["status"] == "downloading"
        assert queue["items"][0]["tracked_download_state"] == "downloading"
        assert queue["items"][0]["stalled"] is False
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
        seasons=[
            {
                "seasonNumber": 1,
                "monitored": True,
                "statistics": {"totalEpisodeCount": 6, "episodeCount": 6, "episodeFileCount": 6},
            },
            {
                "seasonNumber": 2,
                "monitored": False,
                "statistics": {"totalEpisodeCount": 22, "episodeCount": 22, "episodeFileCount": 2},
            },
        ],
    )
    server, _s, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/series/lookup"): [series],
            ("GET", "/api/v3/series/5"): series,
            ("GET", "/api/v3/episode"): [],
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
        assert status["seasons"] == [
            {
                "season_number": 1,
                "episode_count": 6,
                "episode_file_count": 6,
                "monitored": True,
                "unmonitored_episodes": [],
            },
            {
                "season_number": 2,
                "episode_count": 22,
                "episode_file_count": 2,
                "monitored": False,
                "unmonitored_episodes": [],
            },
        ]
        assert status["next_airing"] is None
        assert len(status["queue"]) == 1
        assert "Dundies" in status["queue"][0]["title"]
        ambiguous = await call(server, "get_title_status", {"kind": "movie", "title": "matrix"})
        assert ambiguous["ambiguous"] is True
        assert len(ambiguous["candidates"]) == 2
    finally:
        await sonarr.aclose()
        await radarr.aclose()


async def test_series_status_lists_unmonitored_episodes_and_next_airing() -> None:
    series = dict(
        OFFICE,
        title="Blue Box",
        year=2024,
        tvdbId=429934,
        id=8,
        monitored=True,
        seriesType="anime",
        statistics={"episodeFileCount": 0, "episodeCount": 35, "totalEpisodeCount": 37},
        seasons=[
            {
                "seasonNumber": 2,
                "monitored": True,
                "statistics": {"totalEpisodeCount": 37, "episodeCount": 35, "episodeFileCount": 0},
            }
        ],
    )
    episodes = [
        {
            "seasonNumber": 2,
            "episodeNumber": 12,
            "title": "Skipped",
            "airDateUtc": "2001-01-01T00:00:00Z",
            "monitored": False,
        },
        {
            "seasonNumber": 2,
            "episodeNumber": 1,
            "title": "Already aired",
            "airDateUtc": "2001-01-02T00:00:00Z",
            "monitored": True,
        },
        {
            "seasonNumber": 2,
            "episodeNumber": 36,
            "title": "Not monitored yet",
            "airDate": "2099-01-01",
            "monitored": False,
        },
        {
            "seasonNumber": 2,
            "episodeNumber": 37,
            "title": "Later",
            "airDateUtc": "2099-06-01T00:00:00Z",
            "monitored": True,
        },
    ]
    server, sonarr_rec, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/series/lookup"): [series],
            ("GET", "/api/v3/series/8"): series,
            ("GET", "/api/v3/episode"): episodes,
            ("GET", "/api/v3/queue"): {"records": []},
        },
        {},
    )
    try:
        status = await call(server, "get_title_status", {"kind": "series", "tvdb_id": 429934})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    season = status["seasons"][0]
    assert season["episode_count"] == 37
    assert [episode["episode_number"] for episode in season["unmonitored_episodes"]] == [12, 36]
    assert season["unmonitored_episodes"][0] == {
        "season_number": 2,
        "episode_number": 12,
        "title": "Skipped",
        "air_date": "2001-01-01T00:00:00Z",
        "monitored": False,
    }
    assert season["unmonitored_episodes"][1]["title"] == "Not monitored yet"
    assert season["unmonitored_episodes"][1]["air_date"] == "2099-01-01"
    assert status["next_airing"]["episode_number"] == 36
    assert status["next_airing"]["monitored"] is False
    assert "2 episodes are not monitored" in status["message"]
    assert "S02E36" in status["message"]
    episode_get = next(request for request in sonarr_rec.requests if request.url.path == "/api/v3/episode")
    assert episode_get.url.params["seriesId"] == "8"


async def test_series_status_keeps_the_series_when_episode_list_fails() -> None:
    series = dict(OFFICE, id=5, monitored=True, statistics={"episodeFileCount": 1, "episodeCount": 6})
    server, _s, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/series/lookup"): [series],
            ("GET", "/api/v3/series/5"): series,
            ("GET", "/api/v3/queue"): {"records": []},
        },
        {},
    )
    try:
        status = await call(server, "get_title_status", {"kind": "series", "tvdb_id": 73244})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert status["in_library"] is True
    assert status["episode_count"] == 6
    assert status["seasons"][0]["unmonitored_episodes"] == []
    assert status["next_airing"] is None
    assert "GET /api/v3/episode" in status["message"]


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


SHOW = dict(
    OFFICE,
    seasons=[
        {"seasonNumber": 0, "monitored": False, "statistics": {"totalEpisodeCount": 3, "episodeFileCount": 0}},
        {"seasonNumber": 1, "monitored": False, "statistics": {"episodeCount": 6, "episodeFileCount": 0}},
        {"seasonNumber": 2, "monitored": False, "statistics": {"totalEpisodeCount": 22, "episodeFileCount": 0}},
    ],
)


def commands(recorder: Recorder) -> list[dict]:
    bodies = []
    for request in recorder.requests:
        if request.method == "POST" and request.url.path == "/api/v3/command":
            bodies.append(json.loads(request.content))
    return bodies


async def test_search_series_includes_season_episode_counts() -> None:
    server, _s, _r, sonarr, radarr = stack(
        {("GET", "/api/v3/series/lookup"): [SHOW]},
        {},
    )
    try:
        body = await call(server, "search_series", {"query": "office"})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    seasons = body["results"][0]["seasons"]
    assert [season["season_number"] for season in seasons] == [0, 1, 2]
    assert seasons[0]["episode_count"] == 3
    assert seasons[1]["episode_count"] == 6
    assert seasons[2]["episode_count"] == 22


async def test_add_series_selected_seasons_are_monitored_and_searched() -> None:
    posted: list[dict] = []

    def capture(request: httpx.Request) -> dict:
        posted.append(json.loads(request.content))
        return {"id": 11, "title": "The Office"}

    def command(_request: httpx.Request) -> dict:
        return {"name": "SeasonSearch"}

    server, sonarr_rec, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/series/lookup"): [SHOW],
            ("GET", "/api/v3/qualityprofile"): PROFILES,
            ("GET", "/api/v3/rootfolder"): SONARR_ROOTS,
            ("POST", "/api/v3/series"): capture,
            ("POST", "/api/v3/command"): command,
        },
        {},
    )
    try:
        added = await call(server, "add_series", {"tvdb_id": 73244, "seasons": [2, 2], "monitor": "future"})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert added["added"] is True
    assert added["monitor"] == "selected"
    assert added["seasons_monitored"] == [2]
    assert added["search_started"] is True
    assert added["root_folder"] == "/tv"
    body = posted[0]
    assert body["addOptions"] == {"searchForMissingEpisodes": False, "monitor": "skip"}
    assert body["seasons"] == [
        {"seasonNumber": 0, "monitored": False},
        {"seasonNumber": 1, "monitored": False},
        {"seasonNumber": 2, "monitored": True},
    ]
    assert commands(sonarr_rec) == [{"name": "SeasonSearch", "seriesId": 11, "seasonNumber": 2}]


async def test_add_series_selected_seasons_can_skip_search() -> None:
    server, sonarr_rec, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/series/lookup"): [SHOW],
            ("GET", "/api/v3/qualityprofile"): PROFILES,
            ("GET", "/api/v3/rootfolder"): SONARR_ROOTS,
            ("POST", "/api/v3/series"): {"id": 11},
        },
        {},
    )
    try:
        added = await call(server, "add_series", {"tvdb_id": 73244, "seasons": [1], "search": False})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert added["search_started"] is False
    assert added["seasons_monitored"] == [1]
    assert commands(sonarr_rec) == []


async def test_add_series_rejects_unknown_or_empty_seasons() -> None:
    server, sonarr_rec, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/series/lookup"): [SHOW],
            ("GET", "/api/v3/qualityprofile"): PROFILES,
            ("GET", "/api/v3/rootfolder"): SONARR_ROOTS,
        },
        {},
    )
    try:
        with pytest.raises(ToolError, match="not on this series"):
            await call(server, "add_series", {"tvdb_id": 73244, "seasons": [9]})
        with pytest.raises(ToolError, match="seasons is empty"):
            await call(server, "add_series", {"tvdb_id": 73244, "seasons": []})
        assert not any(request.method == "POST" for request in sonarr_rec.requests)
    finally:
        await sonarr.aclose()
        await radarr.aclose()


async def test_add_series_existing_show_points_at_season_tool() -> None:
    server, _s, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/series/lookup"): [dict(SHOW, id=5)],
            ("GET", "/api/v3/qualityprofile"): PROFILES,
            ("GET", "/api/v3/rootfolder"): SONARR_ROOTS,
        },
        {},
    )
    try:
        added = await call(server, "add_series", {"tvdb_id": 73244, "seasons": [2]})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert added["added"] is False
    assert "monitor_series_seasons" in added["message"]


async def test_monitor_series_seasons_updates_only_requested_seasons() -> None:
    stored = dict(
        SHOW,
        id=5,
        monitored=False,
        statistics={"episodeFileCount": 6},
        seasons=[
            {"seasonNumber": 1, "monitored": True, "statistics": {"episodeFileCount": 6}},
            {"seasonNumber": 2, "monitored": False},
        ],
    )
    put_bodies: list[dict] = []

    def capture(request: httpx.Request) -> dict:
        put_bodies.append(json.loads(request.content))
        return {"id": 5}

    server, sonarr_rec, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/series/lookup"): [stored],
            ("GET", "/api/v3/series/5"): stored,
            ("PUT", "/api/v3/series/5"): capture,
            ("POST", "/api/v3/command"): {"status": "started"},
        },
        {},
    )
    try:
        updated = await call(server, "monitor_series_seasons", {"tvdb_id": 73244, "seasons": [2]})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert updated["search_started"] is True
    assert updated["seasons"] == [2]
    assert put_bodies[0]["monitored"] is True
    assert put_bodies[0]["seasons"] == [
        {"seasonNumber": 1, "monitored": True},
        {"seasonNumber": 2, "monitored": True},
    ]
    assert "statistics" not in put_bodies[0]
    assert commands(sonarr_rec) == [{"name": "SeasonSearch", "seriesId": 5, "seasonNumber": 2}]


async def test_monitor_series_seasons_requires_the_library() -> None:
    server, _s, _r, sonarr, radarr = stack({("GET", "/api/v3/series/lookup"): [SHOW]}, {})
    try:
        with pytest.raises(ToolError, match="not in Sonarr"):
            await call(server, "monitor_series_seasons", {"tvdb_id": 73244, "seasons": [1]})
    finally:
        await sonarr.aclose()
        await radarr.aclose()


def stalled_queue() -> dict:
    return {
        "totalRecords": 3,
        "records": [
            {
                "id": 77,
                "seriesId": 5,
                "episodeId": 99,
                "seasonNumber": 1,
                "status": "warning",
                "trackedDownloadStatus": "warning",
                "trackedDownloadState": "downloading",
                "errorMessage": "qBittorrent stalledDL, no seeds",
                "statusMessages": [
                    {"title": "The.Office.S01E02", "messages": ["qBittorrent stalledDL", "no seeds"]}
                ],
                "size": 1000,
                "sizeleft": 1000,
                "protocol": "torrent",
                "downloadClient": "qBittorrent",
                "series": {"id": 5, "title": "The Office", "tvdbId": 73244},
                "episode": {"id": 99, "title": "Diversity Day", "seasonNumber": 1, "episodeNumber": 2},
            },
            {
                "id": 78,
                "status": "warning",
                "trackedDownloadStatus": "warning",
                "trackedDownloadState": "importPending",
                "errorMessage": "Found matching series via grab history, but release was matched to series by ID",
                "size": 500,
                "sizeleft": 0,
                "series": {"title": "The Office"},
                "episode": {"seasonNumber": 1, "episodeNumber": 3, "title": "Health Care"},
            },
            {
                "id": 79,
                "status": "warning",
                "trackedDownloadStatus": "warning",
                "trackedDownloadState": "downloading",
                "errorMessage": "",
                "statusMessages": [{"title": "qBittorrent", "messages": ["stalledDL"]}],
                "size": 100,
                "sizeleft": 100,
                "downloadClient": "qBittorrent",
                "series": {"title": "The Office"},
                "episode": {"seasonNumber": 2, "episodeNumber": 1, "title": "The Dundies"},
            },
        ],
    }


async def test_get_queue_marks_stalled_downloads() -> None:
    server, sonarr_rec, _r, sonarr, radarr = stack(
        {("GET", "/api/v3/queue"): stalled_queue()},
        {("GET", "/api/v3/queue"): {"records": []}},
    )
    try:
        queue = await call(server, "get_queue", {"source": "sonarr"})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    stalled = queue["items"][0]
    assert stalled["id"] == 77
    assert stalled["status"] == "warning"
    assert stalled["tracked_download_state"] == "downloading"
    assert stalled["error_message"] == "qBittorrent stalledDL, no seeds"
    assert stalled["stalled"] is True
    assert stalled["download_client"] == "qBittorrent"
    assert any("no seeds" in message for message in stalled["status_messages"])
    warning = queue["items"][1]
    assert warning["stalled"] is False
    assert warning["error_message"].startswith("Found matching series")
    message_only = queue["items"][2]
    assert message_only["error_message"] is None
    assert message_only["stalled"] is True
    assert message_only["status_messages"] == ["qBittorrent: stalledDL"]
    query = sonarr_rec.requests[0].url.params
    assert query["includeSeries"] == "true"
    assert query["includeEpisode"] == "true"


async def test_remove_queue_item_can_blocklist_and_search() -> None:
    def removed(_request: httpx.Request) -> dict:
        return {}

    server, sonarr_rec, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/queue"): stalled_queue(),
            ("DELETE", "/api/v3/queue/77"): removed,
            ("POST", "/api/v3/command"): {"name": "EpisodeSearch"},
        },
        {},
    )
    try:
        result = await call(
            server,
            "remove_queue_item",
            {"app": "sonarr", "queue_id": 77, "blocklist": True, "search": True},
        )
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert result["removed"] is True
    assert result["blocklisted"] is True
    assert result["search_started"] is True
    assert "Diversity Day" in result["title"]
    deleted = next(request for request in sonarr_rec.requests if request.method == "DELETE")
    assert deleted.url.params["removeFromClient"] == "true"
    assert deleted.url.params["blocklist"] == "true"
    assert deleted.url.params["skipRedownload"] == "true"
    assert commands(sonarr_rec) == [{"name": "EpisodeSearch", "episodeIds": [99]}]


async def test_remove_queue_item_without_search_does_not_command() -> None:
    server, _s, radarr_rec, sonarr, radarr = stack(
        {},
        {
            ("GET", "/api/v3/queue"): {
                "records": [
                    {
                        "id": 4,
                        "movieId": 12,
                        "status": "warning",
                        "trackedDownloadState": "downloading",
                        "errorMessage": "qBittorrent stalledDL",
                        "size": 100,
                        "sizeleft": 100,
                        "movie": {"id": 12, "title": "The Matrix", "year": 1999},
                    }
                ]
            },
            ("DELETE", "/api/v3/queue/4"): {},
        },
    )
    try:
        result = await call(
            server,
            "remove_queue_item",
            {"app": "radarr", "queue_id": 4, "blocklist": False, "search": False},
        )
        with pytest.raises(ToolError, match="No radarr queue item"):
            await call(server, "remove_queue_item", {"app": "radarr", "queue_id": 99})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert result["removed"] is True
    assert result["search_started"] is False
    assert result["blocklisted"] is False
    assert result["title"] == "The Matrix (1999)"
    assert commands(radarr_rec) == []
    deleted = next(request for request in radarr_rec.requests if request.method == "DELETE")
    assert deleted.url.params["blocklist"] == "false"


async def test_remove_movie_queue_item_searches_again() -> None:
    server, _s, radarr_rec, sonarr, radarr = stack(
        {},
        {
            ("GET", "/api/v3/queue"): {
                "records": [
                    {
                        "id": 4,
                        "movieId": 12,
                        "status": "warning",
                        "trackedDownloadState": "downloading",
                        "errorMessage": "no seeds",
                        "movie": {"title": "The Matrix", "year": 1999},
                    }
                ]
            },
            ("DELETE", "/api/v3/queue/4"): {},
            ("POST", "/api/v3/command"): {"name": "MoviesSearch"},
        },
    )
    try:
        result = await call(
            server,
            "remove_queue_item",
            {"app": "radarr", "queue_id": 4, "blocklist": True, "search": True},
        )
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert result["search_started"] is True
    assert result["blocklisted"] is True
    assert commands(radarr_rec) == [{"name": "MoviesSearch", "movieIds": [12]}]


async def test_remove_queue_item_description_requires_confirmation() -> None:
    server, _s, _r, sonarr, radarr = stack({}, {})
    try:
        tools = await server.list_tools()
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    remove = next(tool for tool in tools if tool.name == "remove_queue_item")
    assert remove.description is not None
    assert "only call after the user explicitly confirms" in remove.description.lower()
    grab = next(tool for tool in tools if tool.name == "grab_release")
    assert grab.description is not None
    assert "only call after the user explicitly confirms" in grab.description.lower()
    releases = next(tool for tool in tools if tool.name == "list_releases")
    assert releases.description is not None
    assert "60" in releases.description


IN_LIBRARY = dict(SHOW, id=5)
RELEASES = [
    {
        "guid": "abc",
        "indexerId": 3,
        "title": "Blue.Box.S01.1080p",
        "indexer": "Nyaa",
        "quality": {"quality": {"name": "WEBDL-1080p"}},
        "size": 1024**3,
        "seeders": 12,
        "leechers": 1,
        "ageHours": 5,
        "approved": True,
        "rejections": [],
        "protocol": "torrent",
    },
    {
        "guid": "def",
        "indexerId": 3,
        "title": "Blue.Box.S01.720p",
        "indexer": "Nyaa",
        "quality": {"quality": {"name": "HDTV-720p"}},
        "size": 500_000_000,
        "seeders": 0,
        "leechers": 2,
        "ageHours": 72,
        "approved": False,
        "rejections": ["Not enough seeders", "Quality profile does not allow HDTV-720p"],
        "protocol": "torrent",
    },
    {
        "guid": "ghi",
        "indexerId": 4,
        "title": "Blue.Box.S01.other",
        "indexer": "AnimeTosho",
        "quality": {"quality": {"name": "WEBDL-1080p"}},
        "size": 800_000_000,
        "seeders": 4,
        "leechers": 0,
        "age": 2,
        "approved": False,
        "rejections": ["Not enough seeders"],
        "protocol": "torrent",
    },
]


async def test_list_releases_summarizes_rejections_and_waits() -> None:
    seen: dict[str, object] = {}
    server, sonarr_rec, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/series/lookup"): [IN_LIBRARY],
            ("GET", "/api/v3/release"): RELEASES,
        },
        {},
    )
    original = sonarr._client.request

    async def spy(method: str, url: httpx.URL | str, **kwargs: object) -> httpx.Response:
        seen["timeout"] = kwargs.get("timeout")
        return await original(method, url, **kwargs)

    sonarr._client.request = spy  # type: ignore[method-assign]
    try:
        body = await call(
            server,
            "list_releases",
            {"kind": "series", "tvdb_id": 73244, "season_number": 1},
        )
        with pytest.raises(ToolError, match="season_number"):
            await call(server, "list_releases", {"kind": "series", "tvdb_id": 73244})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert body["approved_count"] == 1
    assert body["rejected_count"] == 2
    assert body["rejection_reasons"][0] == {"reason": "Not enough seeders", "count": 2}
    assert body["releases"][0]["guid"] == "abc"
    assert body["releases"][0]["approved"] is True
    assert body["releases"][0]["quality"] == "WEBDL-1080p"
    assert body["releases"][0]["seeders"] == 12
    assert body["releases"][0]["age"] == "5.0 hours"
    by_guid = {item["guid"]: item for item in body["releases"]}
    assert by_guid["def"]["age"] == "3.0 days"
    assert by_guid["ghi"]["age_hours"] == 48.0
    assert "rejected" in body["message"].lower() or "approved" in body["message"].lower()
    release_get = next(request for request in sonarr_rec.requests if request.url.path == "/api/v3/release")
    assert release_get.url.params["seriesId"] == "5"
    assert release_get.url.params["seasonNumber"] == "1"
    timeout = seen["timeout"]
    assert timeout is not None
    assert timeout.read >= 60  # type: ignore[attr-defined]


async def test_list_movie_releases_uses_movie_id() -> None:
    server, _s, radarr_rec, sonarr, radarr = stack(
        {},
        {
            ("GET", "/api/v3/movie/lookup"): [dict(MATRIX, id=9)],
            ("GET", "/api/v3/release"): [
                {
                    "guid": "movie-guid",
                    "indexerId": 2,
                    "title": "The.Matrix.1999.1080p",
                    "indexer": "1337x",
                    "quality": {"quality": {"name": "Bluray-1080p"}},
                    "size": 1024**3,
                    "approved": False,
                    "rejections": ["Not a preferred word"],
                    "protocol": "torrent",
                    "ageHours": 10,
                }
            ],
        },
    )
    try:
        body = await call(server, "list_releases", {"kind": "movie", "tmdb_id": 603})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert body["approved_count"] == 0
    assert body["rejected_count"] == 1
    assert body["rejection_reasons"][0]["reason"] == "Not a preferred word"
    assert radarr_rec.requests[-1].url.params["movieId"] == "9"


async def test_indexer_status_includes_anime_category_failures_and_health() -> None:
    server, _s, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/indexer"): [
                {
                    "id": 3,
                    "name": "Nyaa",
                    "implementation": "Nyaa",
                    "protocol": "torrent",
                    "enableRss": True,
                    "enableAutomaticSearch": False,
                    "enableInteractiveSearch": True,
                    "supportsSearch": True,
                    "priority": 25,
                    "fields": [
                        {"name": "categories", "value": [2000, 5070]},
                        {"name": "animeCategories", "value": [5070]},
                        {"name": "enable", "value": True},
                    ],
                }
            ],
            ("GET", "/api/v3/health"): [
                {
                    "source": "IndexerLongTermStatusCheck",
                    "type": "warning",
                    "message": "Indexers unavailable due to failures: Nyaa",
                },
                {"source": "OkCheck", "type": "ok", "message": "All good"},
            ],
        },
        {
            ("GET", "/api/v3/indexer"): [],
            ("GET", "/api/v3/health"): [],
        },
    )
    try:
        body = await call(server, "get_indexer_status", {})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    nyaa = body["sonarr"][0]
    assert nyaa["enable_automatic_search"] is False
    assert nyaa["enable_interactive_search"] is True
    assert nyaa["enable_rss"] is True
    assert nyaa["enabled"] is True
    assert 5070 in nyaa["categories"]
    assert nyaa["anime_categories"] == [5070]
    assert body["source"] == "both"
    assert body["sonarr_failures"] == []
    assert body["radarr_failures"] == []
    assert "indexerstatus" in body["message"]
    assert len(body["sonarr_health"]) == 1
    assert body["sonarr_health"][0]["type"] == "warning"
    assert body["errors"] == []


async def test_indexer_status_sonarr_only_explains_null_radarr() -> None:
    server, sonarr_rec, radarr_rec, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/indexer"): [{"id": 1, "name": "Nyaa", "enableRss": True, "protocol": "torrent"}],
            ("GET", "/api/v3/health"): [],
        },
        {},
    )
    try:
        body = await call(server, "get_indexer_status", {"source": "sonarr"})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert body["source"] == "sonarr"
    assert body["sonarr"][0]["name"] == "Nyaa"
    assert body["sonarr"][0]["enabled"] is True
    assert body["radarr"] is None
    assert "Radarr was not requested" in body["message"]
    assert body["errors"] == []
    assert body["sonarr_failures"] == []
    assert not any(request.url.path == "/api/v3/indexerstatus" for request in sonarr_rec.requests)
    assert radarr_rec.requests == []


async def test_indexer_status_names_failed_endpoint_and_keeps_the_rest() -> None:
    server, _s, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/indexer"): [{"id": 1, "name": "Nyaa", "enableRss": True, "protocol": "torrent"}],
        },
        {
            ("GET", "/api/v3/indexer"): [{"id": 2, "name": "1337x", "enableRss": True, "protocol": "torrent"}],
            ("GET", "/api/v3/health"): [
                {"source": "IndexerStatusCheck", "type": "warning", "message": "Indexers unavailable: 1337x"},
            ],
        },
    )
    try:
        body = await call(server, "get_indexer_status", {})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert body["sonarr"][0]["name"] == "Nyaa"
    assert body["sonarr_health"] == []
    assert body["radarr"][0]["name"] == "1337x"
    assert body["radarr_health"][0]["source"] == "IndexerStatusCheck"
    assert body["errors"] == [
        "Sonarr GET /api/v3/health failed: Sonarr returned HTTP 404: unexpected ('GET', '/api/v3/health')"
    ]


async def test_indexer_list_failure_keeps_health() -> None:
    server, _s, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/health"): [
                {
                    "source": "IndexerStatusCheck",
                    "type": "warning",
                    "message": "Indexers unavailable due to failures",
                }
            ],
        },
        {
            ("GET", "/api/v3/indexer"): [],
            ("GET", "/api/v3/health"): [],
        },
    )
    try:
        body = await call(server, "get_indexer_status", {})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert body["sonarr"] is None
    assert body["sonarr_health"][0]["message"] == "Indexers unavailable due to failures"
    assert body["radarr"] == []
    assert any("GET /api/v3/indexer failed" in error for error in body["errors"])
    assert all("health" not in error for error in body["errors"])


async def test_history_includes_grabs_and_failures() -> None:
    server, sonarr_rec, _r, sonarr, radarr = stack(
        {
            ("GET", "/api/v3/series/lookup"): [IN_LIBRARY],
            ("GET", "/api/v3/history"): {
                "totalRecords": 2,
                "records": [
                    {
                        "eventType": "grabbed",
                        "date": "2026-12-16T01:00:00Z",
                        "sourceTitle": "Blue.Box.S01E01",
                        "quality": {"quality": {"name": "WEBDL-1080p"}},
                        "data": {"indexer": "Nyaa", "downloadClient": "qBittorrent"},
                    },
                    {
                        "eventType": "downloadFailed",
                        "date": "2026-12-16T02:00:00Z",
                        "sourceTitle": "Blue.Box.S01E01",
                        "quality": {"quality": {"name": "WEBDL-1080p"}},
                        "data": {"indexer": "Nyaa", "message": "Aborted by user"},
                    },
                ],
            },
        },
        {},
    )
    try:
        body = await call(server, "get_history", {"kind": "series", "tvdb_id": 73244})
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert body["total_records"] == 2
    assert body["events"][0]["event_type"] == "grabbed"
    assert body["events"][0]["indexer"] == "Nyaa"
    assert body["events"][0]["download_client"] == "qBittorrent"
    assert body["events"][1]["event_type"] == "downloadFailed"
    assert body["events"][1]["reason"] == "Aborted by user"
    assert sonarr_rec.requests[-1].url.params["seriesIds"] == "5"


async def test_grab_release_posts_guid_and_indexer() -> None:
    posted: list[dict] = []

    def capture(request: httpx.Request) -> dict:
        posted.append(json.loads(request.content))
        return {"title": "Blue.Box.S01.1080p", "guid": "abc"}

    server, _s, _r, sonarr, radarr = stack(
        {("POST", "/api/v3/release"): capture},
        {},
    )
    try:
        body = await call(
            server,
            "grab_release",
            {"app": "sonarr", "guid": "abc", "indexer_id": 3},
        )
    finally:
        await sonarr.aclose()
        await radarr.aclose()
    assert body["grabbed"] is True
    assert body["title"] == "Blue.Box.S01.1080p"
    assert posted == [{"guid": "abc", "indexerId": 3}]
