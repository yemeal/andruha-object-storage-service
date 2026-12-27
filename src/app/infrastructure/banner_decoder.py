"""Декодирует и обрезает изображение баннера в отдельном процессе."""

import math
import sys
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

OUTPUT_SIZE = (960, 360)
INVALID_MEDIA = 2
INVALID_DIMENSIONS = 3
INVALID_ANIMATION = 4
INVALID_CROP = 5
INVALID_SIZE = 6


def _crop_box(
    size: tuple[int, int], crop: tuple[float, ...]
) -> tuple[int, int, int, int]:
    x, y, width, height = crop
    iw, ih = size
    # Округление внутрь не раскрывает соседние пиксели вне выбранного кадра.
    left = math.ceil(x * iw - 1e-8)
    top = math.ceil(y * ih - 1e-8)
    right = min(iw, math.floor((x + width) * iw + 1e-8))
    bottom = min(ih, math.floor((y + height) * ih + 1e-8))
    # Округление внутрь может отнять почти два пикселя по каждой оси.
    # Пропорции проверяем в исходных координатах, площадь — в целых.
    if right <= left or bottom <= top or abs(width * iw - height * ih * 8 / 3) > 4:
        raise SystemExit(INVALID_CROP)
    return left, top, right, bottom


def decode(
    content: bytes,
    image_format: str,
    max_side: int,
    max_frames: int,
    max_duration: int,
    max_pixels: int,
    crop: tuple[float, ...],
) -> None:
    with Image.open(BytesIO(content), formats=[image_format]) as image:
        if max(image.size) > max_side:
            raise SystemExit(INVALID_DIMENSIONS)
        frames: list[Image.Image] = []
        durations: list[int] = []
        index = 0
        duration = 0
        pixels = 0
        loop = image.info.get("loop", 1)
        while True:
            try:
                image.seek(index)
            except EOFError:
                break
            if max(image.size) > max_side:
                raise SystemExit(INVALID_DIMENSIONS)
            pixels += image.width * image.height
            if (
                index >= max_frames
                or pixels > max_pixels
                or (index and image_format not in {"GIF", "WEBP"})
            ):
                raise SystemExit(INVALID_ANIMATION)
            image.load()
            frame_duration = int(image.info.get("duration", 100)) or 100
            duration += frame_duration
            if index and duration > max_duration:
                raise SystemExit(INVALID_ANIMATION)
            if crop:
                oriented = ImageOps.exif_transpose(image)
                box = _crop_box(oriented.size, crop)
                region = oriented.crop(box).convert("RGBA")
                region = region.resize(OUTPUT_SIZE, Image.Resampling.LANCZOS)
                # Изображение с чистой метаинформацией исключает координаты EXIF и GPS.
                clean = Image.new("RGBA", OUTPUT_SIZE)
                clean.paste(region)
                frames.append(clean)
                durations.append(frame_duration)
            index += 1
        if index < 1:
            raise SystemExit(INVALID_MEDIA)
        if frames:
            frames[0].save("poster.webp", format="WEBP", quality=88, method=4)
            if len(frames) > 1:
                frames[0].save(
                    "result.webp",
                    format="WEBP",
                    save_all=True,
                    append_images=frames[1:],
                    duration=durations,
                    loop=loop,
                    quality=88,
                    method=4,
                )


def main() -> None:
    image_format, *params = sys.argv[1:]
    max_bytes, max_side, max_frames, max_duration, max_pixels = map(int, params[:5])
    crop = tuple(map(float, params[5:]))
    content = sys.stdin.buffer.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise SystemExit(INVALID_SIZE)
    try:
        decode(
            content, image_format, max_side, max_frames, max_duration, max_pixels, crop
        )
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
        Image.DecompressionBombError,
    ):
        raise SystemExit(INVALID_MEDIA) from None


if __name__ == "__main__":
    main()
