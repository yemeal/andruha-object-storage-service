"""Нормализованный кадр и ограничения личного баннера."""

import math
from dataclasses import dataclass

from app.domain.storage import BANNER_SOURCE_MAX_BYTES, StorageError


@dataclass(frozen=True, slots=True)
class BannerCrop:
    x: float
    y: float
    width: float
    height: float

    def __post_init__(self) -> None:
        if (
            not all(
                math.isfinite(value)
                for value in (self.x, self.y, self.width, self.height)
            )
            or min(self.x, self.y) < 0
            or min(self.width, self.height) <= 0
            or self.x + self.width > 1 + 1e-9
            or self.y + self.height > 1 + 1e-9
        ):
            raise StorageError("banner_crop_invalid")


@dataclass(frozen=True, slots=True)
class BannerLimits:
    max_bytes: int = BANNER_SOURCE_MAX_BYTES
    max_side: int = 2048
    max_frames: int = 60
    max_duration_ms: int = 6000
    max_total_pixels: int = 75_000_000

    def __post_init__(self) -> None:
        if (
            min(
                self.max_bytes,
                self.max_side,
                self.max_frames,
                self.max_duration_ms,
                self.max_total_pixels,
            )
            < 1
        ):
            raise ValueError("Banner limits must be positive")
