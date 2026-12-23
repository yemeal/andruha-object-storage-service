from io import BytesIO

from PIL import Image

from app.domain.banners import BannerCrop, BannerLimits
from app.infrastructure.banners import BannerRenderer


def test_banner_renderer_preserves_selected_animation_and_static_poster() -> None:
    first = Image.new("RGB", (640, 240), "red")
    second = Image.new("RGB", (640, 240), "green")
    for frame in (first, second):
        frame.paste("blue", (0, 0, 320, 240))
    source = BytesIO()
    first.save(
        source,
        format="GIF",
        save_all=True,
        append_images=[second],
        duration=[100, 200],
        loop=0,
    )
    crop = BannerCrop(x=0.5, y=0.25, width=0.5, height=0.5)

    rendered = BannerRenderer(BannerLimits()).crop(source.getvalue(), "image/gif", crop)

    with Image.open(BytesIO(rendered.content)) as result:
        assert result.size == (960, 360)
        assert result.n_frames == 2
        result.seek(0)
        result.load()
        assert result.info["duration"] == 100
        assert result.convert("RGB").getpixel((0, 100))[0] > 200
        result.seek(1)
        result.load()
        assert result.info["duration"] == 200
        assert result.convert("RGB").getpixel((0, 100))[1] > 100
    with Image.open(BytesIO(rendered.poster)) as poster:
        assert poster.size == (960, 360)
        assert poster.n_frames == 1
        assert poster.convert("RGB").getpixel((0, 100))[0] > 200
