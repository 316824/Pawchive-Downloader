from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Artwork:
    """One Pixiv illustration card discovered from a user's artwork list."""
    artwork_id: str
    title: str
    artwork_url: str
    cover_url: str
    page_count: int = 1
    is_r18: bool = False
    original_urls: tuple[str, ...] = ()

    @property
    def safe_title(self) -> str:
        return self.title.strip() or self.artwork_id or "untitled"

    @property
    def safe_key(self) -> str:
        return self.artwork_id.strip() or "unknown"


Illustration = Artwork


@dataclass(frozen=True)
class DownloadFile:
    artwork_id: str
    page_number: int
    url: str
    filename: str
    title: str
    artwork_url: str


@dataclass(frozen=True)
class DownloadPlan:
    user_id: str
    files: tuple[DownloadFile, ...]


@dataclass
class DownloadOptions:
    output_dir: Path
    separate_folders: bool = True
    number_files: bool = False
    start_number: int = 1
    overwrite: bool = False


@dataclass
class DownloadResult:
    artwork_id: str
    title: str
    files: list[Path] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ScanResult:
    user_id: str
    profile_url: str
    artworks: tuple[Artwork, ...]
    pages_scanned: int
    reached_limit: bool = False

    @property
    def artwork_count(self) -> int:
        return len(self.artworks)

    @property
    def image_count(self) -> int:
        return sum(max(1, item.page_count) for item in self.artworks)

    @property
    def illustrations(self) -> tuple[Artwork, ...]:
        """Compatibility alias for earlier scanner drafts."""
        return self.artworks


ScanSummary = ScanResult
