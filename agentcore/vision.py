"""Vision payload encoding (gh #45 Phase 3): disk bytes to data URL.

One owner for the issue's downscale contract: the stored image is
re-encoded JPEG quality 85, capped at 1024px on the longest side,
before base64 - local endpoints pay image tokens by pixel budget,
and an un-resized phone photo would starve the conversation context.
Raises on undecodable bytes; the caller decides how loud to be.
"""
import base64
import io

from PIL import Image

#: Issue #45: "downscales to <=1024px JPEG q85 first".
_MAX_SIDE = 1024
_QUALITY = 85


def data_url(path: str) -> str:
    """Encode the image at ``path`` as a downscaled JPEG data URL."""
    return encode(path)[0]


def encode(path):
    """Return the image URL and exact encoded dimensions after PIL rounding."""
    with Image.open(path) as im:
        im = im.convert("RGB")
        if max(im.size) > _MAX_SIDE:
            im.thumbnail((_MAX_SIDE, _MAX_SIDE), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=_QUALITY)
    return ("data:image/jpeg;base64,"
            + base64.b64encode(buf.getvalue()).decode()), im.size
