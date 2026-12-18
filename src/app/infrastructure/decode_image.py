"""Отдельный процесс для декодирования недоверенного изображения."""

import sys
from io import BytesIO

from PIL import Image, ImageOps

MAX_PIXELS = 32_000_000
MAX_SIDE = 16_384
MICRO_PREVIEW_SIZE = 32
MICRO_PREVIEW_MAX_BYTES = 512


def _save_micro_preview(image: Image.Image) -> None:
    # Сверхмалый статический WebP без метаданных для inline-предпросмотра.
    for side, quality in ((32, 38), (24, 32), (16, 28), (8, 25)):
        image.thumbnail((side, side), resample=Image.Resampling.LANCZOS)
        output = BytesIO()
        image.save(output, format="WEBP", quality=quality, method=2)
        if output.tell() <= MICRO_PREVIEW_MAX_BYTES:
            with open(f"{MICRO_PREVIEW_SIZE}.webp", "wb") as target:
                target.write(output.getvalue())
            return


def decode(image_format: str, sizes: list[int]) -> None:
    if sys.platform == "linux":
        import resource

        limit = 640 * 1024**2
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    with Image.open(BytesIO(sys.stdin.buffer.read()), formats=[image_format]) as frame:
        if max(frame.size) > MAX_SIDE or frame.width * frame.height > MAX_PIXELS:
            raise ValueError("image too large")
        # GIF и анимированный WebP остаются анимированными только в оригинале.
        ImageOps.exif_transpose(frame, in_place=True)
        mode = "RGBA" if frame.has_transparency_data else "RGB"
        with frame.convert(mode) as image:
            image.info.clear()
            for side in sorted(sizes, reverse=True):
                image.thumbnail((side, side), resample=Image.Resampling.LANCZOS)
                if side == MICRO_PREVIEW_SIZE:
                    _save_micro_preview(image)
                else:
                    image.save(f"{side}.webp", format="WEBP", quality=82)


if __name__ == "__main__":
    decode(sys.argv[1], [int(side) for side in sys.argv[2:]])
