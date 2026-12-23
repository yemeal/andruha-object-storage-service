"""Валидирует исходники и создаёт неподвижный и анимированный кадры."""

import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from app.application.services.banners import RenderedBanner
from app.domain.banners import BannerCrop, BannerLimits
from app.domain.storage import InvalidObjectContentError, StorageError
from app.infrastructure import banner_decoder
from app.infrastructure.media import DECODER_ENV, IMAGE_FORMATS

DECODER = Path(banner_decoder.__file__).resolve()
DECODER_ERRORS = {
    banner_decoder.INVALID_MEDIA: "media_type_mismatch",
    banner_decoder.INVALID_DIMENSIONS: "banner_dimensions_out_of_range",
    banner_decoder.INVALID_ANIMATION: "banner_animation_out_of_range",
    banner_decoder.INVALID_CROP: "banner_crop_invalid",
    banner_decoder.INVALID_SIZE: "size_out_of_range",
}
MAX_OUTPUT_BYTES = 12 * 1024**2


class BannerRenderer:
    def __init__(self, limits: BannerLimits) -> None:
        self._limits = limits

    def verify(self, source: bytes, media_type: str) -> None:
        self._run(source, media_type, None)

    def crop(self, source: bytes, media_type: str, crop: BannerCrop) -> RenderedBanner:
        rendered = self._run(source, media_type, crop)
        if rendered is None:
            raise StorageError("backend_unavailable")
        return rendered

    def _run(
        self, source: bytes, media_type: str, crop: BannerCrop | None
    ) -> RenderedBanner | None:
        if media_type not in IMAGE_FORMATS:
            raise InvalidObjectContentError("media_type_mismatch")
        limits = self._limits
        if len(source) > limits.max_bytes:
            raise InvalidObjectContentError("size_out_of_range")
        arguments = [
            sys.executable,
            "-I",
            str(DECODER),
            IMAGE_FORMATS[media_type],
            str(limits.max_bytes),
            str(limits.max_side),
            str(limits.max_frames),
            str(limits.max_duration_ms),
            str(limits.max_total_pixels),
        ]
        if crop is not None:
            arguments.extend(
                str(value) for value in (crop.x, crop.y, crop.width, crop.height)
            )
        try:
            with TemporaryDirectory() as directory:
                # Декодер получает только байты и проверенные числовые параметры.
                subprocess.run(  # nosemgrep
                    arguments,
                    cwd=directory,
                    env=DECODER_ENV,
                    input=source,
                    timeout=20 if crop is not None else 8,
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                if crop is None:
                    return None
                poster_path = Path(directory) / "poster.webp"
                result_path = Path(directory) / "result.webp"
                if not result_path.exists():
                    result_path = poster_path
                if (
                    max(poster_path.stat().st_size, result_path.stat().st_size)
                    > MAX_OUTPUT_BYTES
                ):
                    raise InvalidObjectContentError("size_out_of_range")
                return RenderedBanner(
                    result_path.read_bytes(), poster_path.read_bytes()
                )
        except subprocess.CalledProcessError as error:
            code = DECODER_ERRORS.get(error.returncode)
            if code is not None:
                raise InvalidObjectContentError(code) from error
            raise StorageError("backend_unavailable") from error
        except subprocess.TimeoutExpired as error:
            raise InvalidObjectContentError("banner_animation_out_of_range") from error
        except OSError as error:
            raise StorageError("backend_unavailable") from error
