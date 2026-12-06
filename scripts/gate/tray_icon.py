"""托盘图标的画法：带渐变的盾牌加白色符号，颜色和符号都能区分状态（色弱也看得出）。

只用标准库：每个像素取 4×4 个采样点算覆盖率，边缘抗锯齿。图标按需画一次后缓存，最大 32 像素，很快。
"""
from __future__ import annotations

import struct

SAMPLES = 4
STROKE = 0.115  # 符号笔画宽度，相对图标边长
RIGHT_SHADE = 0.88
WHITE = (255, 255, 255)
# 状态：(盾牌顶部颜色, 底部颜色, 符号)，颜色是 RGB
STYLES = {
    "ok": ((0x4C, 0xC7, 0x6E), (0x1A, 0x84, 0x3A), "check"),
    "pending": ((0xF5, 0xC0, 0x3A), (0xC2, 0x86, 0x00), "dots"),
    "cut": ((0xF2, 0x5F, 0x5C), (0xBE, 0x1C, 0x2A), "cross"),
    "down": ((0xF2, 0x5F, 0x5C), (0xBE, 0x1C, 0x2A), "bang"),
    "paused": ((0xA2, 0xAA, 0xB4), (0x5E, 0x67, 0x71), "pause"),
}
# 符号：线段 (x1, y1, x2, y2)，圆 (x, y, r)，矩形 (x0, y0, x1, y1)；坐标是图标边长的比例
GLYPHS = {
    "check": [("seg", 0.31, 0.50, 0.44, 0.63), ("seg", 0.44, 0.63, 0.69, 0.36)],
    "cross": [("seg", 0.36, 0.35, 0.64, 0.63), ("seg", 0.64, 0.35, 0.36, 0.63)],
    "bang": [("seg", 0.50, 0.29, 0.50, 0.52), ("circle", 0.50, 0.66, 0.072)],
    "dots": [("circle", 0.31, 0.49, 0.068), ("circle", 0.50, 0.49, 0.068), ("circle", 0.69, 0.49, 0.068)],
    "pause": [("rect", 0.355, 0.32, 0.455, 0.65), ("rect", 0.545, 0.32, 0.645, 0.65)],
}
TOP, BOTTOM = 0.05, 0.96  # 盾牌上下沿


def _bezier(p0: tuple, p1: tuple, p2: tuple, steps: int) -> list[tuple[float, float]]:
    return [((1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t * t * p2[0],
             (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t * t * p2[1])
            for t in (i / steps for i in range(1, steps + 1))]


def shield() -> list[tuple[float, float]]:
    """盾牌轮廓：顶部中间最高，两肩略低，两侧竖直，下半部收成尖。"""
    right = [(0.5, TOP)]
    right += _bezier((0.5, TOP), (0.70, 0.15), (0.90, 0.16), 6)
    right += [(0.90, 0.46)]
    right += _bezier((0.90, 0.46), (0.88, 0.80), (0.5, BOTTOM), 12)
    left = [(1 - x, y) for x, y in reversed(right[1:-1])]
    return right + left


def _inside(poly: list[tuple[float, float]], x: float, y: float) -> bool:
    hit = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
    return hit


def _segment_distance(x: float, y: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy or 1)))
    return ((x - x1 - t * dx) ** 2 + (y - y1 - t * dy) ** 2) ** 0.5


def _edge_distance(poly: list[tuple[float, float]], x: float, y: float) -> float:
    return min(_segment_distance(x, y, *a, *b) for a, b in zip(poly, poly[1:] + poly[:1]))


def _in_glyph(shapes: list[tuple], x: float, y: float) -> bool:
    for kind, *v in shapes:
        if kind == "seg" and _segment_distance(x, y, *v) <= STROKE / 2:
            return True
        if kind == "circle" and (x - v[0]) ** 2 + (y - v[1]) ** 2 <= v[2] ** 2:
            return True
        if kind == "rect" and v[0] <= x <= v[2] and v[1] <= y <= v[3]:
            return True
    return False


def _sample(level: str, poly: list, rim: float, x: float, y: float) -> tuple[int, int, int] | None:
    top, bottom, glyph = STYLES[level]
    if not _inside(poly, x, y):
        return None
    if _in_glyph(GLYPHS[glyph], x, y):
        return WHITE
    t = (y - TOP) / (BOTTOM - TOP)
    colour = tuple(a + (b - a) * t for a, b in zip(top, bottom))
    if x > 0.5:  # 右半边暗一点，盾牌有立体感
        colour = tuple(c * RIGHT_SHADE for c in colour)
    if _edge_distance(poly, x, y) < rim:  # 一像素深色描边，浅色任务栏上也看得清轮廓
        colour = tuple(c * 0.78 for c in colour)
    return tuple(round(c) for c in colour)


def render(size: int, level: str) -> list[list[tuple[int, int, int, int]]]:
    """画出图标，返回从上到下的 RGBA 像素行（非预乘 alpha）。"""
    poly, rim = shield(), 0.9 / size
    samples = SAMPLES if size <= 32 else 2  # 大图标（状态面板里的）像素多，2×2 采样就够平滑
    rows = []
    for py in range(size):
        row = []
        for px in range(size):
            hits = [c for sy in range(samples) for sx in range(samples)
                    if (c := _sample(level, poly, rim, (px + (sx + 0.5) / samples) / size,
                                     (py + (sy + 0.5) / samples) / size)) is not None]
            if not hits:
                row.append((0, 0, 0, 0))
                continue
            red, green, blue = (round(sum(c[i] for c in hits) / len(hits)) for i in range(3))
            row.append((red, green, blue, round(255 * len(hits) / samples ** 2)))
        rows.append(row)
    return rows


def icon_resource(size: int, level: str) -> bytes:
    """32 位图标资源（给 CreateIconFromResourceEx）：BGRA 像素从下往上存，后面跟全 0 的 AND 掩码。"""
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    pixels = b"".join(bytes((b, g, r, a)) for row in reversed(render(size, level)) for r, g, b, a in row)
    mask = bytes(((size + 31) // 32) * 4 * size)
    return header + pixels + mask
