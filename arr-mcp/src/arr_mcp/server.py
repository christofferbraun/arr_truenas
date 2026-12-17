"""Sonarr and Radarr tools exposed over MCP."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from pydantic import Field
from typing_extensions import Annotated

from arr_mcp import __version__
from arr_mcp.arr import ArrClient, clip, human_size, in_library, year_of
from arr_mcp.auth import BearerOrPathTokenMiddleware
from arr_mcp.config import Settings
from arr_mcp.models import (
    AddMovieResult,
    AddSeriesResult,
    CalendarEntry,
    CalendarResult,
    EpisodeInfo,
    MonitorSeasonsResult,
    MovieMatch,
    MovieSearch,
    QualityProfileInfo,
    QualityProfileList,
    GrabReleaseResult,
    HealthItem,
    HistoryEvent,
    HistoryResult,
    IndexerInfo,
    IndexerStatusReport,
    QueueItem,
    QueueSnapshot,
    RejectionReason,
    ReleaseInfo,
    ReleaseList,
    RemoveQueueResult,
    RootFolderInfo,
    RootFolderList,
    SeasonInfo,
    SeriesMatch,
    SeriesSearch,
    TitleCandidate,
    TitleStatus,
)

# Interactive release search asks every indexer. Sonarr and Radarr can take about 60s.
RELEASE_TIMEOUT = 90.0
RELEASE_SAMPLE = 40

INSTRUCTIONS = """\
Tools for Chris's Sonarr (TV) and Radarr (movies) library.

Search before adding anything. Movies are identified by TMDB id from search_movies.
Series are identified by TVDB id from search_series. Do not guess ids.

TV shows use the /tv root folder and series type standard. Anime uses the /anime root
folder and series type anime: pass anime=true to add_series (or series_type=anime).
Adding monitors the title and starts an indexer search unless search is set false.
Monitor "all" grabs every episode; "future" grabs episodes that have not aired yet.
To request only some seasons, pass seasons to add_series, for example [2]. Those seasons
are monitored, the others stay unmonitored, and only those seasons are searched.
Omit seasons to keep monitor all or future.

If the series is already in Sonarr and the user wants another season, call
monitor_series_seasons. Do not add the series again.

search_series and get_title_status include season numbers and episode counts.
For a series already in Sonarr, get_title_status also lists each season's unmonitored
episodes and the next airing episode.

get_queue reports status, tracked_download_state, and error_message on every item.
stalled is true for a stuck torrent, such as qBittorrent stalledDL or no seeds.

remove_queue_item deletes a download from the queue and the download client.
Only call it after the user explicitly confirms.

If a search grabbed nothing, the queue is empty, or a series has no files, diagnose it
before adding the title again. list_releases shows each release and why it was rejected
(it can take up to 60 seconds). get_indexer_status shows search flags, anime category
5070, and health warnings. Sonarr and Radarr do not implement /api/v3/indexerstatus;
indexer backoff is in the health list. A null sonarr or radarr indexer list means that
app was not requested or its indexer call failed. get_history shows grabs, failures, and imports.
grab_release downloads one listed release. Only call grab_release after the user explicitly confirms.

If a title is already in the library, say so instead of adding it again.
Use get_title_status for one title, get_queue for active downloads, and get_calendar
for upcoming episodes and movie releases.
"""

_READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=True)
_ADD = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
_CHANGE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=True,
)
_REMOVE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=True,
)

_STALL_MARKERS = ("stalled", "no seeds", "no seeders", "no connections")

Source = Literal["sonarr", "radarr", "both"]
SeriesTypeName = Literal["standard", "daily", "anime"]
MonitorMode = Literal["all", "future"]
Availability = Literal["announced", "inCinemas", "released"]


def _profiles_from(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, list):
        raise ToolError("Quality profile response was not a list")
    return [item for item in payload if isinstance(item, dict)]


def pick_profile(profiles: list[dict[str, Any]], requested: str | None, configured: str | None) -> dict[str, Any]:
    if not profiles:
        raise ToolError("No quality profiles are configured")
    choice = (requested or configured or "").strip()
    if not choice:
        return min(profiles, key=lambda profile: int(profile.get("id") or 0))
    if choice.isdigit():
        for profile in profiles:
            if profile.get("id") == int(choice):
                return profile
    folded = choice.casefold()
    for profile in profiles:
        if str(profile.get("name", "")).casefold() == folded:
            return profile
    available = ", ".join(f"{profile.get('id')} ({profile.get('name')})" for profile in profiles)
    raise ToolError(f"No quality profile matching {choice!r}. Available: {available}")


def pick_root(folders: list[dict[str, Any]], path: str) -> dict[str, Any]:
    wanted = path.rstrip("/")
    for folder in folders:
        if str(folder.get("path", "")).rstrip("/") == wanted:
            if folder.get("accessible") is False:
                raise ToolError(f"Root folder {folder.get('path')} exists but is not accessible")
            return folder
    available = ", ".join(str(folder.get("path")) for folder in folders) or "(none)"
    raise ToolError(f"Root folder {path} is not configured. Available: {available}. Use list_root_folders.")


def _folders_from(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, list):
        raise ToolError("Root folder response was not a list")
    return [item for item in payload if isinstance(item, dict)]


def _queue_records(payload: Any) -> tuple[list[dict[str, Any]], bool]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)], False
    if not isinstance(payload, dict):
        raise ToolError("Queue response was not a list or page")
    records = [item for item in payload.get("records") or [] if isinstance(item, dict)]
    total = payload.get("totalRecords", len(records))
    truncated = isinstance(total, int) and total > len(records)
    return records, truncated


def _progress(record: dict[str, Any]) -> float | None:
    size = record.get("size")
    left = record.get("sizeleft")
    if not isinstance(size, (int, float)) or isinstance(size, bool) or size <= 0:
        return None
    if not isinstance(left, (int, float)) or isinstance(left, bool):
        return None
    percent = (size - left) / size * 100
    return round(max(0.0, min(100.0, percent)), 1)


def _status_messages(record: dict[str, Any]) -> list[str]:
    raw = record.get("statusMessages") or []
    if not isinstance(raw, list):
        return []
    messages: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            messages.append(clip(item, 300))
            continue
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        details = item.get("messages") or []
        if isinstance(details, str):
            details = [details]
        texts = [str(detail).strip() for detail in details] if isinstance(details, list) else []
        texts = [text for text in texts if text]
        if title and texts:
            messages.extend(clip(f"{title}: {text}", 300) for text in texts)
        elif texts:
            messages.extend(clip(text, 300) for text in texts)
        elif title:
            messages.append(clip(title, 300))
    return messages


def _raw_error_message(record: dict[str, Any]) -> str | None:
    message = str(record.get("errorMessage") or "").strip()
    return clip(message, 300) or None


def _queue_error(record: dict[str, Any], messages: list[str]) -> str | None:
    raw = _raw_error_message(record)
    if raw:
        return raw
    return messages[0] if messages else None


def _is_stalled(status: str | None, state: str | None, error_message: str | None, messages: list[str]) -> bool:
    blob = " ".join(part for part in (status, state, error_message, *messages) if part).casefold()
    return any(marker in blob for marker in _STALL_MARKERS)


def _queue_title(app: str, record: dict[str, Any]) -> str:
    if app == "sonarr":
        series = record.get("series") or {}
        episode = record.get("episode") or {}
        show = series.get("title") or record.get("title") or "Unknown series"
        season = episode.get("seasonNumber")
        number = episode.get("episodeNumber")
        episode_title = str(episode.get("title") or "").strip()
        if isinstance(season, int) and isinstance(number, int):
            label = f"{show} S{season:02d}E{number:02d}"
            return f"{label} {episode_title}".strip() if episode_title else label
        return str(record.get("title") or show)
    movie = record.get("movie") or {}
    title = str(movie.get("title") or record.get("title") or "Unknown movie")
    year = year_of(movie.get("year"))
    return f"{title} ({year})" if year else title


def _queue_item(app: Literal["sonarr", "radarr"], record: dict[str, Any]) -> QueueItem:
    status = _optional_str(record.get("status"))
    state = _optional_str(record.get("trackedDownloadState"))
    error_message = _raw_error_message(record)
    messages = _status_messages(record)
    return QueueItem(
        id=_positive_int(record.get("id")),
        app=app,
        title=_queue_title(app, record),
        status=status,
        tracked_download_status=_optional_str(record.get("trackedDownloadStatus")),
        tracked_download_state=state,
        error_message=error_message,
        status_messages=messages,
        stalled=_is_stalled(status, state, error_message, messages),
        progress_percent=_progress(record),
        size=human_size(record.get("size")),
        size_left=human_size(record.get("sizeleft")),
        time_left=_optional_str(record.get("timeleft")),
        indexer=_optional_str(record.get("indexer")),
        download_client=_optional_str(record.get("downloadClient")),
        protocol=_optional_str(record.get("protocol")),
        error=_queue_error(record, messages),
    )


def _queue_params(app: str) -> dict[str, Any]:
    params: dict[str, Any] = {"page": 1, "pageSize": 100}
    if app == "sonarr":
        params["includeUnknownSeriesItems"] = "true"
        params["includeSeries"] = "true"
        params["includeEpisode"] = "true"
    else:
        params["includeUnknownMovieItems"] = "true"
        params["includeMovie"] = "true"
    return params


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _quality_name(record: dict[str, Any]) -> str | None:
    movie_file = record.get("movieFile")
    if not isinstance(movie_file, dict):
        return None
    quality = movie_file.get("quality")
    if isinstance(quality, dict):
        inner = quality.get("quality")
        if isinstance(inner, dict) and inner.get("name"):
            return str(inner["name"])
    return None


def _already_added(exc: ToolError) -> bool:
    text = str(exc).lower()
    return "already" in text and ("added" in text or "exists" in text or "library" in text)


class Library:
    def __init__(self, settings: Settings, sonarr: ArrClient, radarr: ArrClient) -> None:
        self.settings = settings
        self.sonarr = sonarr
        self.radarr = radarr

    def clients(self, source: Source) -> list[tuple[Literal["sonarr", "radarr"], ArrClient]]:
        selected: list[tuple[Literal["sonarr", "radarr"], ArrClient]] = []
        if source in {"sonarr", "both"}:
            selected.append(("sonarr", self.sonarr))
        if source in {"radarr", "both"}:
            selected.append(("radarr", self.radarr))
        return selected

    async def search_movies(self, query: str) -> MovieSearch:
        payload = await self.radarr.get("/api/v3/movie/lookup", {"term": query})
        results: list[MovieMatch] = []
        for item in _as_dicts(payload)[:8]:
            tmdb_id = item.get("tmdbId")
            if not isinstance(tmdb_id, int):
                continue
            results.append(
                MovieMatch(
                    title=str(item.get("title") or "Untitled"),
                    year=year_of(item.get("year")),
                    tmdb_id=tmdb_id,
                    overview=clip(item.get("overview")),
                    in_library=in_library(item),
                    status=_optional_str(item.get("status")),
                )
            )
        return MovieSearch(query=query, results=results)

    async def search_series(self, query: str) -> SeriesSearch:
        payload = await self.sonarr.get("/api/v3/series/lookup", {"term": query})
        results: list[SeriesMatch] = []
        for item in _as_dicts(payload)[:8]:
            tvdb_id = item.get("tvdbId")
            if not isinstance(tvdb_id, int):
                continue
            results.append(
                SeriesMatch(
                    title=str(item.get("title") or "Untitled"),
                    year=year_of(item.get("year")),
                    tvdb_id=tvdb_id,
                    overview=clip(item.get("overview")),
                    in_library=in_library(item),
                    series_type=_optional_str(item.get("seriesType")),
                    status=_optional_str(item.get("status")),
                    network=_optional_str(item.get("network")),
                    seasons=_season_infos(item),
                )
            )
        return SeriesSearch(query=query, results=results)

    async def add_movie(
        self,
        tmdb_id: int,
        quality_profile: str | None,
        root_folder: str | None,
        search: bool,
        minimum_availability: Availability,
    ) -> AddMovieResult:
        movie = await self._lookup_movie(tmdb_id)
        profile = await self._profile(self.radarr, quality_profile, self.settings.radarr_quality_profile)
        root = await self._root(self.radarr, root_folder or self.settings.radarr_root)
        title = str(movie.get("title") or "Untitled")
        year = year_of(movie.get("year"))
        profile_name = str(profile.get("name") or profile.get("id"))
        root_path = str(root["path"])
        if in_library(movie):
            return AddMovieResult(
                added=False,
                already_in_library=True,
                title=title,
                year=year,
                tmdb_id=tmdb_id,
                quality_profile=profile_name,
                root_folder=root_path,
                search_started=False,
                message=f"{_titled(title, year)} is already in Radarr.",
            )
        payload = dict(movie)
        payload.pop("id", None)
        payload["qualityProfileId"] = profile["id"]
        payload["rootFolderPath"] = root_path
        payload["monitored"] = True
        payload["minimumAvailability"] = minimum_availability
        payload["addOptions"] = {"searchForMovie": search, "monitor": "movieOnly"}
        try:
            await self.radarr.post("/api/v3/movie", payload)
        except ToolError as exc:
            if not _already_added(exc):
                raise
            return AddMovieResult(
                added=False,
                already_in_library=True,
                title=title,
                year=year,
                tmdb_id=tmdb_id,
                quality_profile=profile_name,
                root_folder=root_path,
                search_started=False,
                message=f"{_titled(title, year)} is already in Radarr.",
            )
        search_note = "and started an indexer search" if search else "without searching"
        return AddMovieResult(
            added=True,
            already_in_library=False,
            title=title,
            year=year,
            tmdb_id=tmdb_id,
            quality_profile=profile_name,
            root_folder=root_path,
            search_started=search,
            message=(
                f"Added {_titled(title, year)} to Radarr in {root_path} "
                f"with profile {profile_name} {search_note}."
            ),
        )

    async def add_series(
        self,
        tvdb_id: int,
        quality_profile: str | None,
        root_folder: str | None,
        anime: bool,
        series_type: SeriesTypeName | None,
        monitor: MonitorMode,
        search: bool,
        seasons: list[int] | None,
    ) -> AddSeriesResult:
        selected = _normalize_seasons(seasons)
        resolved_type = _series_type(anime, series_type)
        series = await self._lookup_series(tvdb_id)
        chosen = _season_selection(series, selected) if selected is not None else None
        profile = await self._profile(self.sonarr, quality_profile, self.settings.sonarr_quality_profile)
        default_root = self.settings.sonarr_anime_root if resolved_type == "anime" else self.settings.sonarr_root
        root = await self._root(self.sonarr, root_folder or default_root)
        title = str(series.get("title") or "Untitled")
        year = year_of(series.get("year"))
        profile_name = str(profile.get("name") or profile.get("id"))
        root_path = str(root["path"])
        monitor_mode = "selected" if selected is not None else monitor
        if in_library(series):
            return self._series_already_added(
                title, year, tvdb_id, resolved_type, monitor_mode, selected or [], profile_name, root_path
            )
        payload = dict(series)
        payload.pop("id", None)
        payload["qualityProfileId"] = profile["id"]
        payload["rootFolderPath"] = root_path
        payload["monitored"] = True
        payload["seasonFolder"] = True
        payload["seriesType"] = resolved_type
        if selected is None:
            payload["addOptions"] = {"searchForMissingEpisodes": search, "monitor": monitor}
        else:
            # monitor=skip keeps the season flags below. all/future would overwrite them.
            # Search is a SeasonSearch per chosen season after add, not a full missing-episode search.
            payload["seasons"] = chosen
            payload["addOptions"] = {"searchForMissingEpisodes": False, "monitor": "skip"}
        try:
            created = await self.sonarr.post("/api/v3/series", payload)
        except ToolError as exc:
            if not _already_added(exc):
                raise
            return self._series_already_added(
                title, year, tvdb_id, resolved_type, monitor_mode, selected or [], profile_name, root_path
            )
        search_started = False
        search_failure = ""
        if selected is None:
            search_started = search
            search_note = "and started an indexer search" if search else "without searching"
            scope = f"monitor {monitor}"
        else:
            scope = _season_phrase(selected)
            if search:
                series_id = _positive_int(created.get("id")) if isinstance(created, dict) else None
                if series_id is None:
                    search_failure = " Sonarr did not return a series id, so no season search was started."
                else:
                    search_started, search_failure = await self._season_searches(series_id, selected)
            if search_started:
                search_note = "and started a season search"
            elif search:
                search_note = "but the season search did not start"
            else:
                search_note = "without searching"
        kind = "anime" if resolved_type == "anime" else "series"
        return AddSeriesResult(
            added=True,
            already_in_library=False,
            title=title,
            year=year,
            tvdb_id=tvdb_id,
            series_type=resolved_type,
            monitor=monitor_mode,
            seasons_monitored=selected or [],
            quality_profile=profile_name,
            root_folder=root_path,
            search_started=search_started,
            message=(
                f"Added {kind} {_titled(title, year)} to Sonarr in {root_path} "
                f"({resolved_type}, {scope}) with profile {profile_name} {search_note}.{search_failure}"
            ),
        )

    async def monitor_series_seasons(
        self,
        tvdb_id: int,
        seasons: list[int],
        search: bool,
    ) -> MonitorSeasonsResult:
        selected = _normalize_seasons(seasons)
        if selected is None:
            raise ToolError("Pass at least one season number, for example [3].")
        series = await self._lookup_series(tvdb_id)
        title = str(series.get("title") or "Untitled")
        year = year_of(series.get("year"))
        if not in_library(series):
            raise ToolError(
                f"{_titled(title, year)} is not in Sonarr. Use add_series, and pass seasons to monitor only those."
            )
        series_id = _positive_int(series.get("id"))
        if series_id is None:
            raise ToolError(f"{_titled(title, year)} is in Sonarr but has no series id.")
        stored = await self.sonarr.get(f"/api/v3/series/{series_id}")
        if not isinstance(stored, dict):
            raise ToolError(f"Sonarr returned an unexpected series record for {_titled(title, year)}.")
        body = _series_for_update(stored)
        body["seasons"] = _season_selection(stored, selected, only_selected=True)
        body["monitored"] = True
        await self.sonarr.put(f"/api/v3/series/{series_id}", body)
        search_started = False
        search_failure = ""
        if search:
            search_started, search_failure = await self._season_searches(series_id, selected)
        phrase = _season_phrase(selected)
        if not search:
            action = f"Monitoring {phrase} of {_titled(title, year)} without searching."
        elif search_started:
            action = f"Monitoring {phrase} of {_titled(title, year)} and started a season search."
        else:
            action = f"Monitoring {phrase} of {_titled(title, year)}."
        return MonitorSeasonsResult(
            title=title,
            year=year,
            tvdb_id=tvdb_id,
            seasons=selected,
            search_started=search_started,
            message=action + search_failure,
        )

    async def remove_queue_item(
        self,
        app: Literal["sonarr", "radarr"],
        queue_id: int,
        blocklist: bool,
        search: bool,
    ) -> RemoveQueueResult:
        client = self.sonarr if app == "sonarr" else self.radarr
        try:
            payload = await client.get("/api/v3/queue", _queue_params(app))
            records, truncated = _queue_records(payload)
        except ToolError as exc:
            raise ToolError(f"Could not read the {app} queue before removing {queue_id}: {exc}") from exc
        record = next((item for item in records if item.get("id") == queue_id), None)
        if record is None:
            extra = " It is not in the first 100 queue items." if truncated else ""
            raise ToolError(f"No {app} queue item with id {queue_id}.{extra} Call get_queue and use that id.")
        title = _queue_title(app, record)
        # skipRedownload stays true so a blocklist does not also search. Search is a separate command.
        await client.delete(
            f"/api/v3/queue/{queue_id}",
            {
                "removeFromClient": "true",
                "blocklist": "true" if blocklist else "false",
                "skipRedownload": "true",
            },
        )
        search_started = False
        search_failure = ""
        if search:
            try:
                await self._search_replacement(app, record)
                search_started = True
            except ToolError as exc:
                search_failure = f" The download was removed, but the replacement search failed: {exc}"
        block_note = "blocklisted the release" if blocklist else "did not blocklist the release"
        if search_started:
            search_note = "and started a new search"
        elif search:
            search_note = "but did not start a new search"
        else:
            search_note = "and did not search again"
        return RemoveQueueResult(
            removed=True,
            app=app,
            queue_id=queue_id,
            title=title,
            blocklisted=blocklist,
            search_started=search_started,
            message=f"Removed {title} from the {app} queue, {block_note}, {search_note}.{search_failure}",
        )

    async def list_releases(
        self,
        kind: Literal["movie", "series"],
        tmdb_id: int | None,
        tvdb_id: int | None,
        season_number: int | None,
        episode_id: int | None,
    ) -> ReleaseList:
        if kind == "movie":
            if tvdb_id is not None or season_number is not None or episode_id is not None:
                raise ToolError("Movies are searched by tmdb_id. Do not pass tvdb_id, season_number, or episode_id.")
            if tmdb_id is None:
                raise ToolError("Pass tmdb_id from search_movies.")
            movie = await self._lookup_movie(tmdb_id)
            title = str(movie.get("title") or "Untitled")
            year = year_of(movie.get("year"))
            labeled = _titled(title, year)
            if not in_library(movie):
                raise ToolError(f"{labeled} is not in Radarr, so there are no releases to list.")
            movie_id = _positive_int(movie.get("id"))
            if movie_id is None:
                raise ToolError(f"{labeled} is in Radarr but has no movie id.")
            payload = await self.radarr.get(
                "/api/v3/release",
                {"movieId": movie_id},
                timeout=RELEASE_TIMEOUT,
            )
            return _release_list(
                "radarr",
                labeled,
                _release_rows(payload),
                tmdb_id=tmdb_id,
            )
        if tmdb_id is not None:
            raise ToolError("Series are searched by tvdb_id, not tmdb_id.")
        if tvdb_id is None:
            raise ToolError("Pass tvdb_id from search_series.")
        if season_number is not None and season_number < 0:
            raise ToolError("season_number cannot be negative. Season 0 is specials.")
        if episode_id is not None and episode_id <= 0:
            raise ToolError("episode_id must be Sonarr's episode id, from a previous Sonarr response.")
        if episode_id is None and season_number is None:
            raise ToolError(
                "Pass season_number or episode_id. Sonarr searches one season or one episode; "
                "a series id alone is the RSS feed, not this show. Season numbers are on search_series "
                "and get_title_status."
            )
        series = await self._lookup_series(tvdb_id)
        title = str(series.get("title") or "Untitled")
        year = year_of(series.get("year"))
        labeled = _titled(title, year)
        if not in_library(series):
            raise ToolError(f"{labeled} is not in Sonarr, so there are no releases to list.")
        series_id = _positive_int(series.get("id"))
        if series_id is None:
            raise ToolError(f"{labeled} is in Sonarr but has no series id.")
        if episode_id is not None:
            params: dict[str, Any] = {"episodeId": episode_id}
            used_season = None
        else:
            params = {"seriesId": series_id, "seasonNumber": season_number}
            used_season = season_number
        payload = await self.sonarr.get("/api/v3/release", params, timeout=RELEASE_TIMEOUT)
        return _release_list(
            "sonarr",
            labeled,
            _release_rows(payload),
            tvdb_id=tvdb_id,
            season_number=used_season,
            episode_id=episode_id,
        )

    async def get_indexer_status(self, source: Source) -> IndexerStatusReport:
        report = IndexerStatusReport(source=source, message="")
        for name, client in self.clients(source):
            indexers, error = await _optional_get(client, "/api/v3/indexer")
            if error:
                report.errors.append(error)
            elif isinstance(indexers, list):
                setattr(report, name, [_indexer_info(item) for item in indexers if isinstance(item, dict)])
            else:
                report.errors.append(f"{client.name} GET /api/v3/indexer returned a response that was not a list")
            health, error = await _optional_get(client, "/api/v3/health")
            if error:
                report.errors.append(error)
            else:
                setattr(report, f"{name}_health", _health_items(health))
        report.message = _indexer_status_message(source, report.errors)
        return report

    async def get_history(
        self,
        kind: Literal["movie", "series"],
        tmdb_id: int | None,
        tvdb_id: int | None,
        limit: int,
    ) -> HistoryResult:
        if kind == "movie":
            if tvdb_id is not None:
                raise ToolError("Movies are looked up by tmdb_id, not tvdb_id.")
            if tmdb_id is None:
                raise ToolError("Pass tmdb_id from search_movies.")
            movie = await self._lookup_movie(tmdb_id)
            title = _titled(str(movie.get("title") or "Untitled"), year_of(movie.get("year")))
            if not in_library(movie):
                raise ToolError(f"{title} is not in Radarr, so it has no history.")
            movie_id = _positive_int(movie.get("id"))
            if movie_id is None:
                raise ToolError(f"{title} is in Radarr but has no movie id.")
            payload = await self.radarr.get(
                "/api/v3/history",
                {
                    "page": 1,
                    "pageSize": limit,
                    "sortKey": "date",
                    "sortDirection": "descending",
                    "movieIds": movie_id,
                },
            )
            return _history_result("radarr", title, payload)
        if tmdb_id is not None:
            raise ToolError("Series are looked up by tvdb_id, not tmdb_id.")
        if tvdb_id is None:
            raise ToolError("Pass tvdb_id from search_series.")
        series = await self._lookup_series(tvdb_id)
        title = _titled(str(series.get("title") or "Untitled"), year_of(series.get("year")))
        if not in_library(series):
            raise ToolError(f"{title} is not in Sonarr, so it has no history.")
        series_id = _positive_int(series.get("id"))
        if series_id is None:
            raise ToolError(f"{title} is in Sonarr but has no series id.")
        payload = await self.sonarr.get(
            "/api/v3/history",
            {
                "page": 1,
                "pageSize": limit,
                "sortKey": "date",
                "sortDirection": "descending",
                "seriesIds": series_id,
            },
        )
        return _history_result("sonarr", title, payload)

    async def grab_release(self, app: Literal["sonarr", "radarr"], guid: str, indexer_id: int) -> GrabReleaseResult:
        cleaned = guid.strip()
        if not cleaned:
            raise ToolError("guid is empty. Copy guid and indexer_id from a recent list_releases result.")
        client = self.sonarr if app == "sonarr" else self.radarr
        created = await client.post("/api/v3/release", {"guid": cleaned, "indexerId": indexer_id})
        title = _optional_str(created.get("title")) if isinstance(created, dict) else None
        label = title or cleaned
        return GrabReleaseResult(
            grabbed=True,
            app=app,
            guid=cleaned,
            indexer_id=indexer_id,
            title=title,
            message=f"Sent {label} to the {app} download client.",
        )

    async def list_quality_profiles(self, source: Source) -> QualityProfileList:
        result = QualityProfileList()
        for name, client in self.clients(source):
            try:
                payload = await client.get("/api/v3/qualityprofile")
                profiles = [
                    QualityProfileInfo(id=int(item["id"]), name=str(item.get("name") or item["id"]))
                    for item in _profiles_from(payload)
                    if isinstance(item.get("id"), int)
                ]
            except ToolError as exc:
                result.errors.append(str(exc))
                continue
            setattr(result, name, profiles)
        return result

    async def list_root_folders(self, source: Source) -> RootFolderList:
        result = RootFolderList()
        for name, client in self.clients(source):
            try:
                payload = await client.get("/api/v3/rootfolder")
                folders = [
                    RootFolderInfo(
                        path=str(item.get("path") or ""),
                        accessible=item.get("accessible", True) is not False,
                        free_space=human_size(item.get("freeSpace")),
                        free_space_bytes=item.get("freeSpace") if isinstance(item.get("freeSpace"), int) else None,
                    )
                    for item in _folders_from(payload)
                ]
            except ToolError as exc:
                result.errors.append(str(exc))
                continue
            setattr(result, name, folders)
        return result

    async def get_queue(self, source: Source) -> QueueSnapshot:
        items: list[QueueItem] = []
        errors: list[str] = []
        truncated = False
        for name, client in self.clients(source):
            try:
                payload = await client.get("/api/v3/queue", _queue_params(name))
                records, more = _queue_records(payload)
            except ToolError as exc:
                errors.append(str(exc))
                continue
            truncated = truncated or more
            items.extend(_queue_item(name, record) for record in records)
        return QueueSnapshot(items=items, truncated=truncated, errors=errors)

    async def get_calendar(self, days: int, source: Source) -> CalendarResult:
        start = datetime.now(timezone.utc).date()
        end = start + timedelta(days=days)
        params = {"start": start.isoformat(), "end": end.isoformat(), "unmonitored": "false"}
        entries: list[CalendarEntry] = []
        errors: list[str] = []
        for name, client in self.clients(source):
            try:
                payload = await client.get("/api/v3/calendar", params)
            except ToolError as exc:
                errors.append(str(exc))
                continue
            for item in _as_dicts(payload):
                if name == "sonarr":
                    entries.append(_series_calendar_entry(item))
                else:
                    entries.append(_movie_calendar_entry(item))
        entries.sort(key=lambda entry: entry.when or "")
        return CalendarResult(start=start.isoformat(), end=end.isoformat(), entries=entries, errors=errors)

    async def get_title_status(
        self,
        kind: Literal["movie", "series"],
        tmdb_id: int | None,
        tvdb_id: int | None,
        title: str | None,
    ) -> TitleStatus:
        if kind == "movie":
            if tvdb_id is not None:
                raise ToolError("Movies are looked up by tmdb_id or title, not tvdb_id.")
            if tmdb_id is None and not title:
                raise ToolError("Pass tmdb_id from search_movies, or a title.")
            return await self._movie_status(tmdb_id, title)
        if tmdb_id is not None:
            raise ToolError("Series are looked up by tvdb_id or title, not tmdb_id.")
        if tvdb_id is None and not title:
            raise ToolError("Pass tvdb_id from search_series, or a title.")
        return await self._series_status(tvdb_id, title)

    async def _movie_status(self, tmdb_id: int | None, title: str | None) -> TitleStatus:
        if tmdb_id is not None:
            movie = await self._lookup_movie(tmdb_id)
            return await self._movie_record_status(movie)
        payload = await self.radarr.get("/api/v3/movie/lookup", {"term": title})
        hits = [item for item in _as_dicts(payload) if isinstance(item.get("tmdbId"), int)][:8]
        if not hits:
            return TitleStatus(kind="movie", in_library=False, message=f"No movie matched {title!r}.")
        if len(hits) > 1:
            return TitleStatus(
                kind="movie",
                ambiguous=True,
                candidates=[_candidate_movie(item) for item in hits],
                message="More than one movie matched. Call get_title_status again with the tmdb_id you want.",
            )
        return await self._movie_record_status(hits[0])

    async def _series_status(self, tvdb_id: int | None, title: str | None) -> TitleStatus:
        if tvdb_id is not None:
            series = await self._lookup_series(tvdb_id)
            return await self._series_record_status(series)
        payload = await self.sonarr.get("/api/v3/series/lookup", {"term": title})
        hits = [item for item in _as_dicts(payload) if isinstance(item.get("tvdbId"), int)][:8]
        if not hits:
            return TitleStatus(kind="series", in_library=False, message=f"No series matched {title!r}.")
        if len(hits) > 1:
            return TitleStatus(
                kind="series",
                ambiguous=True,
                candidates=[_candidate_series(item) for item in hits],
                message="More than one series matched. Call get_title_status again with the tvdb_id you want.",
            )
        return await self._series_record_status(hits[0])

    async def _movie_record_status(self, movie: dict[str, Any]) -> TitleStatus:
        record = movie
        if in_library(movie):
            record = await self.radarr.get(f"/api/v3/movie/{movie['id']}")
            if not isinstance(record, dict):
                record = movie
        queue = await self._matching_queue("radarr", "movieId", record.get("id") if in_library(record) else None)
        present = in_library(record)
        title = str(record.get("title") or "Untitled")
        year = year_of(record.get("year"))
        size = None
        movie_file = record.get("movieFile")
        if isinstance(movie_file, dict):
            size = human_size(movie_file.get("size"))
        has_file = bool(record.get("hasFile")) if present else None
        if present and has_file:
            message = f"{_titled(title, year)} is in Radarr and has a file."
        elif present:
            message = f"{_titled(title, year)} is in Radarr and does not have a file yet."
        else:
            message = f"{_titled(title, year)} is not in Radarr. search_movies then add_movie can request it."
        return TitleStatus(
            kind="movie",
            in_library=present,
            title=title,
            year=year,
            tmdb_id=record.get("tmdbId") if isinstance(record.get("tmdbId"), int) else None,
            overview=clip(record.get("overview")),
            monitored=record.get("monitored") if present else None,
            status=_optional_str(record.get("status")),
            has_file=has_file,
            quality=_quality_name(record),
            path=_optional_str(record.get("path")) if present else None,
            root_folder=_optional_str(record.get("rootFolderPath")) if present else None,
            size=size,
            queue=queue,
            message=message,
        )

    async def _series_record_status(self, series: dict[str, Any]) -> TitleStatus:
        record = series
        if in_library(series):
            fetched = await self.sonarr.get(f"/api/v3/series/{series['id']}")
            if isinstance(fetched, dict):
                record = fetched
        queue = await self._matching_queue("sonarr", "seriesId", record.get("id") if in_library(record) else None)
        present = in_library(record)
        title = str(record.get("title") or "Untitled")
        year = year_of(record.get("year"))
        stats = record.get("statistics") if isinstance(record.get("statistics"), dict) else {}
        file_count = _int_or_none(stats.get("episodeFileCount"))
        episode_count = _int_or_none(stats.get("episodeCount"))
        total_count = _int_or_none(stats.get("totalEpisodeCount"))
        percent = stats.get("percentOfEpisodes")
        percent_value = float(percent) if isinstance(percent, (int, float)) and not isinstance(percent, bool) else None
        has_file = file_count > 0 if file_count is not None and present else None
        seasons = _season_infos(record)
        next_airing: EpisodeInfo | None = None
        episode_note = ""
        if present:
            series_id = record.get("id")
            if isinstance(series_id, int) and not isinstance(series_id, bool) and series_id > 0:
                try:
                    episodes = await self.sonarr.get("/api/v3/episode", {"seriesId": series_id})
                except ToolError as exc:
                    episode_note = f" Episode list failed: Sonarr GET /api/v3/episode: {exc}."
                else:
                    if isinstance(episodes, list):
                        next_airing = _apply_episode_details(seasons, episodes)
                    else:
                        episode_note = (
                            " Episode list failed: Sonarr GET /api/v3/episode returned a response that was not a list."
                        )
        if present:
            got = file_count if file_count is not None else 0
            expected = episode_count if episode_count is not None else 0
            message = f"{_titled(title, year)} is in Sonarr with {got} of {expected} monitored episodes downloaded."
            unmonitored = sum(len(season.unmonitored_episodes) for season in seasons)
            if unmonitored:
                message += f" {unmonitored} episodes are not monitored."
            if next_airing is not None:
                message += " " + _next_airing_phrase(next_airing)
            if episode_note:
                message += episode_note
        else:
            message = f"{_titled(title, year)} is not in Sonarr. search_series then add_series can request it."
        return TitleStatus(
            kind="series",
            in_library=present,
            title=title,
            year=year,
            tvdb_id=record.get("tvdbId") if isinstance(record.get("tvdbId"), int) else None,
            overview=clip(record.get("overview")),
            monitored=record.get("monitored") if present else None,
            status=_optional_str(record.get("status")),
            series_type=_optional_str(record.get("seriesType")),
            has_file=has_file,
            path=_optional_str(record.get("path")) if present else None,
            root_folder=_optional_str(record.get("rootFolderPath")) if present else None,
            size=human_size(stats.get("sizeOnDisk")) if present else None,
            episode_file_count=file_count if present else None,
            episode_count=episode_count if present else None,
            total_episode_count=total_count if present else None,
            percent_of_episodes=percent_value if present else None,
            seasons=seasons,
            next_airing=next_airing,
            queue=queue,
            message=message,
        )

    async def _matching_queue(
        self,
        app: Literal["sonarr", "radarr"],
        id_field: str,
        library_id: object,
    ) -> list[QueueItem]:
        if not isinstance(library_id, int) or library_id <= 0:
            return []
        client = self.sonarr if app == "sonarr" else self.radarr
        try:
            payload = await client.get("/api/v3/queue", _queue_params(app))
            records, _truncated = _queue_records(payload)
        except ToolError:
            return []
        return [_queue_item(app, record) for record in records if record.get(id_field) == library_id]

    async def _lookup_movie(self, tmdb_id: int) -> dict[str, Any]:
        payload = await self.radarr.get("/api/v3/movie/lookup", {"term": f"tmdb:{tmdb_id}"})
        for item in _as_dicts(payload):
            if item.get("tmdbId") == tmdb_id:
                return item
        raise ToolError(f"Radarr could not find a movie with TMDB id {tmdb_id}. Use search_movies first.")

    async def _lookup_series(self, tvdb_id: int) -> dict[str, Any]:
        payload = await self.sonarr.get("/api/v3/series/lookup", {"term": f"tvdb:{tvdb_id}"})
        for item in _as_dicts(payload):
            if item.get("tvdbId") == tvdb_id:
                return item
        raise ToolError(f"Sonarr could not find a series with TVDB id {tvdb_id}. Use search_series first.")

    async def _profile(self, client: ArrClient, requested: str | None, configured: str | None) -> dict[str, Any]:
        payload = await client.get("/api/v3/qualityprofile")
        return pick_profile(_profiles_from(payload), requested, configured)

    async def _root(self, client: ArrClient, path: str) -> dict[str, Any]:
        payload = await client.get("/api/v3/rootfolder")
        return pick_root(_folders_from(payload), path)

    def _series_already_added(
        self,
        title: str,
        year: int | None,
        tvdb_id: int,
        series_type: str,
        monitor: str,
        seasons_monitored: list[int],
        profile_name: str,
        root_path: str,
    ) -> AddSeriesResult:
        message = f"{_titled(title, year)} is already in Sonarr."
        if seasons_monitored:
            message += " Use monitor_series_seasons to monitor and search specific seasons."
        return AddSeriesResult(
            added=False,
            already_in_library=True,
            title=title,
            year=year,
            tvdb_id=tvdb_id,
            series_type=series_type,
            monitor=monitor,
            seasons_monitored=seasons_monitored,
            quality_profile=profile_name,
            root_folder=root_path,
            search_started=False,
            message=message,
        )

    async def _season_searches(self, series_id: int, seasons: list[int]) -> tuple[bool, str]:
        started: list[int] = []
        failed: list[str] = []
        for number in seasons:
            try:
                await self.sonarr.post(
                    "/api/v3/command",
                    {"name": "SeasonSearch", "seriesId": series_id, "seasonNumber": number},
                )
            except ToolError as exc:
                failed.append(f"season {number}: {exc}")
            else:
                started.append(number)
        if not failed:
            return True, ""
        detail = f"Season search failed for {'; '.join(failed)}."
        if started:
            detail = f"Searched {_season_phrase(started)}. {detail}"
        return False, " " + detail

    async def _search_replacement(self, app: Literal["sonarr", "radarr"], record: dict[str, Any]) -> None:
        if app == "radarr":
            movie = record.get("movie") if isinstance(record.get("movie"), dict) else {}
            movie_id = _positive_int(record.get("movieId")) or _positive_int(movie.get("id"))
            if movie_id is None:
                raise ToolError("Radarr did not include a movie id to search again.")
            await self.radarr.post("/api/v3/command", {"name": "MoviesSearch", "movieIds": [movie_id]})
            return
        episode = record.get("episode") if isinstance(record.get("episode"), dict) else {}
        episode_id = _positive_int(record.get("episodeId")) or _positive_int(episode.get("id"))
        if episode_id is not None:
            await self.sonarr.post("/api/v3/command", {"name": "EpisodeSearch", "episodeIds": [episode_id]})
            return
        series = record.get("series") if isinstance(record.get("series"), dict) else {}
        series_id = _positive_int(record.get("seriesId")) or _positive_int(series.get("id"))
        season_number = record.get("seasonNumber")
        if not isinstance(season_number, int) or isinstance(season_number, bool):
            season_number = episode.get("seasonNumber")
        if series_id is not None and isinstance(season_number, int) and not isinstance(season_number, bool):
            await self.sonarr.post(
                "/api/v3/command",
                {"name": "SeasonSearch", "seriesId": series_id, "seasonNumber": season_number},
            )
            return
        if series_id is not None:
            await self.sonarr.post("/api/v3/command", {"name": "SeriesSearch", "seriesId": series_id})
            return
        raise ToolError("Sonarr did not include an episode or series id to search again.")


def _as_dicts(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, list):
        raise ToolError("Lookup response was not a list")
    return [item for item in payload if isinstance(item, dict)]


def _series_type(anime: bool, series_type: SeriesTypeName | None) -> SeriesTypeName:
    if series_type is None:
        return "anime" if anime else "standard"
    if anime and series_type != "anime":
        raise ToolError("anime=true conflicts with series_type. Set anime=true or series_type, not both.")
    return series_type


def _titled(title: str, year: int | None) -> str:
    return f"{title} ({year})" if year else title


def _int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _candidate_movie(item: dict[str, Any]) -> TitleCandidate:
    return TitleCandidate(
        title=str(item.get("title") or "Untitled"),
        year=year_of(item.get("year")),
        tmdb_id=item.get("tmdbId") if isinstance(item.get("tmdbId"), int) else None,
        in_library=in_library(item),
    )


def _candidate_series(item: dict[str, Any]) -> TitleCandidate:
    return TitleCandidate(
        title=str(item.get("title") or "Untitled"),
        year=year_of(item.get("year")),
        tvdb_id=item.get("tvdbId") if isinstance(item.get("tvdbId"), int) else None,
        in_library=in_library(item),
        seasons=_season_infos(item),
    )


def _normalize_seasons(seasons: list[int] | None) -> list[int] | None:
    if seasons is None:
        return None
    if not seasons:
        raise ToolError("seasons is empty. Omit it to monitor all or future episodes, or pass numbers such as [2].")
    cleaned: list[int] = []
    for number in seasons:
        if isinstance(number, bool) or not isinstance(number, int):
            raise ToolError("Season numbers must be integers. Season 0 is specials.")
        if number < 0:
            raise ToolError(f"Season {number} is not valid. Season 0 is specials.")
        if number not in cleaned:
            cleaned.append(number)
    if len(cleaned) > 50:
        raise ToolError("Too many seasons. Pass at most 50 season numbers.")
    return cleaned


def _known_seasons(series: dict[str, Any]) -> dict[int, dict[str, Any]]:
    raw = series.get("seasons")
    if not isinstance(raw, list):
        return {}
    known: dict[int, dict[str, Any]] = {}
    for season in raw:
        if not isinstance(season, dict):
            continue
        number = season.get("seasonNumber")
        if isinstance(number, bool) or not isinstance(number, int) or number < 0:
            continue
        known[number] = season
    return known


def _season_selection(series: dict[str, Any], selected: list[int], *, only_selected: bool = False) -> list[dict[str, Any]]:
    known = _known_seasons(series)
    if not known:
        raise ToolError("Sonarr did not return seasons for this series, so specific seasons cannot be selected.")
    missing = [number for number in selected if number not in known]
    if missing:
        available = ", ".join(str(number) for number in sorted(known))
        raise ToolError(f"Season(s) {missing} are not on this series. Available: {available}.")
    wanted = set(selected)
    rows: list[dict[str, Any]] = []
    for number in sorted(known):
        season = known[number]
        if only_selected and number not in wanted:
            monitored = season.get("monitored") is True
        else:
            monitored = number in wanted
        rows.append({"seasonNumber": number, "monitored": monitored})
    return rows


def _season_infos(series: dict[str, Any]) -> list[SeasonInfo]:
    infos: list[SeasonInfo] = []
    for number, season in sorted(_known_seasons(series).items()):
        stats = season.get("statistics") if isinstance(season.get("statistics"), dict) else {}
        total = stats.get("totalEpisodeCount")
        count = stats.get("episodeCount")
        if isinstance(total, int) and not isinstance(total, bool):
            episode_count: int | None = total
        elif isinstance(count, int) and not isinstance(count, bool):
            episode_count = count
        else:
            episode_count = None
        files = stats.get("episodeFileCount")
        monitored = season.get("monitored")
        infos.append(
            SeasonInfo(
                season_number=number,
                episode_count=episode_count,
                episode_file_count=files if isinstance(files, int) and not isinstance(files, bool) else None,
                monitored=monitored if isinstance(monitored, bool) else None,
            )
        )
    return infos


def _episode_info(record: dict[str, Any]) -> EpisodeInfo | None:
    season = record.get("seasonNumber")
    number = record.get("episodeNumber")
    if isinstance(season, bool) or not isinstance(season, int):
        return None
    if isinstance(number, bool) or not isinstance(number, int):
        return None
    monitored = record.get("monitored")
    return EpisodeInfo(
        season_number=season,
        episode_number=number,
        title=_optional_str(record.get("title")),
        air_date=_optional_str(record.get("airDateUtc") or record.get("airDate")),
        monitored=monitored if isinstance(monitored, bool) else None,
    )


def _air_datetime(record: dict[str, Any]) -> datetime | None:
    raw = record.get("airDateUtc") or record.get("airDate")
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _apply_episode_details(seasons: list[SeasonInfo], episodes: list[Any]) -> EpisodeInfo | None:
    by_season = {season.season_number: season for season in seasons}
    next_airing: EpisodeInfo | None = None
    next_when: datetime | None = None
    now = datetime.now(timezone.utc)
    for item in episodes:
        if not isinstance(item, dict):
            continue
        info = _episode_info(item)
        if info is None:
            continue
        if info.monitored is False:
            season = by_season.get(info.season_number)
            if season is None:
                season = SeasonInfo(season_number=info.season_number)
                seasons.append(season)
                by_season[info.season_number] = season
            season.unmonitored_episodes.append(info)
        when = _air_datetime(item)
        if when is not None and when >= now and (next_when is None or when < next_when):
            next_when = when
            next_airing = info
    seasons.sort(key=lambda season: season.season_number)
    for season in seasons:
        season.unmonitored_episodes.sort(key=lambda episode: episode.episode_number)
    return next_airing


def _next_airing_phrase(episode: EpisodeInfo) -> str:
    label = f"S{episode.season_number:02d}E{episode.episode_number:02d}"
    if episode.title:
        label = f"{label} {episode.title}"
    when = f" on {episode.air_date}" if episode.air_date else ""
    state = "unmonitored" if episode.monitored is False else "monitored"
    return f"Next airing is {label}{when} ({state})."


def _series_for_update(record: dict[str, Any]) -> dict[str, Any]:
    body = dict(record)
    body.pop("statistics", None)
    return body


def _season_phrase(numbers: list[int]) -> str:
    labels = ["specials" if number == 0 else str(number) for number in numbers]
    if len(labels) == 1:
        return "specials" if numbers[0] == 0 else f"season {labels[0]}"
    if len(labels) == 2:
        return f"seasons {labels[0]} and {labels[1]}"
    return "seasons " + ", ".join(labels[:-1]) + f", and {labels[-1]}"


def _series_calendar_entry(item: dict[str, Any]) -> CalendarEntry:
    series = item.get("series") if isinstance(item.get("series"), dict) else {}
    show = str(series.get("title") or "Unknown series")
    season = item.get("seasonNumber")
    number = item.get("episodeNumber")
    episode_title = str(item.get("title") or "").strip()
    if isinstance(season, int) and isinstance(number, int):
        detail = f"S{season:02d}E{number:02d}"
        if episode_title:
            detail = f"{detail} {episode_title}"
    else:
        detail = episode_title or None
    when = _optional_str(item.get("airDateUtc") or item.get("airDate"))
    return CalendarEntry(
        app="sonarr",
        title=show,
        detail=detail,
        when=when,
        has_file=item.get("hasFile") if isinstance(item.get("hasFile"), bool) else None,
        monitored=item.get("monitored") if isinstance(item.get("monitored"), bool) else None,
        tvdb_id=series.get("tvdbId") if isinstance(series.get("tvdbId"), int) else None,
    )


def _movie_calendar_entry(item: dict[str, Any]) -> CalendarEntry:
    when = None
    detail = None
    for key, label in (
        ("digitalRelease", "digital release"),
        ("inCinemas", "in cinemas"),
        ("physicalRelease", "physical release"),
    ):
        if item.get(key):
            when = str(item[key])
            detail = label
            break
    title = str(item.get("title") or "Untitled")
    year = year_of(item.get("year"))
    return CalendarEntry(
        app="radarr",
        title=_titled(title, year),
        detail=detail,
        when=when,
        has_file=item.get("hasFile") if isinstance(item.get("hasFile"), bool) else None,
        monitored=item.get("monitored") if isinstance(item.get("monitored"), bool) else None,
        tmdb_id=item.get("tmdbId") if isinstance(item.get("tmdbId"), int) else None,
    )


def _count_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _release_quality(record: dict[str, Any]) -> str | None:
    quality = record.get("quality")
    if not isinstance(quality, dict):
        return None
    inner = quality.get("quality")
    if isinstance(inner, dict) and inner.get("name"):
        return str(inner["name"])
    if quality.get("name"):
        return str(quality["name"])
    return None


def _age_label(hours: float | None) -> str | None:
    if hours is None:
        return None
    if hours < 48:
        return f"{hours:.1f} hours"
    return f"{hours / 24:.1f} days"


def _release_rows(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, list):
        raise ToolError("Release search response was not a list")
    return [item for item in payload if isinstance(item, dict)]


def _release_info(record: dict[str, Any]) -> ReleaseInfo:
    rejections: list[str] = []
    raw = record.get("rejections") or []
    if isinstance(raw, list):
        rejections = [text for item in raw if (text := _optional_str(item))]
    hours = record.get("ageHours")
    age_hours: float | None
    if isinstance(hours, (int, float)) and not isinstance(hours, bool):
        age_hours = round(float(hours), 1)
    else:
        days = record.get("age")
        age_hours = round(float(days) * 24, 1) if isinstance(days, (int, float)) and not isinstance(days, bool) else None
    return ReleaseInfo(
        guid=_optional_str(record.get("guid")),
        indexer_id=_positive_int(record.get("indexerId")),
        title=str(record.get("title") or "Untitled release"),
        indexer=_optional_str(record.get("indexer")),
        quality=_release_quality(record),
        size=human_size(record.get("size")),
        seeders=_count_int(record.get("seeders")),
        leechers=_count_int(record.get("leechers")),
        age=_age_label(age_hours),
        age_hours=age_hours,
        approved=record.get("approved") is True,
        rejections=rejections,
        protocol=_optional_str(record.get("protocol")),
    )


def _release_list(
    app: Literal["sonarr", "radarr"],
    title: str,
    rows: list[dict[str, Any]],
    *,
    tvdb_id: int | None = None,
    tmdb_id: int | None = None,
    season_number: int | None = None,
    episode_id: int | None = None,
) -> ReleaseList:
    releases = [_release_info(row) for row in rows]
    approved = [item for item in releases if item.approved]
    rejected = [item for item in releases if not item.approved]
    counts: dict[str, int] = {}
    for item in releases:
        for reason in item.rejections:
            counts[reason] = counts.get(reason, 0) + 1
    reasons = [
        RejectionReason(reason=reason, count=count)
        for reason, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:12]
    ]
    rejected.sort(key=lambda item: (item.seeders is None, -(item.seeders or 0)))
    if len(approved) >= RELEASE_SAMPLE:
        sample = approved[:RELEASE_SAMPLE]
        truncated = len(releases) > len(sample)
    else:
        room = RELEASE_SAMPLE - len(approved)
        sample = approved + rejected[:room]
        truncated = len(releases) > len(sample)
    if not releases:
        message = (
            f"No releases came back for {title}. Check get_indexer_status: interactive search "
            "has to be enabled, and an anime indexer needs category 5070."
        )
    elif not approved:
        top = reasons[0].reason if reasons else "no reason recorded"
        message = f"All {len(rejected)} releases for {title} were rejected. Most common: {top}."
    else:
        message = (
            f"{len(approved)} approved and {len(rejected)} rejected for {title}. "
            "Nothing is downloaded until grab_release, and only after the user confirms."
        )
    return ReleaseList(
        app=app,
        title=title,
        tvdb_id=tvdb_id,
        tmdb_id=tmdb_id,
        season_number=season_number,
        episode_id=episode_id,
        total=len(releases),
        approved_count=len(approved),
        rejected_count=len(rejected),
        rejection_reasons=reasons,
        releases=sample,
        truncated=truncated,
        message=message,
    )


def _category_ids(value: object) -> list[int]:
    if isinstance(value, bool) or value is None:
        return []
    if isinstance(value, int):
        return [value] if value >= 0 else []
    if isinstance(value, str):
        found: list[int] = []
        for part in value.replace(";", ",").split(","):
            part = part.strip()
            if part.isdigit():
                found.append(int(part))
        return found
    if isinstance(value, list):
        found = []
        for item in value:
            found.extend(_category_ids(item))
        return found
    return []


def _indexer_categories(fields: object) -> tuple[list[int], list[int]]:
    general: list[int] = []
    anime: list[int] = []
    if isinstance(fields, list):
        for field in fields:
            if not isinstance(field, dict):
                continue
            name = str(field.get("name") or "").casefold()
            if "categor" not in name:
                continue
            ids = _category_ids(field.get("value"))
            if "anime" in name:
                anime.extend(ids)
            else:
                general.extend(ids)
    return sorted(set(general) | set(anime)), sorted(set(anime))


def _bool_flag(record: dict[str, Any], name: str) -> bool | None:
    value = record.get(name)
    if isinstance(value, bool):
        return value
    return None


def _indexer_enabled(record: dict[str, Any], fields: object) -> bool:
    if isinstance(fields, list):
        for field in fields:
            if not isinstance(field, dict):
                continue
            if str(field.get("name") or "").casefold() in {"enable", "enabled"} and isinstance(field.get("value"), bool):
                return field["value"]
    flags = [
        _bool_flag(record, "enableRss"),
        _bool_flag(record, "enableAutomaticSearch"),
        _bool_flag(record, "enableInteractiveSearch"),
    ]
    known = [flag for flag in flags if flag is not None]
    return any(known) if known else False


def _indexer_info(record: dict[str, Any]) -> IndexerInfo:
    fields = record.get("fields")
    categories, anime = _indexer_categories(fields)
    identifier = record.get("id")
    return IndexerInfo(
        id=identifier if isinstance(identifier, int) and not isinstance(identifier, bool) else 0,
        name=str(record.get("name") or "Unnamed indexer"),
        implementation=_optional_str(record.get("implementation")),
        protocol=_optional_str(record.get("protocol")),
        enabled=_indexer_enabled(record, fields),
        enable_rss=_bool_flag(record, "enableRss"),
        enable_automatic_search=_bool_flag(record, "enableAutomaticSearch"),
        enable_interactive_search=_bool_flag(record, "enableInteractiveSearch"),
        supports_search=_bool_flag(record, "supportsSearch"),
        priority=record.get("priority") if isinstance(record.get("priority"), int) and not isinstance(record.get("priority"), bool) else None,
        categories=categories,
        anime_categories=anime,
    )


def _health_items(payload: Any) -> list[HealthItem]:
    if not isinstance(payload, list):
        return []
    items: list[HealthItem] = []
    for record in payload:
        if not isinstance(record, dict):
            continue
        kind = _optional_str(record.get("type"))
        if kind is not None and kind.casefold() == "ok":
            continue
        message = _optional_str(record.get("message"))
        if not message:
            continue
        items.append(HealthItem(type=kind, source=_optional_str(record.get("source")), message=message))
    return items


def _indexer_status_message(source: Source, errors: list[str]) -> str:
    if source == "sonarr":
        scope = "Queried Sonarr only. radarr is null because Radarr was not requested."
    elif source == "radarr":
        scope = "Queried Radarr only. sonarr is null because Sonarr was not requested."
    else:
        scope = "Queried Sonarr and Radarr."
    gaps = (
        "sonarr_failures and radarr_failures stay empty because Sonarr and Radarr do not implement "
        "GET /api/v3/indexerstatus (that route returns HTTP 404). Indexer backoff is in sonarr_health "
        "and radarr_health, from checks such as IndexerStatusCheck and IndexerLongTermStatusCheck."
    )
    if not errors:
        return f"{scope} {gaps}"
    return (
        f"{scope} {gaps} Failed endpoints are named in errors. "
        "Results from the other endpoints are still included."
    )


async def _optional_get(client: ArrClient, path: str) -> tuple[Any, str | None]:
    try:
        return await client.get(path), None
    except ToolError as exc:
        return None, f"{client.name} GET {path} failed: {exc}"


def _history_result(app: Literal["sonarr", "radarr"], title: str, payload: Any) -> HistoryResult:
    records, _truncated = _queue_records(payload)
    total = None
    if isinstance(payload, dict) and isinstance(payload.get("totalRecords"), int):
        total = payload["totalRecords"]
    events = [_history_event(record) for record in records]
    if events:
        message = f"{len(events)} recent history events for {title}."
    else:
        message = f"No history for {title}."
    return HistoryResult(app=app, title=title, total_records=total if total is not None else len(events), events=events, message=message)


def _history_event(record: dict[str, Any]) -> HistoryEvent:
    data = record.get("data") if isinstance(record.get("data"), dict) else {}
    reason = _optional_str(data.get("message") or data.get("reason") or data.get("status"))
    return HistoryEvent(
        event_type=_optional_str(record.get("eventType")) or "unknown",
        date=_optional_str(record.get("date")),
        title=_optional_str(record.get("sourceTitle")),
        quality=_release_quality(record),
        indexer=_optional_str(data.get("indexer")),
        reason=reason,
        download_client=_optional_str(data.get("downloadClient") or data.get("downloadClientName")),
    )


def build_server(settings: Settings, sonarr: ArrClient, radarr: ArrClient) -> MCPServer:
    library = Library(settings, sonarr, radarr)

    @asynccontextmanager
    async def lifespan(_server: MCPServer):
        try:
            yield None
        finally:
            await sonarr.aclose()
            await radarr.aclose()

    mcp = MCPServer(
        "arr-mcp",
        instructions=INSTRUCTIONS,
        version=__version__,
        lifespan=lifespan,
    )

    @mcp.tool(annotations=_READ)
    async def search_movies(
        query: Annotated[str, Field(min_length=1, max_length=200, description="Movie title or partial title.")],
    ) -> MovieSearch:
        """Search Radarr for movies by title.

        Returns year, TMDB id, a short overview, and whether each match is already in the library.
        Call this before add_movie and pass the tmdb_id of the match the user wants. Do not invent ids.
        """
        return await library.search_movies(query)

    @mcp.tool(annotations=_READ)
    async def search_series(
        query: Annotated[str, Field(min_length=1, max_length=200, description="Series title or partial title.")],
    ) -> SeriesSearch:
        """Search Sonarr for TV series by title.

        Returns year, TVDB id, series type, a short overview, whether each match is already in the library,
        and each season with its episode count. Use the season numbers when the user wants only some seasons.
        Call this before add_series and pass the tvdb_id of the match the user wants.
        If series_type is anime, or the user asked for anime, pass anime=true when adding so it uses /anime.
        """
        return await library.search_series(query)

    @mcp.tool(annotations=_ADD)
    async def add_movie(
        tmdb_id: Annotated[int, Field(gt=0, description="TMDB id from search_movies.")],
        quality_profile: Annotated[
            str | None,
            Field(description="Quality profile name or id. Omit to use the configured profile, or the lowest id."),
        ] = None,
        root_folder: Annotated[
            str | None,
            Field(description="Radarr root folder. Omit to use /movies."),
        ] = None,
        search: Annotated[bool, Field(description="Search indexers immediately after adding.")] = True,
        minimum_availability: Annotated[
            Availability,
            Field(description="When Radarr may grab the movie. released is the usual choice."),
        ] = "released",
    ) -> AddMovieResult:
        """Add a movie to Radarr and search for a release.

        Use the tmdb_id from search_movies. If it is already in the library, nothing is added.
        Defaults: configured quality profile (or the first profile), root folder /movies, monitored, search on add.
        """
        return await library.add_movie(tmdb_id, quality_profile, root_folder, search, minimum_availability)

    @mcp.tool(annotations=_ADD)
    async def add_series(
        tvdb_id: Annotated[int, Field(gt=0, description="TVDB id from search_series.")],
        quality_profile: Annotated[
            str | None,
            Field(description="Quality profile name or id. Omit to use the configured profile, or the lowest id."),
        ] = None,
        root_folder: Annotated[
            str | None,
            Field(
                description="Sonarr root folder. Omit for /tv, or /anime when anime=true or series_type is anime."
            ),
        ] = None,
        anime: Annotated[
            bool,
            Field(description="Request this as anime: series type anime and the /anime root folder."),
        ] = False,
        series_type: Annotated[
            SeriesTypeName | None,
            Field(description="standard, daily, or anime. Omit with anime=false for a normal series."),
        ] = None,
        monitor: Annotated[
            MonitorMode,
            Field(description="all monitors every episode. future monitors episodes that air from now on. Ignored when seasons is set."),
        ] = "all",
        search: Annotated[
            bool,
            Field(description="Search indexers after adding. With seasons, only those seasons are searched."),
        ] = True,
        seasons: Annotated[
            list[int] | None,
            Field(
                description=(
                    "Season numbers to monitor, such as [2]. Other seasons are left unmonitored and are not searched. "
                    "Omit to use monitor (all or future). Season 0 is specials."
                )
            ),
        ] = None,
    ) -> AddSeriesResult:
        """Add a series to Sonarr and search for episodes.

        Use the tvdb_id from search_series. If it is already in the library, nothing is added;
        use monitor_series_seasons to change seasons on a show that is already there.
        Defaults: series type standard, root folder /tv, monitor all, search on add.
        For anime, set anime=true so Sonarr uses series type anime and the /anime root folder.
        Pass seasons to monitor and search only those seasons, for example [2].
        """
        return await library.add_series(
            tvdb_id, quality_profile, root_folder, anime, series_type, monitor, search, seasons
        )

    @mcp.tool(annotations=_CHANGE)
    async def monitor_series_seasons(
        tvdb_id: Annotated[int, Field(gt=0, description="TVDB id from search_series or get_title_status.")],
        seasons: Annotated[
            list[int],
            Field(
                min_length=1,
                description="Season numbers to monitor and search, such as [3]. Other seasons are left unchanged. Season 0 is specials.",
            ),
        ],
        search: Annotated[bool, Field(description="Search indexers for each of these seasons after monitoring them.")] = True,
    ) -> MonitorSeasonsResult:
        """Monitor and search specific seasons of a series that is already in Sonarr.

        Use this to add a season of a show the user already has, for example season 3.
        The series must already be in the library. Other seasons are not unmonitored.
        Season numbers come from search_series or get_title_status.
        """
        return await library.monitor_series_seasons(tvdb_id, seasons, search)

    @mcp.tool(annotations=_REMOVE)
    async def remove_queue_item(
        app: Annotated[Literal["sonarr", "radarr"], Field(description="sonarr for a TV download, radarr for a movie.")],
        queue_id: Annotated[int, Field(gt=0, description="Queue id from get_queue.")],
        blocklist: Annotated[
            bool,
            Field(description="Blocklist this release so it is not grabbed again."),
        ] = False,
        search: Annotated[
            bool,
            Field(description="After removal, search for a different release of the same episode or movie."),
        ] = False,
    ) -> RemoveQueueResult:
        """Remove one queue item. Only call after the user explicitly confirms.

        Deletes the download from the download client. Set blocklist true to stop that release
        from being grabbed again. Set search true to start a replacement search for the episode
        or movie after it is removed. Get the queue id from get_queue. Use this for a stalled
        download only after the user confirms they want it removed.
        """
        return await library.remove_queue_item(app, queue_id, blocklist, search)

    @mcp.tool(annotations=_READ)
    async def list_releases(
        kind: Annotated[Literal["movie", "series"], Field(description="series for Sonarr, movie for Radarr.")],
        tmdb_id: Annotated[int | None, Field(gt=0, description="TMDB id, for a movie.")] = None,
        tvdb_id: Annotated[int | None, Field(gt=0, description="TVDB id, for a series.")] = None,
        season_number: Annotated[
            int | None,
            Field(ge=0, description="Sonarr season to search. Season 0 is specials. Required for a series unless episode_id is set."),
        ] = None,
        episode_id: Annotated[
            int | None,
            Field(gt=0, description="Sonarr episode id. If set, this is searched instead of season_number."),
        ] = None,
    ) -> ReleaseList:
        """Search indexers and show why each release was approved or rejected.

        Interactive search can take up to 60 seconds. Use this when an add grabbed nothing
        and the queue is empty. For a series, pass season_number from search_series or
        get_title_status, or Sonarr's episode_id. The result counts approved versus rejected
        releases and lists the most common rejection reasons. Approved releases are not
        downloaded; call grab_release only after the user confirms.
        """
        return await library.list_releases(kind, tmdb_id, tvdb_id, season_number, episode_id)

    @mcp.tool(annotations=_READ)
    async def get_indexer_status(
        source: Annotated[Source, Field(description="sonarr, radarr, or both.")] = "both",
    ) -> IndexerStatusReport:
        """Show indexer flags, categories, and health warnings.

        Use this when a search returns nothing. enable_automatic_search must be true for an
        add to search that indexer, and enable_interactive_search must be true for list_releases.
        Anime needs category 5070 in categories or anime_categories. health is GET /api/v3/health.
        Sonarr and Radarr do not implement GET /api/v3/indexerstatus, so the failures lists stay
        empty and indexer backoff is reported in health instead. source says which app was queried:
        the other app is null because it was not requested, not because the call failed.
        A failed indexer or health call is named in errors and does not clear the other results.
        """
        return await library.get_indexer_status(source)

    @mcp.tool(annotations=_READ)
    async def get_history(
        kind: Annotated[Literal["movie", "series"], Field(description="series for Sonarr, movie for Radarr.")],
        tmdb_id: Annotated[int | None, Field(gt=0, description="TMDB id, for a movie.")] = None,
        tvdb_id: Annotated[int | None, Field(gt=0, description="TVDB id, for a series.")] = None,
        limit: Annotated[int, Field(ge=1, le=100, description="How many recent events to return.")] = 25,
    ) -> HistoryResult:
        """Show recent grabs, failures, and imports for one series or movie.

        Each event includes the type (grabbed, downloadFailed, downloadFolderImported, and others),
        when it happened, the release title, quality, indexer, and the reason Sonarr or Radarr
        recorded. Use this when the queue is empty and you need to see whether a search grabbed
        something that then failed or was imported.
        """
        return await library.get_history(kind, tmdb_id, tvdb_id, limit)

    @mcp.tool(annotations=_CHANGE)
    async def grab_release(
        app: Annotated[Literal["sonarr", "radarr"], Field(description="sonarr for a series release, radarr for a movie.")],
        guid: Annotated[str, Field(min_length=1, max_length=500, description="guid from list_releases.")],
        indexer_id: Annotated[int, Field(gt=0, description="indexer_id from the same list_releases result.")],
    ) -> GrabReleaseResult:
        """Download one release. Only call after the user explicitly confirms.

        guid and indexer_id must come from a recent list_releases result. Sonarr and Radarr
        only accept a release that is still in that search cache. If the grab says the release
        is not cached, call list_releases again and use the new guid.
        """
        return await library.grab_release(app, guid, indexer_id)

    @mcp.tool(annotations=_READ)
    async def list_quality_profiles(
        source: Annotated[Source, Field(description="sonarr, radarr, or both.")] = "both",
    ) -> QualityProfileList:
        """List Sonarr and Radarr quality profiles (id and name).

        Pass one of these names or ids to add_movie or add_series. If a name is omitted when adding,
        the server uses SONARR_QUALITY_PROFILE / RADARR_QUALITY_PROFILE, or the profile with the lowest id.
        """
        return await library.list_quality_profiles(source)

    @mcp.tool(annotations=_READ)
    async def list_root_folders(
        source: Annotated[Source, Field(description="sonarr, radarr, or both.")] = "both",
    ) -> RootFolderList:
        """List Sonarr and Radarr root folders, whether each is accessible, and free space.

        Sonarr on this server has /tv for shows and /anime for anime. Radarr has /movies.
        """
        return await library.list_root_folders(source)

    @mcp.tool(annotations=_READ)
    async def get_queue(
        source: Annotated[Source, Field(description="sonarr, radarr, or both.")] = "both",
    ) -> QueueSnapshot:
        """Show the Sonarr and Radarr download queue with progress.

        Each item includes id, status, tracked_download_state, error_message, and status_messages.
        stalled is true when the download is stuck, for example qBittorrent stalledDL or no seeds:
        status is often warning while tracked_download_state stays downloading.
        An empty items list with no errors means nothing is downloading.
        Do not remove an item unless the user explicitly confirms; then call remove_queue_item with the id.
        """
        return await library.get_queue(source)

    @mcp.tool(annotations=_READ)
    async def get_calendar(
        days: Annotated[
            int,
            Field(ge=1, le=30, description="How many days after today (UTC) to include."),
        ] = 7,
        source: Annotated[Source, Field(description="sonarr, radarr, or both.")] = "both",
    ) -> CalendarResult:
        """Show upcoming monitored episodes and movie releases.

        Covers today through the given number of days ahead, in UTC. Episodes include series title,
        season, and episode. Movies include the release date Radarr is using.
        """
        return await library.get_calendar(days, source)

    @mcp.tool(annotations=_READ)
    async def get_title_status(
        kind: Annotated[Literal["movie", "series"], Field(description="movie for Radarr, series for Sonarr.")],
        tmdb_id: Annotated[int | None, Field(gt=0, description="TMDB id, for a movie.")] = None,
        tvdb_id: Annotated[int | None, Field(gt=0, description="TVDB id, for a series.")] = None,
        title: Annotated[
            str | None,
            Field(description="Title to look up when you do not have an id yet. Ids are more reliable."),
        ] = None,
    ) -> TitleStatus:
        """Check whether a movie or series is in the library and how complete it is.

        Prefer tmdb_id or tvdb_id from a search. A title that matches more than one result is returned
        as candidates instead of guessing. Series include season numbers and episode counts, whether or
        not the show is already in the library. For a series already in Sonarr, each season lists
        episodes that are not monitored (episode number, title, air date, monitored) and next_airing
        is the soonest episode that has not aired yet. Use that to see why a monitored season can
        still show fewer monitored episodes than its total, for example 35 of 37. In-library movies
        include whether a file exists, its quality, and size. Matching queue items are included.
        """
        return await library.get_title_status(kind, tmdb_id, tvdb_id, title)

    return mcp


def create_app(
    settings: Settings,
    *,
    sonarr: ArrClient | None = None,
    radarr: ArrClient | None = None,
):
    """ASGI app: token check, then stateless Streamable HTTP at /mcp."""
    sonarr_client = sonarr or ArrClient("Sonarr", settings.sonarr_url, settings.sonarr_api_key)
    radarr_client = radarr or ArrClient("Radarr", settings.radarr_url, settings.radarr_api_key)
    server = build_server(settings, sonarr_client, radarr_client)
    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        host=settings.host,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=settings.allowed_hosts,
            allowed_origins=settings.allowed_origins,
        ),
    )
    app.add_middleware(BearerOrPathTokenMiddleware, token=settings.token)
    return app
