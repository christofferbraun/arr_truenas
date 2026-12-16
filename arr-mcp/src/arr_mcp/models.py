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


class SeriesMatch(BaseModel):
    title: str
    year: int | None = None
    tvdb_id: int
    overview: str = ""
    in_library: bool
    series_type: str | None = None
    status: str | None = None
    network: str | None = None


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
    quality_profile: str
    root_folder: str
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
    app: Literal["sonarr", "radarr"]
    title: str
    status: str | None = None
    tracked_download_status: str | None = None
    tracked_download_state: str | None = None
    progress_percent: float | None = None
    size: str | None = None
    size_left: str | None = None
    time_left: str | None = None
    indexer: str | None = None
    protocol: str | None = None
    error: str | None = None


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
    queue: list[QueueItem] = Field(default_factory=list)
    message: str
