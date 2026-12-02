"""Lossless float lightmap atlas packing and per-tile views for preview/export."""
import json

from .lightmap_data import decode_rgbexp32_block, pixel_digest

ATLAS_KIND = 'original_atlas'
BAKED_ATLAS_KIND = 'baked_atlas'
ATLAS_VERSION = 1
ROLES = ('base', 'rnm0', 'rnm1', 'rnm2')


def pack_rectangles(rectangles, page_size=1024, gutter=2):
    """Deterministic height-sorted shelves; rectangles are never rotated/resized."""
    if page_size < 1 or gutter < 1:
        raise ValueError('Atlas size and gutter must be positive')
    pages, placements = [], {}
    x = y = row_height = 0
    current = None
    for key, width, height in sorted(rectangles, key=lambda r: (-r[2], -r[1], r[0])):
        if key in placements or width < 1 or height < 1:
            raise ValueError('Atlas rectangles need unique keys and positive dimensions')
        w, h = width + 2*gutter, height + 2*gutter
        if w > page_size or h > page_size:
            index = len(pages)
            pages.append((w, h))
        else:
            if current is None:
                current = len(pages)
                pages.append((page_size, page_size))
            if x + w > page_size:
                x, y, row_height = 0, y + row_height, 0
            if y + h > page_size:
                current = len(pages)
                pages.append((page_size, page_size))
                x = y = row_height = 0
            index = current
        if w > page_size or h > page_size:
            rect = (gutter, gutter, width, height)
        else:
            rect = (x + gutter, y + gutter, width, height)
            x += w
            row_height = max(row_height, h)
        placements[key] = (index, rect)
    return pages, placements


def plan_bake_batches(entries, directional=False, page_size=1024, *, preserve_pages=True):
    """Group receivers into page-major, pass-major bake batches: (page_label, role, keys)."""
    entries = list(entries)
    if not preserve_pages:
        entries = [(key, width, height, None, bumped)
                   for key, width, height, _, bumped in entries]
    if len({entry[0] for entry in entries}) != len(entries):
        raise ValueError('Bake receiver keys must be unique')
    if any(width < 1 or height < 1 for _, width, height, _, _ in entries):
        raise ValueError('Bake dimensions must be positive')
    _, placements = pack_rectangles([(key, w, h) for key, w, h, page, _ in entries if page is None], page_size)
    pages = {}
    for key, _, _, page, bumped in entries:
        group = ('atlas', page) if page is not None else ('packed', placements[key][0])
        pages.setdefault(group, []).append((key, bumped))
    batches = []
    for (kind, page), targets in sorted(pages.items()):
        for role in ROLES if directional else ROLES[:1]:
            keys = tuple(key for key, bumped in targets if role == 'base' or bumped)
            if keys:
                batches.append((f'{kind}:{page}', role, keys))
    return batches


def create_atlases(entries, lighting_blob, cache, import_context, page_size=1024, gutter=2):
    """Create all original styles/RNM passes, with independent block identities."""
    import bpy
    import numpy as np
    from .color_management import set_scene_linear_image, source_pixels_to_scene_linear
    groups = {}
    for group, metadata in entries:
        groups.setdefault(group.lightofs, (group, metadata))
    rectangles = [((ofs, slot), group.width, group.height)
                  for ofs, (group, _) in groups.items() for slot in range(len(group.styles))]
    pages, placements = pack_rectangles(rectangles, page_size, gutter)
    by_page = [[] for _ in pages]
    for key, (page, rect) in placements.items():
        by_page[page].append((key, rect))
    images = cache.setdefault('images', {})
    rects = cache.setdefault('atlas_rects', {})
    created = []
    try:
        for page, ((width, height), items) in enumerate(zip(pages, by_page)):
            roles = ROLES if any(groups[key[0]][0].block_count == 4 for key, _ in items) else ROLES[:1]
            buffers = {role: np.zeros((height, width, 4), np.float32) for role in roles}
            for buffer in buffers.values():
                buffer[:, :, 3] = 1
            records = []
            for (ofs, slot), rect in items:
                group, metadata = groups[ofs]
                x, y, w, h = rect
                record = dict(rect=rect, metadata=dict(metadata), slot=slot,
                              style_id=group.styles[slot], roles={})
                for role in ROLES[:group.block_count]:
                    start, length = group.range_for(slot, role)
                    pixels = decode_rgbexp32_block(lighting_blob, start, w, h)
                    tile = np.asarray(pixels, np.float32).reshape(h, w, 4)
                    # Replicate the border, including corners, without changing
                    # any source samples in the interior export rectangle.
                    buffers[role][y-gutter:y+h+gutter, x-gutter:x+w+gutter] = np.pad(
                        tile, ((gutter, gutter), (gutter, gutter), (0, 0)), mode='edge')
                    record['roles'][role] = dict(offset=start, length=length,
                                                 digest=pixel_digest(tile.ravel()))
                records.append(record)
                rects[(ofs, slot)] = rect
            page_images = {}
            for role, pixels in buffers.items():
                image = bpy.data.images.new(f'LM_Atlas_{page:03d}_{role}', width=width,
                                            height=height, alpha=True, float_buffer=True, is_data=True)
                set_scene_linear_image(image)
                created.append(image)
                image.pixels.foreach_set(source_pixels_to_scene_linear(pixels.ravel()))
                image.update()
                props = dict(import_context or {}, schema=1, kind=ATLAS_KIND,
                             atlas_version=ATLAS_VERSION, atlas_page=page,
                             atlas_width=width, atlas_height=height, atlas_gutter=gutter,
                             width=width, height=height, lightofs=-2-page, face_index=-1,
                             style_slot=0, style_id=0, role=role,
                             units='rgbexp32_normalized_255', flip_v=False)
                for key, value in props.items():
                    image['sbsp_' + key] = value
                image.use_fake_user = True
                image.pack()
                page_images[role] = image
            page_images['base']['sbsp_atlas_records'] = json.dumps(records, separators=(',', ':'))
            for key, _ in items:
                group = groups[key[0]][0]
                for role in ROLES[:group.block_count]:
                    images[(*key, role)] = page_images[role]
            print(f'[Source BSP] Lightmap atlas {page+1}/{len(pages)}: {len(items)} style tiles', flush=True)
    except Exception:
        for image in created:
            bpy.data.images.remove(image)
        raise
    print(f'[Source BSP] {len(rectangles)} lightmap style tiles in {len(created)} original atlas images', flush=True)
    return created


class AtlasRegion:
    """A read-only image-shaped view; edits to atlas pixels are visible to export."""
    def __init__(self, image, record, role, readers):
        self.image = image
        self.rect = tuple(record['rect'])
        self._readers = readers
        self._baked = image.get('sbsp_kind') == BAKED_ATLAS_KIND
        props = dict(record['metadata'])
        block = record['roles'][role]
        props.update(style_slot=record['slot'], style_id=record['style_id'], role=role,
                     block_offset=block['offset'], block_length=block['length'],
                     pixel_digest=block['digest'])
        self._props = {'sbsp_' + key: value for key, value in props.items()}
        if image.get('sbsp_color_encoding'):
            self._props['sbsp_color_encoding'] = image['sbsp_color_encoding']

    def get(self, key, default=None):
        if self._baked and key in (
                'sbsp_job_state', 'sbsp_bake_calls'):
            return self.image.get(key, default)
        return self._props.get(key, default)

    def __getitem__(self, key):
        if self._baked and key in (
                'sbsp_job_state', 'sbsp_bake_calls'):
            return self.image[key]
        if key not in self._props:
            raise KeyError(key)
        return self.get(key)

    def keys(self):
        if self._baked:
            return self._props.keys() | {key for key in ('sbsp_job_state', 'sbsp_bake_calls') if key in self.image}
        return self._props.keys()

    @property
    def name(self):
        return f"{self.image.name} / {self['sbsp_lightofs']} / {self['sbsp_style_slot']}"

    @property
    def size(self):
        return self.rect[2:]

    @property
    def is_float(self):
        return self.image.is_float

    @property
    def packed_file(self):
        return self.image.packed_file

    @property
    def pixels(self):
        import numpy as np
        width = self.image['sbsp_atlas_width']
        height = self.image['sbsp_atlas_height']
        if tuple(self.image.size) != (width, height):
            raise ValueError(f'{self.image.name}: atlas resizing is not supported')
        key = self.image.as_pointer()
        if key not in self._readers:
            pixels = np.empty(width*height*4, np.float32)
            self.image.pixels.foreach_get(pixels)
            self._readers[key] = pixels.reshape(height, width, 4)
        x, y, w, h = self.rect
        if x < 0 or y < 0 or x+w > width or y+h > height:
            raise ValueError(f'{self.image.name}: atlas rectangle exceeds page bounds')
        return self._readers[key][y:y+h, x:x+w].ravel()


def display_image(image):
    return image.image if isinstance(image, AtlasRegion) else image


def add_display_uvs(mesh, face, cache):
    """Leave bake UVs intact; bounds are mesh attributes for shared shaders."""
    rect = cache.get('atlas_rects', {}).get((face['lightofs'], 0))
    if rect is None:
        return
    import numpy as np
    image = cache['images'][(face['lightofs'], 0, 'base')]
    aw, ah = image['sbsp_atlas_width'], image['sbsp_atlas_height']
    x, y, w, h = rect
    uv = np.empty(len(mesh.loops)*2, np.float32)
    mesh.uv_layers['lightmap_atlas'].data.foreach_get('uv', uv)
    uv = uv.reshape(-1, 2)
    uv *= (w/aw, h/ah)
    uv += (x/aw, y/ah)
    mesh.uv_layers.new(name='lightmap_display').data.foreach_set('uv', uv.ravel())
    for name, bound in (
            ('sbsp_lightmap_min', ((x+0.5)/aw, (y+0.5)/ah, 0)),
            ('sbsp_lightmap_max', ((x+w-0.5)/aw, (y+h-0.5)/ah, 0))):
        attr = mesh.attributes.new(name, 'FLOAT_VECTOR', 'FACE')
        attr.data.foreach_set('vector', np.tile(np.asarray(bound, np.float32), len(mesh.polygons)))


def preview_matches(material, original):
    return material.get('sbsp_preview_lightmap') == display_image(original)


def original_images(images=None, import_id=None):
    """Expand atlas records without creating any per-face Blender images."""
    if images is None:
        import bpy
        images = bpy.data.images
    images = list(images)
    if import_id is not None:
        images = [image for image in images if image.get('sbsp_import_id') == import_id]
    pages = {}
    for image in images:
        if image.get('sbsp_kind') == ATLAS_KIND:
            if image.get('sbsp_atlas_version') != ATLAS_VERSION:
                raise ValueError('Unsupported original lightmap atlas version; reimport')
            key = (image.get('sbsp_import_id'), image.get('sbsp_atlas_page'), image.get('sbsp_role'))
            if key in pages:
                raise ValueError('Duplicate original lightmap atlas page')
            pages[key] = image
    readers = {}
    for image in images:
        if image.get('sbsp_kind') == 'original':
            yield image
        elif image.get('sbsp_kind') == ATLAS_KIND and image.get('sbsp_role') == 'base':
            for record in json.loads(image['sbsp_atlas_records']):
                for role in record['roles']:
                    key = (image.get('sbsp_import_id'), image['sbsp_atlas_page'], role)
                    if key in pages:
                        yield AtlasRegion(pages[key], record, role, readers)


def baked_images(images=None, import_id=None, job_id=None):
    """Yield baked image datablocks or AtlasRegion views for completed/pending tiles."""
    if images is None:
        import bpy
        images = bpy.data.images
    readers = {}
    for image in images:
        if import_id is not None and image.get('sbsp_import_id') != import_id:
            continue
        if job_id is not None and image.get('sbsp_job_id') != job_id:
            continue
        kind = image.get('sbsp_kind')
        if kind == 'baked':
            yield image
        elif kind == BAKED_ATLAS_KIND:
            if image.get('sbsp_atlas_version') != ATLAS_VERSION:
                raise ValueError('Unsupported baked lightmap atlas version; rebake')
            for record in json.loads(image['sbsp_atlas_records']):
                yield AtlasRegion(image, record, image['sbsp_role'], readers)
