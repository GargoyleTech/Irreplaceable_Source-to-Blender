"""Cycles bake sampling defaults and pixel-center raster coverage hints."""

import math


RASTER_SCALES = (1, 4, 16, 64)
MAX_RETRY_PIXELS = 4_194_304
ADAPTIVE_MIN_SAMPLES = 16
DENOISE_GUTTER = 16


def lighting_bake_pass(denoise):
    # Cycles denoises Combined. The white diffuse receiver measures the same
    # lighting with this filter, including light from emissive surfaces.
    if denoise:
        return 'COMBINED', {'DIRECT', 'INDIRECT', 'DIFFUSE', 'EMIT'}
    return 'DIFFUSE', {'DIRECT', 'INDIRECT'}


def next_raster_scale(width, height, current):
    return next((scale for scale in RASTER_SCALES if scale > current
                 and width * height * scale * scale <= MAX_RETRY_PIXELS), None)


def _has_pixel_center(triangles, width, height):
    for triangle in triangles:
        points = [(u * width, v * height) for u, v in triangle]
        (ax, ay), (bx, by), (cx, cy) = points
        if abs((bx - ax) * (cy - ay) - (by - ay) * (cx - ax)) < 1e-12:
            continue
        first = max(0, math.ceil(min(y for _, y in points) - .5))
        last = min(height - 1, math.floor(max(y for _, y in points) - .5))
        for row in range(first, last + 1):
            y = row + .5
            intersections = []
            for (x0, y0), (x1, y1) in zip(points, points[1:] + points[:1]):
                if y0 == y1:
                    if y == y0:
                        intersections.extend((x0, x1))
                elif min(y0, y1) <= y <= max(y0, y1):
                    intersections.append(x0 + (y - y0) * (x1 - x0) / (y1 - y0))
            if len(intersections) >= 2:
                left = max(0, math.ceil(min(intersections) - .5))
                right = min(width - 1, math.floor(max(intersections) - .5))
                if left <= right:
                    return True
    return False


def suggested_raster_scale(triangles, width, height):
    """Predict minimum raster scale covering at least one pixel center (fallback: 1)."""
    triangles = tuple(tuple(tuple(point) for point in tri) for tri in triangles)
    if not all(math.isfinite(value) for tri in triangles for point in tri for value in point):
        return 1
    for scale in RASTER_SCALES:
        if scale > 1 and width * height * scale * scale > MAX_RETRY_PIXELS:
            break
        if _has_pixel_center(triangles, width * scale, height * scale):
            return scale
    return 1
