from __future__ import annotations

import logging
import os
import random
from typing import Optional

logger = logging.getLogger("watermark")


def apply_watermark(image_path: str, text: str) -> Optional[str]:
    """
    يضيف علامة مائية ديناميكية (Watermark) أسفل يمين الصورة.
    يرجع مسار الصورة المعدّلة المؤقتة أو None إذا لم تتوفر مكتبة Pillow أو فشل التنفيذ.
    """
    if not text or not image_path or not os.path.isfile(image_path):
        return None
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        logger.debug("Pillow is not installed; skipping watermark.")
        return None

    try:
        base = Image.open(image_path).convert("RGBA")
        w, h = base.size
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)

        font_size = max(16, int(min(w, h) * 0.035))
        font = None
        for font_path in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
        ):
            if os.path.isfile(font_path):
                try:
                    font = ImageFont.truetype(font_path, font_size)
                    break
                except Exception:
                    pass
        if font is None:
            font = ImageFont.load_default()

        bbox = draw.textbbox((0, 0), text, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]

        pad_x = max(10, font_size // 2)
        pad_y = max(6, font_size // 3)
        margin = max(12, int(min(w, h) * 0.025))

        x2 = w - margin
        y2 = h - margin
        x1 = max(margin, x2 - tw - pad_x * 2)
        y1 = max(margin, y2 - th - pad_y * 2)

        draw.rounded_rectangle([x1, y1, x2, y2], radius=max(6, pad_y), fill=(0, 0, 0, 145))
        draw.text((x1 + pad_x, y1 + pad_y - bbox[1]), text, font=font, fill=(255, 255, 255, 235))

        merged = Image.alpha_composite(base, overlay).convert("RGB")
        base_dir = os.path.dirname(image_path)
        out_path = os.path.join(base_dir, f"wm_{random.randint(10000, 99999)}_{os.path.basename(image_path)}")
        merged.save(out_path, format="JPEG", quality=92)
        return out_path
    except Exception as exc:
        logger.warning("Watermark failed on %s: %s", image_path, exc)
        return None
