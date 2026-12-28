"""纯矢量二维码生成工具，不依赖 Pillow。"""
from __future__ import annotations

import base64
import io

import qrcode
from qrcode.image.svg import SvgPathImage


def make_qr_svg_data_uri(content: str) -> str:
    """把文本编码为可直接用于 img src 的 SVG Data URI。"""
    qr = qrcode.QRCode(border=2, box_size=8, image_factory=SvgPathImage)
    qr.add_data(content)
    qr.make(fit=True)
    image = qr.make_image()
    buffer = io.BytesIO()
    image.save(buffer)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"
