"""Exercise the real OCR model without reading a file or capturing the desktop."""
import io
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image, ImageDraw, ImageFont
from jarvis.vision import inspect_image

sample = Image.new("RGB", (620, 144), "white")
ImageDraw.Draw(sample).text((32, 38), "SCREEN REVIEW", font=ImageFont.load_default(size=48), fill="black")
buffer = io.BytesIO()
sample.save(buffer, format="PNG")
with patch("httpx.post", side_effect=AssertionError("unexpected model call")):
    response = inspect_image(buffer.getvalue())
assert "SCREEN" in response["text"].upper(), (response["warning"], response["text"])
print("Local OCR integration ok", response["text"])
