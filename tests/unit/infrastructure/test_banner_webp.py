from io import BytesIO

import pytest
from PIL import Image

from app.domain.banners import BannerCrop, BannerLimits
from app.domain.storage import InvalidObjectContentError
from app.infrastructure.banners import BannerRenderer


def animated_webp() -> bytes:
    first = Image.new("RGB", (320, 120), "red")
    second = Image.new("RGB", (320, 120), "blue")
    output = BytesIO()
    first.save(
        output,
        format="WEBP",
        save_all=True,
        append_images=[second],
        duration=[100, 200],
        loop=0,
    )
    return output.getvalue()


def test_webp_banner_preserves_frames_and_durations() -> None:
    source = animated_webp()
    renderer = BannerRenderer(BannerLimits())
    renderer.verify(source, "image/webp")
    result = renderer.crop(source, "image/webp", BannerCrop(0.25, 0.25, 0.5, 0.5))

    with Image.open(BytesIO(result.content)) as animation:
        assert animation.n_frames == 2
        assert animation.size == (960, 360)
        animation.load()
        assert animation.info["duration"] == 100
        animation.seek(1)
        animation.load()
        assert animation.info["duration"] == 200
    with Image.open(BytesIO(result.poster)) as poster:
        assert poster.n_frames == 1


@pytest.mark.parametrize(
    ("limits", "detail"),
    [
        (BannerLimits(max_side=319), "banner_dimensions_out_of_range"),
        (BannerLimits(max_frames=1), "banner_animation_out_of_range"),
        (BannerLimits(max_duration_ms=299), "banner_animation_out_of_range"),
        (BannerLimits(max_total_pixels=76_799), "banner_animation_out_of_range"),
        (BannerLimits(max_bytes=100), "size_out_of_range"),
    ],
)
def test_webp_banner_enforces_decode_budgets(limits: BannerLimits, detail: str) -> None:
    with pytest.raises(InvalidObjectContentError, match=detail):
        BannerRenderer(limits).verify(animated_webp(), "image/webp")
