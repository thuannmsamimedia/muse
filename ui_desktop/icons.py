from __future__ import annotations

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

# Clean 24x24 Lucide-inspired vector paths (stroke-based, crisp at any DPI)
_SVG_PATHS: dict[str, str] = {
    "logo": (
        '<rect x="2" y="3" width="20" height="18" rx="4" stroke="{c}" stroke-width="2" fill="none"/>'
        '<polygon points="10,8 16,12 10,16" fill="{c}"/>'
    ),
    "users": (
        '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" stroke="{c}" stroke-width="2" fill="none"/>'
        '<circle cx="9" cy="7" r="4" stroke="{c}" stroke-width="2" fill="none"/>'
        '<path d="M22 21v-2a4 4 0 0 0-3-3.87" stroke="{c}" stroke-width="2" fill="none"/>'
        '<path d="M16 3.13a4 4 0 0 1 0 7.75" stroke="{c}" stroke-width="2" fill="none"/>'
    ),
    "layers": (
        '<polygon points="12 2 2 7 12 12 22 7 12 2" stroke="{c}" stroke-width="2" fill="none"/>'
        '<polyline points="2 12 12 17 22 12" stroke="{c}" stroke-width="2" fill="none"/>'
        '<polyline points="2 17 12 22 22 17" stroke="{c}" stroke-width="2" fill="none"/>'
    ),
    "sparkles": (
        '<path d="M12 3l1.9 5.8a2 2 0 0 0 1.3 1.3L21 12l-5.8 1.9a2 2 0 0 0-1.3 1.3L12 21l-1.9-5.8a2 2 0 0 0-1.3-1.3L3 12l5.8-1.9a2 2 0 0 0 1.3-1.3L12 3z" stroke="{c}" stroke-width="2" fill="none"/>'
    ),
    "film": (
        '<rect x="2" y="2" width="20" height="20" rx="3" stroke="{c}" stroke-width="2" fill="none"/>'
        '<line x1="7" y1="2" x2="7" y2="22" stroke="{c}" stroke-width="2"/>'
        '<line x1="17" y1="2" x2="17" y2="22" stroke="{c}" stroke-width="2"/>'
        '<line x1="2" y1="12" x2="22" y2="12" stroke="{c}" stroke-width="2"/>'
    ),
    "sliders": (
        '<line x1="4" y1="21" x2="4" y2="14" stroke="{c}" stroke-width="2"/>'
        '<line x1="4" y1="10" x2="4" y2="3" stroke="{c}" stroke-width="2"/>'
        '<line x1="12" y1="21" x2="12" y2="12" stroke="{c}" stroke-width="2"/>'
        '<line x1="12" y1="8" x2="12" y2="3" stroke="{c}" stroke-width="2"/>'
        '<line x1="20" y1="21" x2="20" y2="16" stroke="{c}" stroke-width="2"/>'
        '<line x1="20" y1="12" x2="20" y2="3" stroke="{c}" stroke-width="2"/>'
        '<circle cx="4" cy="12" r="2" stroke="{c}" stroke-width="2" fill="none"/>'
        '<circle cx="12" cy="10" r="2" stroke="{c}" stroke-width="2" fill="none"/>'
        '<circle cx="20" cy="14" r="2" stroke="{c}" stroke-width="2" fill="none"/>'
    ),
    "shield": (
        '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" stroke="{c}" stroke-width="2" fill="none"/>'
        '<polyline points="9 12 11 14 15 10" stroke="{c}" stroke-width="2" fill="none"/>'
    ),
    "cpu": (
        '<rect x="4" y="4" width="16" height="16" rx="2" stroke="{c}" stroke-width="2" fill="none"/>'
        '<rect x="9" y="9" width="6" height="6" stroke="{c}" stroke-width="2" fill="none"/>'
        '<line x1="9" y1="1" x2="9" y2="4" stroke="{c}" stroke-width="2"/>'
        '<line x1="15" y1="1" x2="15" y2="4" stroke="{c}" stroke-width="2"/>'
        '<line x1="9" y1="20" x2="9" y2="23" stroke="{c}" stroke-width="2"/>'
        '<line x1="15" y1="20" x2="15" y2="23" stroke="{c}" stroke-width="2"/>'
        '<line x1="20" y1="9" x2="23" y2="9" stroke="{c}" stroke-width="2"/>'
        '<line x1="20" y1="15" x2="23" y2="15" stroke="{c}" stroke-width="2"/>'
        '<line x1="1" y1="9" x2="4" y2="9" stroke="{c}" stroke-width="2"/>'
        '<line x1="1" y1="15" x2="4" y2="15" stroke="{c}" stroke-width="2"/>'
    ),
    "play": '<polygon points="6 4 20 12 6 20 6 4" fill="{c}"/>',
    "pause": (
        '<rect x="6" y="4" width="4" height="16" rx="1" fill="{c}"/>'
        '<rect x="14" y="4" width="4" height="16" rx="1" fill="{c}"/>'
    ),
    "plus": (
        '<line x1="12" y1="5" x2="12" y2="19" stroke="{c}" stroke-width="2.2"/>'
        '<line x1="5" y1="12" x2="19" y2="12" stroke="{c}" stroke-width="2.2"/>'
    ),
    "refresh": (
        '<polyline points="23 4 23 10 17 10" stroke="{c}" stroke-width="2" fill="none"/>'
        '<path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10" stroke="{c}" stroke-width="2" fill="none"/>'
    ),
    "mail": (
        '<rect x="2" y="4" width="20" height="16" rx="2" stroke="{c}" stroke-width="2" fill="none"/>'
        '<polyline points="22,6 12,13 2,6" stroke="{c}" stroke-width="2" fill="none"/>'
    ),
    "folder": (
        '<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" stroke="{c}" stroke-width="2" fill="none"/>'
    ),
    "download": (
        '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" stroke="{c}" stroke-width="2" fill="none"/>'
        '<polyline points="7 10 12 15 17 10" stroke="{c}" stroke-width="2" fill="none"/>'
        '<line x1="12" y1="15" x2="12" y2="3" stroke="{c}" stroke-width="2"/>'
    ),
    "upload": (
        '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" stroke="{c}" stroke-width="2" fill="none"/>'
        '<polyline points="17 8 12 3 7 8" stroke="{c}" stroke-width="2" fill="none"/>'
        '<line x1="12" y1="3" x2="12" y2="15" stroke="{c}" stroke-width="2"/>'
    ),
    "trash": (
        '<polyline points="3 6 5 6 21 6" stroke="{c}" stroke-width="2" fill="none"/>'
        '<path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" stroke="{c}" stroke-width="2" fill="none"/>'
    ),
    "wand": (
        '<path d="M15 4V2m0 14v-2M8 9h2m10 0h2M17.8 11.8L19 13M17.8 6.2L19 5M3 21l9-9M12.2 6.2L11 5" stroke="{c}" stroke-width="2" fill="none"/>'
    ),
    "camera": (
        '<path d="M23 7l-7 5 7 5V7z" stroke="{c}" stroke-width="2" fill="none"/>'
        '<rect x="1" y="5" width="15" height="14" rx="2" stroke="{c}" stroke-width="2" fill="none"/>'
    ),
    "scissors": (
        '<circle cx="6" cy="6" r="3" stroke="{c}" stroke-width="2" fill="none"/>'
        '<circle cx="6" cy="18" r="3" stroke="{c}" stroke-width="2" fill="none"/>'
        '<line x1="20" y1="4" x2="8.12" y2="15.88" stroke="{c}" stroke-width="2"/>'
        '<line x1="14.47" y1="14.48" x2="20" y2="20" stroke="{c}" stroke-width="2"/>'
    ),
    "globe": (
        '<circle cx="12" cy="12" r="10" stroke="{c}" stroke-width="2" fill="none"/>'
        '<line x1="2" y1="12" x2="22" y2="12" stroke="{c}" stroke-width="2"/>'
        '<path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z" stroke="{c}" stroke-width="2" fill="none"/>'
    ),
    "alert": (
        '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" stroke="{c}" stroke-width="2" fill="none"/>'
        '<line x1="12" y1="9" x2="12" y2="13" stroke="{c}" stroke-width="2"/>'
        '<line x1="12" y1="17" x2="12.01" y2="17" stroke="{c}" stroke-width="2.5"/>'
    ),
    "check": '<polyline points="20 6 9 17 4 12" stroke="{c}" stroke-width="2.4" fill="none"/>',
    "up": '<polyline points="18 15 12 9 6 15" stroke="{c}" stroke-width="2.2" fill="none"/>',
    "down": '<polyline points="6 9 12 15 18 9" stroke="{c}" stroke-width="2.2" fill="none"/>',
    "key": (
        '<circle cx="7.5" cy="15.5" r="5.5" stroke="{c}" stroke-width="2" fill="none"/>'
        '<path d="M21 2l-9.6 9.6M15.5 7.5l3 3" stroke="{c}" stroke-width="2" fill="none"/>'
    ),
    "external": (
        '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" stroke="{c}" stroke-width="2" fill="none"/>'
        '<polyline points="15 3 21 3 21 9" stroke="{c}" stroke-width="2" fill="none"/>'
        '<line x1="10" y1="14" x2="21" y2="3" stroke="{c}" stroke-width="2"/>'
    ),
}

_PIXMAP_CACHE: dict[tuple[str, str, int], QPixmap] = {}


def svg_pixmap(name: str, color: str = "#F8FAFC", size: int = 18) -> QPixmap:
    key = (name, color, size)
    cached = _PIXMAP_CACHE.get(key)
    if cached is not None:
        return cached

    inner = _SVG_PATHS.get(name, _SVG_PATHS["sparkles"]).format(c=color)
    svg_xml = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'stroke-linecap="round" stroke-linejoin="round">{inner}</svg>'
    )
    scale = 2
    img = QImage(size * scale, size * scale, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QColor(0, 0, 0, 0))

    renderer = QSvgRenderer(QByteArray(svg_xml.encode("utf-8")))
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(0, 0, size * scale, size * scale))
    painter.end()

    pix = QPixmap.fromImage(img)
    pix.setDevicePixelRatio(float(scale))
    _PIXMAP_CACHE[key] = pix
    return pix


def svg_icon(name: str, color: str = "#F8FAFC", size: int = 18) -> QIcon:
    icon = QIcon()
    icon.addPixmap(svg_pixmap(name, color, size), QIcon.Mode.Normal)
    icon.addPixmap(svg_pixmap(name, "#64748B", size), QIcon.Mode.Disabled)
    return icon
