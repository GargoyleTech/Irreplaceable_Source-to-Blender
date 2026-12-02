"""Source HardwareTexels (.ppl) writer and linear-light mip generation."""
import struct
import math

from .prop_data import PPL_FORMATS, parse_ppl


PPL_MIP_CHANNELS = {
    'RGB888': (0, 1, 2),
    'BGR888': (2, 1, 0),
    'RGBA8888': (0, 1, 2, 3),
    'BGRA8888': (2, 1, 0, 3),
    'BGRX8888': (2, 1, 0, 3),
}


def shared_lod0_groups(lighting):
    """Match whole lower LODs to one unambiguous source image."""
    base_groups = [(index, mesh) for index, mesh in enumerate(lighting.meshes) if mesh.lod == 0]
    if len(base_groups) != 1:
        return {}
    base_index, base = base_groups[0]
    different_lods = {mesh.lod for mesh in lighting.meshes if mesh.lod and
                      (mesh.width, mesh.height, mesh.mips) != (base.width, base.height, base.mips)}
    return {index: base_index for index, mesh in enumerate(lighting.meshes)
            if mesh.lod and mesh.lod not in different_lods}


def ppl_uv_tiles(triangles):
    """Return occupied integer UV tiles without folding seam-crossing triangles."""
    tiles = set()
    for triangle in triangles:
        if not all(math.isfinite(value) for point in triangle for value in point):
            raise ValueError('PPL bake UVs must be finite')
        def cross(a, b, c):
            return (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0])
        area = cross(*triangle)
        if abs(area) < 1e-16:
            continue
        sign = 1 if area > 0 else -1
        x0, y0 = (math.floor(min(point[axis] for point in triangle)) for axis in (0, 1))
        x1, y1 = (math.ceil(max(point[axis] for point in triangle)) for axis in (0, 1))
        if (x1-x0)*(y1-y0) > 4096:
            raise ValueError('A PPL triangle spans too many UV tiles to bake (limit 4096)')
        for y in range(y0, y1):
            for x in range(x0, x1):
                corners = ((x, y), (x+1, y), (x+1, y+1), (x, y+1))
                # Triangle/rectangle separating axes; X/Y were checked above.
                if all(max(sign*cross(a, b, corner) for corner in corners) > 0
                       for a, b in zip(triangle, (*triangle[1:], triangle[0]))):
                    tiles.add((x, y))
        if len(tiles) > 4096:
            raise ValueError('A PPL group spans too many UV tiles to bake (limit 4096)')
    return tiles


def build_ppl(lighting):
    """Write complete mip chains in strip-group order, with SDK alignment."""
    formats = {name: key for key, (name, _, _) in PPL_FORMATS.items()}
    if lighting.format not in formats or not lighting.meshes:
        raise ValueError('PPL requires a supported format and at least one mesh')
    result = bytearray(32 + 32 * len(lighting.meshes))
    struct.pack_into('<4I', result, 0, 0, lighting.checksum & 0xffffffff,
                     formats[lighting.format], len(lighting.meshes))
    result.extend(bytes(-len(result) % 512))
    for index, mesh in enumerate(lighting.meshes):
        payload = b''.join(mesh.mips)
        struct.pack_into('<5I', result, 32 + index * 32,
                         mesh.lod, len(result), len(payload), mesh.width, mesh.height)
        result.extend(payload)
    result.extend(bytes(-len(result) % 512))
    result = bytes(result)
    # Reuse the reader's bounds, dimensions and full-chain checks.
    if parse_ppl(result) != lighting:
        raise ValueError('PPL write validation failed')
    return result


def encode_ppl_mips(pixels, width, height, *, format_name='BGRA8888'):
    """Encode bottom-up linear Rec.709 RGBA to top-down uncompressed PPL mip chains."""
    import numpy as np

    channels = PPL_MIP_CHANNELS[format_name]
    if not 1 <= width <= 65535 or not 1 <= height <= 65535:
        raise ValueError('Invalid PPL lightmap dimensions')
    values = np.asarray(pixels, dtype=np.float32)
    if values.size != width * height * 4 or not np.isfinite(values).all():
        raise ValueError('Invalid PPL RGBA pixels')
    rgb = values.reshape(height, width, 4)[::-1, :, :3].copy()
    # Keep HDR until each mip is quantized; only negative radiance is removed
    # before filtering so out-of-gamut channels cannot subtract from neighbors.
    rgb = np.maximum(rgb, 0)
    mips = []
    while True:
        # OCIO float32 matrix round trips can straddle an exact half-byte
        # boundary (e.g. linear white -> 127.5). Stabilize only that tiny region.
        encoded = np.floor(np.clip(np.power(rgb, 1 / 2.2) * 127.5, 0, 255) + .5001).astype(np.uint8)
        mip = np.empty((*rgb.shape[:2], len(channels)), np.uint8)
        mip[:, :, :3] = encoded[:, :, channels[:3]]
        if len(channels) == 4:
            mip[:, :, 3] = 255
        mips.append(mip.tobytes())
        h, w = rgb.shape[:2]
        if w == h == 1:
            return tuple(mips)
        # Separable area filtering covers every texel even for odd dimensions.
        for axis in (1, 0):
            size = rgb.shape[axis]
            target = max(1, size // 2)
            if size == target:
                continue
            if size == target * 2:
                shape = list(rgb.shape)
                shape[axis:axis + 1] = [target, 2]
                rgb = rgb.reshape(shape).mean(axis=axis + 1)
                continue
            edges = np.linspace(0, size, target + 1)
            reduced = []
            for left, right in zip(edges[:-1], edges[1:]):
                indices = np.arange(int(left), int(np.ceil(right)))
                weights = np.minimum(indices + 1, right) - np.maximum(indices, left)
                shape = [1] * rgb.ndim
                shape[axis] = len(indices)
                reduced.append((np.take(rgb, indices, axis=axis) * weights.reshape(shape)).sum(axis=axis) / (right-left))
            rgb = np.stack(reduced, axis=axis)
