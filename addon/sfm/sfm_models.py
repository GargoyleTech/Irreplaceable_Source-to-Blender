"""Instantiate independently animated Source MDL models for SFM sessions."""
from pathlib import Path, PurePosixPath

import bpy
from mathutils import Vector

from ..models.prop_import import _Models
from ..assets.game_mount import GameMount
from ..assets.steam_paths import find_steam_game


def create_sfm_mount(session_path, game_directory=''):
    """Locate the SFM install and build a GameMount prioritizing session mod then usermod."""
    session = Path(session_path).expanduser().resolve()
    game_root = next((p for p in session.parents if (p / 'sfm.exe').is_file()), None)
    if game_root is None and game_directory:
        chosen = Path(bpy.path.abspath(game_directory)).expanduser().resolve()
        game_root = next((p for p in (chosen / 'game', chosen, *chosen.parents) if (p / 'sfm.exe').is_file()), None)
    if game_root is None and not game_directory:
        game_root = find_steam_game(('SourceFilmmaker',), 'game', marker='sfm.exe')
    if game_root is None:
        if not game_directory:
            raise ValueError('Could not locate the SFM game folder; choose a game directory')
        return GameMount(bpy.path.abspath(game_directory))

    try:
        rel = session.relative_to(game_root)
        session_mod = game_root / rel.parts[0] if len(rel.parts) > 1 else None
    except ValueError:
        session_mod = None
    if not session_mod or not session_mod.is_dir():
        chosen = Path(bpy.path.abspath(game_directory)).expanduser().resolve() if game_directory else None
        session_mod = chosen if chosen and chosen.parent == game_root and chosen.is_dir() else game_root / 'usermod'

    primary = GameMount(session_mod)
    usermod = game_root / 'usermod'
    if usermod.is_dir() and usermod != session_mod:
        user = GameMount(usermod)
        # Preserve the session mod's loose files and VPKs ahead of usermod,
        # then honor the user's gameinfo, followed by remaining mod mounts.
        own = []
        for mount in primary.mounts:
            path = getattr(mount, 'path', mount)
            if path == session_mod or path.parent == session_mod:
                own.append(mount)
        ordered = own + user.mounts + primary.mounts
        seen, unique = set(), []
        for mount in ordered:
            path = getattr(mount, 'path', mount)
            key = str(path).casefold()
            if key not in seen:
                seen.add(key)
                unique.append(mount)
        primary.mounts, primary._seen = unique, seen
        primary._missing.clear()
    return primary


class SFMModelLoader:
    """Cache model templates until close(), and create independent instances."""

    def __init__(self, game_directory, load_textures=True, mount=None, document=None):
        self.models = _Models(game_directory, load_textures, document=document, mount=mount, allow_dynamic=True)

    @property
    def warnings(self):
        return self.models.warnings

    def close(self):
        self.models.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    @staticmethod
    def _model_path(model_path):
        path = str(model_path).replace('\\', '/').lstrip('/')
        if not path.casefold().endswith('.mdl'):
            path += '.mdl'
        if not path.casefold().startswith('models/'):
            path = 'models/' + path
        return path

    def model_asset(self, model_path):
        """Return the mounted MDL SourceAsset, or None if it is missing."""
        return self.models.provider.find(self._model_path(model_path))

    def instantiate(self, model_path, collection, name=None, parent=None, skin=0, body=0, rig=None, *, source_root=None):
        """Instantiate an MDL into collection -> (armature_or_None, meshes)."""
        path = self._model_path(model_path)
        record = self.models.model(path)
        container, mdl = record['container'], record['mdl']
        cubemap = None
        if source_root is not None and self.models.cubemap_samples:
            # The session root applies the Blender unit conversion. Its children
            # still use Source coordinates, including the MDL illumination point.
            origin = Vector(record['illumination_position'])
            ancestor = parent
            while ancestor is not None and ancestor != source_root:
                origin = ancestor.matrix_basis @ origin
                ancestor = ancestor.parent
            cubemap = self.models.cubemap_at(origin)
        name = name or PurePosixPath(path).stem
        skin = max(0, int(skin))
        body = max(0, int(body))
        created = []
        try:
            armature = rig
            if rig is not None:
                if container.armature is None or rig.type != 'ARMATURE':
                    raise ValueError('A variant rig requires a matching skeletal model')
                rig_model = rig.get('sfm_model')
                if rig_model and rig_model.casefold() != path.casefold():
                    raise ValueError('Variant rig belongs to a different Source model')
            elif container.armature is not None:
                armature = container.armature.copy()
                created.append(armature)
                armature.data = container.armature.data
                armature.name = name + '_rig'
                armature.parent = parent
                armature.matrix_parent_inverse.identity()
                collection.objects.link(armature)
            bases = []
            base = 1
            body_bases = record.get('body_bases', ())
            for index, part in enumerate(mdl.body_parts):
                bases.append(body_bases[index] if index < len(body_bases) and body_bases[index] > 0 else base)
                base *= max(1, len(part.models))
            meshes = []
            for plan_index, (template, (part_index, model_index, material_ids)) in enumerate(zip(container.objects, record['plans'])):
                part = mdl.body_parts[part_index]
                if model_index != (body // bases[part_index]) % max(1, len(part.models)):
                    continue
                obj = template.copy()
                created.append(obj)
                obj.data = template.data
                obj.parent = armature or parent
                obj.matrix_parent_inverse.identity()
                for modifier in obj.modifiers:
                    if modifier.type == 'ARMATURE' and modifier.object == container.armature:
                        modifier.object = armature
                collection.objects.link(obj)
                obj['sfm_model'] = path
                obj['sfm_plan_index'] = plan_index
                for slot, material_id in zip(obj.material_slots, material_ids):
                    selected = material_id
                    if (skin < mdl.header.skin_family_count and
                            material_id < mdl.header.skin_reference_count):
                        selected = record['skins'][skin * mdl.header.skin_reference_count + material_id]
                    if 0 <= selected < len(mdl.materials):
                        material_name = mdl.materials[selected].name
                        slot.link = 'OBJECT'
                        slot.material = self.models.material(record['names'][material_name], False, cubemap=cubemap)
                meshes.append(obj)
            if armature:
                armature['sfm_model'] = path
            return armature, meshes
        except Exception:
            for obj in reversed(created):
                bpy.data.objects.remove(obj, do_unlink=True)
            raise
