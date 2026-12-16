"""Tool result models. Field names are the contract an assistant sees."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class MovieMatch(BaseModel):
    title: str
    year: int | None = None
    tmdb_id: int
    overview: str = ""
    in_library: bool
    status: str | None = None


class MovieSearch(BaseModel):
    query: str
    results: list[MovieMatch]


class SeasonInfo(BaseModel):
    season_number: int
    episode_count: int | None = None
    episode_file_count: int | None = None
    monitored: bool | None = None


class SeriesMatch(BaseModel):
    title: str
    year: int | None = None
    tvdb_id: int
    overview: str = ""
    in_library: bool
    series_type: str | None = None
    status: str | None = None
    network: str | None = None
    seasons: list[SeasonInfo] = Field(default_factory=list)


class SeriesSearch(BaseModel):
    query: str
    results: list[SeriesMatch]


class AddMovieResult(BaseModel):
    added: bool
    already_in_library: bool
    title: str
    year: int | None = None
    tmdb_id: int
    quality_profile: str
    root_folder: str
    search_started: bool
    message: str


class AddSeriesResult(BaseModel):
    added: bool
    already_in_library: bool
    title: str
    year: int | None = None
    tvdb_id: int
    series_type: str
    monitor: str
    seasons_monitored: list[int] = Field(default_factory=list)
    quality_profile: str
    root_folder: str
    search_started: bool
    message: str


class MonitorSeasonsResult(BaseModel):
    title: str
    year: int | None = None
    tvdb_id: int
    seasons: list[int]
    search_started: bool
    message: str


class RemoveQueueResult(BaseModel):
    removed: bool
    app: Literal["sonarr", "radarr"]
    queue_id: int
    title: str
    blocklisted: bool
    search_started: bool
    message: str


class QualityProfileInfo(BaseModel):
    id: int
    name: str


class QualityProfileList(BaseModel):
    sonarr: list[QualityProfileInfo] | None = None
    radarr: list[QualityProfileInfo] | None = None
    errors: list[str] = Field(default_factory=list)


class RootFolderInfo(BaseModel):
    path: str
    accessible: bool
    free_space: str | None = None
    free_space_bytes: int | None = None


class RootFolderList(BaseModel):
    sonarr: list[RootFolderInfo] | None = None
    radarr: list[RootFolderInfo] | None = None
    errors: list[str] = Field(default_factory=list)


class QueueItem(BaseModel):
    id: int | None = Field(default=None, description="Queue id. Pass this to remove_queue_item.")
    app: Literal["sonarr", "radarr"]
    title: str
    status: str | None = Field(
        default=None,
        description="Queue status: downloading, queued, paused, completed, delay, warning, or failed.",
    )
    tracked_download_status: str | None = Field(
        default=None,
        description="ok, warning, or error. warning with a stalled message means the torrent is not moving.",
    )
    tracked_download_state: str | None = Field(
        default=None,
        description="trackedDownloadState, such as downloading or importPending. A stalled torrent often stays on downloading.",
    )
    error_message: str | None = Field(
        default=None,
        description="Raw errorMessage. Stalled qBittorrent downloads say stalledDL or no seeds here or in status_messages.",
    )
    status_messages: list[str] = Field(
        default_factory=list,
        description="Every queue status message, including the download client stall reason.",
    )
    stalled: bool = Field(
        default=False,
        description="True when status, trackedDownloadState, errorMessage, or status messages say stalled, stalledDL, no seeds, or no connections.",
    )
    progress_percent: float | None = None
    size: str | None = None
    size_left: str | None = None
    time_left: str | None = None
    indexer: str | None = None
    download_client: str | None = None
    protocol: str | None = None
    error: str | None = Field(
        default=None,
        description="Short problem text: errorMessage, or the first status message when errorMessage is empty.",
    )


class QueueSnapshot(BaseModel):
    items: list[QueueItem]
    truncated: bool = False
    errors: list[str] = Field(default_factory=list)


class CalendarEntry(BaseModel):
    app: Literal["sonarr", "radarr"]
    title: str
    detail: str | None = None
    when: str | None = None
    has_file: bool | None = None
    monitored: bool | None = None
    tvdb_id: int | None = None
    tmdb_id: int | None = None


class CalendarResult(BaseModel):
    start: str
    end: str
    entries: list[CalendarEntry]
    errors: list[str] = Field(default_factory=list)


class TitleCandidate(BaseModel):
    title: str
    year: int | None = None
    tmdb_id: int | None = None
    tvdb_id: int | None = None
    in_library: bool
    seasons: list[SeasonInfo] = Field(default_factory=list)


class TitleStatus(BaseModel):
    kind: Literal["movie", "series"]
    ambiguous: bool = False
    candidates: list[TitleCandidate] = Field(default_factory=list)
    in_library: bool | None = None
    title: str | None = None
    year: int | None = None
    tmdb_id: int | None = None
    tvdb_id: int | None = None
    overview: str | None = None
    monitored: bool | None = None
    status: str | None = None
    series_type: str | None = None
    has_file: bool | None = None
    quality: str | None = None
    path: str | None = None
    root_folder: str | None = None
    size: str | None = None
    episode_file_count: int | None = None
    episode_count: int | None = None
    total_episode_count: int | None = None
    percent_of_episodes: float | None = None
    seasons: list[SeasonInfo] = Field(default_factory=list)
    queue: list[QueueItem] = Field(default_factory=list)
    message: str
