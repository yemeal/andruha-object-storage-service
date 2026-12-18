"""Рендеринг статических вариантов в изолированных по времени процессах."""

import os
import subprocess
import sys
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory

from imageio_ffmpeg import get_ffmpeg_exe

from app.application.services.variants import PreparedVariants
from app.domain.storage import VARIANT_SIZES, StorageError, Variant
from app.infrastructure.decode_image import MAX_PIXELS, MICRO_PREVIEW_SIZE

IMAGE_FORMATS = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
    "image/webp": "WEBP",
    "image/gif": "GIF",
}
DECODER = Path(__file__).with_name("decode_image.py").resolve()
DECODER_ENV = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}


@cache
def _ffmpeg() -> str:
    try:
        return get_ffmpeg_exe()
    except RuntimeError as error:
        raise StorageError("backend_unavailable") from error


def _poster(clip: bytes, directory: Path, timeout: int) -> bytes:
    # MP4 может содержать индекс в конце, поэтому нужен файл с произвольным доступом.
    (directory / "source.mp4").write_bytes(clip)
    side = VARIANT_SIZES[Variant.PREVIEW]
    scale = (
        f"scale='min({side},iw)':'min({side},ih)':force_original_aspect_ratio=decrease"
    )
    # Argument vector is fixed; untrusted clip bytes stay in the private file only.
    subprocess.run(  # nosemgrep
        [
            _ffmpeg(),
            "-nostdin",
            "-max_alloc",
            str(128 * 1024**2),
            "-max_pixels",
            str(MAX_PIXELS),
            "-threads",
            "1",
            "-filter_threads",
            "1",
            "-protocol_whitelist",
            "file",
            "-enable_drefs",
            "0",
            "-f",
            "mov",
            "-i",
            "source.mp4",
            "-map",
            "0:V:0",
            "-frames:v",
            "1",
            "-vf",
            scale,
            "-threads",
            "1",
            "poster.png",
        ],
        cwd=directory,
        env=DECODER_ENV,
        timeout=timeout,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    poster = directory / "poster.png"
    if not poster.is_file():
        raise StorageError("variant_unavailable")
    return poster.read_bytes()


class MediaRenderer:
    def render(
        self, original: bytes, media_type: str, missing: tuple[Variant, ...]
    ) -> dict[Variant, bytes]:
        outputs = self._render_sizes(
            original, media_type, tuple(VARIANT_SIZES[item] for item in missing), 12
        )
        return {item: outputs[VARIANT_SIZES[item]] for item in missing}

    def prepare(self, original: bytes, media_type: str) -> PreparedVariants:
        """Один декодер для трёх размеров с ограниченным временем финализации."""
        outputs = self._render_sizes(
            original, media_type, (*VARIANT_SIZES.values(), MICRO_PREVIEW_SIZE), 3
        )
        return PreparedVariants(
            outputs.get(MICRO_PREVIEW_SIZE),
            {item: outputs[size] for item, size in VARIANT_SIZES.items()},
        )

    def _render_sizes(
        self, original: bytes, media_type: str, sizes: tuple[int, ...], timeout: int
    ) -> dict[int, bytes]:
        try:
            with TemporaryDirectory() as directory:
                if media_type == "video/mp4":
                    original = _poster(original, Path(directory), timeout)
                    media_type = "image/png"
                image_format = IMAGE_FORMATS.get(media_type)
                if image_format is None:
                    raise StorageError("variant_unavailable")
                # Fixed decoder path and enum sizes; image bytes arrive on stdin.
                subprocess.run(  # nosemgrep
                    [
                        sys.executable,
                        "-I",
                        str(DECODER),
                        image_format,
                        *(str(size) for size in sizes),
                    ],
                    cwd=directory,
                    env=DECODER_ENV,
                    input=original,
                    timeout=timeout,
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                outputs = {
                    size: path.read_bytes()
                    for size in sizes
                    if (path := Path(directory) / f"{size}.webp").is_file()
                }
                if any(
                    size not in outputs for size in sizes if size != MICRO_PREVIEW_SIZE
                ):
                    raise StorageError("variant_unavailable")
                return outputs
        except subprocess.SubprocessError as error:
            raise StorageError("variant_unavailable") from error
        except OSError as error:
            raise StorageError("backend_unavailable") from error
