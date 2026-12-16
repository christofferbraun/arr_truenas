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


class EpisodeInfo(BaseModel):
    season_number: int
    episode_number: int
    title: str | None = None
    air_date: str | None = Field(
        default=None,
        description="Sonarr airDateUtc when present, otherwise the calendar airDate.",
    )
    monitored: bool | None = None


class SeasonInfo(BaseModel):
    season_number: int
    episode_count: int | None = None
    episode_file_count: int | None = None
    monitored: bool | None = None
    unmonitored_episodes: list[EpisodeInfo] = Field(
        default_factory=list,
        description="Episodes in this season with monitored false. Populated by get_title_status for a series already in Sonarr.",
    )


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
    next_airing: EpisodeInfo | None = Field(
        default=None,
        description="Soonest episode whose air time is still in the future, including episodes that are not monitored.",
    )
    queue: list[QueueItem] = Field(default_factory=list)
    message: str


class RejectionReason(BaseModel):
    reason: str
    count: int


class ReleaseInfo(BaseModel):
    guid: str | None = None
    indexer_id: int | None = None
    title: str
    indexer: str | None = None
    quality: str | None = None
    size: str | None = None
    seeders: int | None = None
    leechers: int | None = None
    age: str | None = None
    age_hours: float | None = None
    approved: bool
    rejections: list[str] = Field(default_factory=list)
    protocol: str | None = None


class ReleaseList(BaseModel):
    app: Literal["sonarr", "radarr"]
    title: str
    tvdb_id: int | None = None
    tmdb_id: int | None = None
    season_number: int | None = None
    episode_id: int | None = None
    total: int
    approved_count: int
    rejected_count: int
    rejection_reasons: list[RejectionReason] = Field(default_factory=list)
    releases: list[ReleaseInfo] = Field(default_factory=list)
    truncated: bool = False
    message: str


class GrabReleaseResult(BaseModel):
    grabbed: bool
    app: Literal["sonarr", "radarr"]
    guid: str
    indexer_id: int
    title: str | None = None
    message: str


class IndexerInfo(BaseModel):
    id: int
    name: str
    implementation: str | None = None
    protocol: str | None = None
    enabled: bool
    enable_rss: bool | None = None
    enable_automatic_search: bool | None = None
    enable_interactive_search: bool | None = None
    supports_search: bool | None = None
    priority: int | None = None
    categories: list[int] = Field(default_factory=list)
    anime_categories: list[int] = Field(
        default_factory=list,
        description="Category ids from an animeCategories field. 5070 is the usual anime category.",
    )


class IndexerFailure(BaseModel):
    indexer_id: int | None = None
    disabled_till: str | None = None
    most_recent_failure: str | None = None
    initial_failure: str | None = None
    escalation_level: int | None = None


class HealthItem(BaseModel):
    type: str | None = None
    source: str | None = None
    message: str


class IndexerStatusReport(BaseModel):
    source: Literal["sonarr", "radarr", "both"]
    sonarr: list[IndexerInfo] | None = Field(
        default=None,
        description="Null when Sonarr was not queried, or when GET /api/v3/indexer failed. An empty list means Sonarr has no indexers.",
    )
    radarr: list[IndexerInfo] | None = Field(
        default=None,
        description="Null when Radarr was not queried, or when GET /api/v3/indexer failed. An empty list means Radarr has no indexers.",
    )
    sonarr_failures: list[IndexerFailure] = Field(
        default_factory=list,
        description="Always empty. Sonarr does not implement GET /api/v3/indexerstatus. Indexer backoff is in sonarr_health.",
    )
    radarr_failures: list[IndexerFailure] = Field(
        default_factory=list,
        description="Always empty. Radarr does not implement GET /api/v3/indexerstatus. Indexer backoff is in radarr_health.",
    )
    sonarr_health: list[HealthItem] = Field(default_factory=list)
    radarr_health: list[HealthItem] = Field(default_factory=list)
    message: str
    errors: list[str] = Field(
        default_factory=list,
        description="One entry per failed endpoint. The path is in the text. Other fields from successful calls are still filled.",
    )


class HistoryEvent(BaseModel):
    event_type: str
    date: str | None = None
    title: str | None = None
    quality: str | None = None
    indexer: str | None = None
    reason: str | None = None
    download_client: str | None = None


class HistoryResult(BaseModel):
    app: Literal["sonarr", "radarr"]
    title: str
    total_records: int | None = None
    events: list[HistoryEvent] = Field(default_factory=list)
    message: str
