"""VTF texture loader. Original DDS-compatible mip bytes stay intact."""
import hashlib
from pathlib import Path
import struct
import tempfile

import bpy

from .texture_data import wrap_dds, stored_vtf_mips, stored_vtf_cubemap_mips, FLOAT_VTF_FORMATS
from ..lightmaps.color_management import (SCENE_LINEAR_ENCODING, set_scene_linear_image,
                               source_pixels_to_scene_linear, working_space)


# Source SDK ImageFormat numeric identifiers used by the supported paths.
_FORMATS = {0: 'RGBA8888', 2: 'RGB888', 3: 'BGR888', 12: 'BGRA8888',
            13: 'DXT1', 14: 'DXT3', 15: 'DXT5', 16: 'BGRX8888',
            20: 'DXT1_ONEBITALPHA', 24: 'RGBA16161616F',
            25: 'RGBA16161616', 27: 'R32F', 28: 'RGB32323232F',
            29: 'RGBA32323232F', 37: 'ATI2N', 38: 'ATI1N'}


def _header(data):
    if len(data) < 64 or data[:4] != b'VTF\0':
        raise ValueError('Not a complete VTF file')
    major, minor, header_size = struct.unpack_from('<3I', data, 4)
    if major != 7 or minor > 5 or not 64 <= header_size <= len(data):
        raise ValueError('Unsupported VTF header version or size')
    if minor >= 2 and header_size < 65:
        raise ValueError('Truncated VTF depth field')
    width, height, flags, frames, first_frame = struct.unpack_from('<HHIHH', data, 16)
    format_id = struct.unpack_from('<i', data, 52)[0]
    name = _FORMATS.get(format_id)
    if name is None:
        print(f'[Source BSP textures] Warning: unsupported VTF texture format {format_id}')
        raise ValueError(f'Unsupported VTF texture format {format_id}')
    depth = struct.unpack_from('<H', data, 63)[0] if minor >= 2 else 1
    faces = (7 if minor < 5 and first_frame != 0xffff else 6) if flags & 0x4000 else 1
    return {'format': name, 'format_id': format_id, 'width': width, 'height': height,
            'mips': data[56], 'frames': frames, 'frame': 0, 'flags': flags,
            'depth': depth, 'faces': faces}


def extract_dds(data):
    metadata = _header(data)
    if metadata['faces'] != 1 or metadata['depth'] != 1:
        raise ValueError('Cubemap and volume VTFs are outside basic surface texture loading')
    width, height, mips = stored_vtf_mips(data, metadata['format'])
    if metadata['format'] in FLOAT_VTF_FORMATS:
        return None, metadata
    return wrap_dds(width, height, metadata['format'], mips), metadata


class TextureLoader:
    def __init__(self):
        self.cache = {}
        # Large maps have tens of thousands of lightmap images. Index texture
        # identities once instead of scanning all those images for every VTF.
        self.existing = {}
        for image in bpy.data.images:
            path = image.get('sbsp_texture_path')
            if path:
                color_space = (SCENE_LINEAR_ENCODING if image.get('sbsp_vtf_is_float')
                               and image.get('sbsp_color_encoding') == SCENE_LINEAR_ENCODING
                               else image.colorspace_settings.name)
                key = (path.casefold(), image.get('sbsp_texture_sha256'),
                       image.get('sbsp_texture_role'), color_space)
                self.existing.setdefault(key, image)
        self.dds_count = 0
        self.fallback_count = 0

    def load(self, path, role):
        path = Path(path).resolve()
        key = (str(path).casefold(), role)
        if key in self.cache:
            return self.cache[key]
        return self.load_bytes(path.read_bytes(), str(path), role)

    def load_cubemap_bytes(self, data, source):
        """Pack the six Source cubemap faces as ordinary Blender images."""
        metadata = _header(data)
        width, height, faces = stored_vtf_cubemap_mips(data, metadata['format'], metadata['faces'])
        # Reuse the regular image loader and its lossless DDS / HDR handling.
        # Each synthetic VTF contains the original frame-0 face mip bytes.
        header = bytearray(80)
        header[:4] = b'VTF\0'
        struct.pack_into('<3I', header, 4, 7, 2, len(header))
        flags = struct.unpack_from('<I', data, 20)[0] & ~0x4000
        struct.pack_into('<HHIH', header, 16, width, height, flags, 1)
        struct.pack_into('<I', header, 52, metadata['format_id'])
        header[56] = metadata['mips']
        struct.pack_into('<i', header, 57, -1)
        struct.pack_into('<H', header, 63, 1)
        role = 'sky_hdr_base' if str(source).casefold().endswith('.hdr.vtf') else 'base'
        images = []
        for face, mips in enumerate(faces[:6]):
            face_data = bytes(header) + b''.join(reversed(mips))
            image = self.load_bytes(face_data, f'{source}#cubemap_face{face}', role)
            image['sbsp_cubemap_face'] = face
            image['sbsp_cubemap_source'] = str(source)
            images.append(image)
        return images

    def load_bytes(self, data, source, role):
        """Pack a VTF from a loose file, BSP pak or mounted game archive."""
        source = str(source)
        path = Path(source.replace('\\', '/'))
        key = (source.casefold(), role)
        if key in self.cache:
            return self.cache[key]
        digest = hashlib.sha256(data).hexdigest()
        is_color = role in ('base', 'sky_hdr_base')
        color_space = 'sRGB' if is_color else 'Non-Color'
        spaces = (color_space, SCENE_LINEAR_ENCODING, 'Linear Rec.709') if is_color else (color_space,)
        for expected_space in spaces:
            image = self.existing.get((source.casefold(), digest, role, expected_space))
            if image is not None:
                if expected_space == SCENE_LINEAR_ENCODING:
                    if image.colorspace_settings.is_data:
                        continue
                elif image.colorspace_settings.name != expected_space:
                    continue
                elif is_color and image.get('sbsp_vtf_is_float'):
                    if expected_space != 'Linear Rec.709' or working_space() != 'Linear Rec.709':
                        continue  # Rebuild legacy HDR images with unknown buffer primaries.
                self.cache[key] = image
                return image
        dds, metadata = extract_dds(data)
        image = None
        try:
            if dds is not None:
                with tempfile.TemporaryDirectory(prefix='source_bsp_vtf_') as directory:
                    temporary = Path(directory) / (path.stem + '.dds')
                    temporary.write_bytes(dds)
                    image = bpy.data.images.load(str(temporary), check_existing=False)
                    if tuple(image.size) != (metadata['width'], metadata['height']):
                        raise ValueError(f'Blender could not decode DDS for {path.name}')
                    image.colorspace_settings.name = color_space
                    image.alpha_mode = 'CHANNEL_PACKED'
                    image.pack()
                    if image.packed_file is None or bytes(image.packed_file.data) != dds:
                        raise ValueError('Blender did not retain the original DDS payload')
                encoding = 'DDS_ORIGINAL_MIPS'
                self.dds_count += 1
            else:
                # Preserve decoded precision rather than introducing another lossy codec.
                import numpy as np
                if metadata['format'] in FLOAT_VTF_FORMATS:
                    width, height, mips = stored_vtf_mips(data, metadata['format'])
                    dtype, channels = FLOAT_VTF_FORMATS[metadata['format']]
                    raw = np.frombuffer(mips[0], dtype=dtype).astype(np.float32).reshape(height, width, channels)
                    if metadata['format'] == 'RGBA16161616':
                        # Integer HDR sky textures use Source's 4.12 fixed-point
                        # radiance; ordinary unsigned textures are normalized.
                        raw /= 4096.0 if role == 'sky_hdr_base' else 65535.0
                    pixels = np.ones((height, width, 4), np.float32)
                    pixels[:, :, :3] = raw[:, :, :3]
                    if channels == 4 and role != 'sky_hdr_base':
                        pixels[:, :, 3] = raw[:, :, 3]
                    pixels = pixels.ravel()
                    is_float = True
                else:
                    raise ValueError(f"Unsupported VTF texture format {metadata['format']}")
                if len(pixels) != width * height * 4:
                    raise ValueError('Unexpected VTF pixel count')
                if not np.isfinite(pixels).all():
                    raise ValueError('VTF contains non-finite texture pixels')
                # Native VTF pixels are top-first; Blender images (including
                # its DDS loader) expose the bottom scanline first.
                pixels = pixels.reshape(height, width, 4)[::-1].copy().ravel()
                image = bpy.data.images.new(path.stem, width=width, height=height, alpha=True, float_buffer=True)
                if is_float and is_color:
                    set_scene_linear_image(image)
                    pixels = source_pixels_to_scene_linear(pixels)
                else:
                    image.colorspace_settings.name = color_space
                if is_float:
                    # PNG packing clamps HDR pixels; EXR retains their range after reload.
                    image.file_format = 'OPEN_EXR'
                # Source alpha is an independent material mask, as in the DDS
                # path. Do not premultiply HDR color when packed EXRs reload.
                image.alpha_mode = 'CHANNEL_PACKED'
                image.pixels.foreach_set(pixels)
                image.update()
                image.pack()
                encoding = 'DECODED_FLOAT'
                metadata['is_float'] = bool(is_float)
                self.fallback_count += 1
            image.name = path.stem
            image['sbsp_texture_path'] = source
            image['sbsp_texture_sha256'] = digest
            image['sbsp_texture_role'] = role
            image['sbsp_texture_encoding'] = encoding
            for key_name, value in metadata.items():
                image['sbsp_vtf_' + key_name] = value
            self.cache[key] = image
            return image
        except Exception:
            if image is not None and image.users == 0:
                bpy.data.images.remove(image)
            raise
