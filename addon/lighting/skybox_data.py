"""Read Source sky_camera entities and classify BSP 3D skybox boundary faces."""
import math
import struct

from ..bsp.entity_data import entities_from_blob


SURF_SKY2D = 0x0002
SURF_SKY = 0x0004
LUMP_ENTITIES, LUMP_PLANES, LUMP_NODES = 0, 1, 5
LUMP_LEAVES, LUMP_MODELS, LUMP_LEAFFACES = 10, 14, 16


def sky_cameras_from_document(document, units_scale=1.0):
    """Return sky camera coordinates in the same units as imported geometry."""
    return sky_cameras_from_blob(document.lump_bytes(LUMP_ENTITIES), units_scale)


def sky_cameras_from_blob(blob, units_scale=1.0):
    if not math.isfinite(units_scale) or units_scale <= 0:
        raise ValueError('Skybox geometry unit scale must be positive and finite')
    cameras = []
    for entity in entities_from_blob(blob):
        if entity.get('classname', '').lower() != 'sky_camera':
            continue
        try:
            origin = tuple(float(component) for component in entity.get('origin', '0 0 0').split())
        except ValueError as error:
            raise ValueError('sky_camera has an invalid origin') from error
        if len(origin) != 3 or not all(math.isfinite(value) for value in origin):
            raise ValueError('sky_camera has an invalid origin')
        try:
            scale = float(entity.get('scale', '16'))
        except ValueError:
            scale = 16.0
        if not math.isfinite(scale) or scale <= 0:
            scale = 16.0
        cameras.append({'index': len(cameras),
                        'origin': tuple(value * units_scale for value in origin),
                        'scale': scale, 'targetname': entity.get('targetname', '')})
    return cameras


class SkyAreaIndex:
    """Find the sky camera's leaves, surfaces and objects in map coordinates."""
    def __init__(self, document, cameras, units_scale=1.0):
        if not cameras:
            raise ValueError('Sky area classification requires a sky_camera')
        if not math.isfinite(units_scale) or units_scale <= 0:
            raise ValueError('Skybox geometry unit scale must be positive and finite')
        self.units_scale = units_scale
        self.planes = document.lump_bytes(LUMP_PLANES)
        self.nodes = document.lump_bytes(LUMP_NODES)
        self.leaves = document.lump_bytes(LUMP_LEAVES)
        models = document.lump_bytes(LUMP_MODELS)
        marks = document.lump_bytes(LUMP_LEAFFACES)
        self.stride = {0: 56, 1: 32}.get(document.lumps[LUMP_LEAVES]['version'])
        if (self.stride is None or len(self.planes) % 20 or len(self.nodes) % 32
                or len(self.leaves) % self.stride or len(models) < 48 or len(marks) % 2
                or not self.planes or not self.nodes or not self.leaves):
            raise ValueError('BSP sky area data is missing or has an unsupported layout')
        self.headnode = struct.unpack_from('<i', models, 36)[0]
        self.areas = set()
        for camera in cameras:
            leaf = self.leaf_at(camera['origin'])
            contents, area = self._leaf_data(leaf)
            if contents & 1 or not area:
                raise ValueError('sky_camera is in a solid or unassigned BSP area')
            self.areas.add(area)

        self.faces, other_faces = set(), set()
        mark_count = len(marks) // 2
        for leaf in range(len(self.leaves) // self.stride):
            _, area = self._leaf_data(leaf)
            if not area:
                continue
            first, count = struct.unpack_from('<HH', self.leaves, leaf * self.stride + 20)
            if first + count > mark_count:
                raise ValueError('Invalid BSP leaf face range in sky area')
            target = self.faces if area in self.areas else other_faces
            for mark in range(first, first + count):
                face = struct.unpack_from('<H', marks, mark * 2)[0]
                if face >= len(document.faces):
                    raise ValueError('BSP leaf face is outside the selected face table')
                target.add(face)
        # A face referenced by both the miniature sky and the playable map
        # cannot safely be moved with either area independently.
        self.exclusive_faces = self.faces - other_faces

    def _leaf_data(self, leaf):
        if not 0 <= leaf < len(self.leaves) // self.stride:
            raise ValueError('Invalid BSP leaf while finding sky_camera')
        contents, _, flags = struct.unpack_from('<ihH', self.leaves, leaf * self.stride)
        return contents, flags & 0x1ff

    def leaf_at(self, position):
        if len(position) != 3 or not all(math.isfinite(value) for value in position):
            raise ValueError('Invalid position while finding sky area')
        point = tuple(value / self.units_scale for value in position)
        node = self.headnode
        visited = set()
        while node >= 0:
            if node in visited or node >= len(self.nodes) // 32:
                raise ValueError('Invalid BSP node tree while finding sky_camera')
            visited.add(node)
            plane_index, front, back = struct.unpack_from('<iii', self.nodes, node * 32)
            if plane_index < 0 or plane_index >= len(self.planes) // 20:
                raise ValueError('Invalid BSP plane while finding sky_camera')
            nx, ny, nz, distance = struct.unpack_from('<4f', self.planes, plane_index * 20)
            if not all(math.isfinite(value) for value in (nx, ny, nz, distance)):
                raise ValueError('Invalid BSP plane while finding sky_camera')
            node = front if nx * point[0] + ny * point[1] + nz * point[2] >= distance else back
        leaf = -node - 1
        self._leaf_data(leaf)
        return leaf

    def contains_leaf(self, leaf):
        contents, area = self._leaf_data(leaf)
        return not (contents & 1) and area in self.areas

    def contains_point(self, position):
        return self.contains_leaf(self.leaf_at(position))

    def classify_leaves(self, leaves):
        """Classify a prop's BSP leaf references without splitting a prop."""
        sky = other = False
        for leaf in leaves:
            contents, area = self._leaf_data(leaf)
            if contents & 1 or not area:
                continue
            if area in self.areas:
                sky = True
            else:
                other = True
        return 'SHARED' if sky and other else 'SKY' if sky else 'OTHER' if other else 'UNKNOWN'


def sky_area_faces(document, cameras, units_scale=1.0):
    """Return face indices referenced by leaves in the cameras' sky areas."""
    return SkyAreaIndex(document, cameras, units_scale).faces if cameras else set()
