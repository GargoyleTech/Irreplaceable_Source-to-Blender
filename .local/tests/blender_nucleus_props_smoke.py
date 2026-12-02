"""Real Nucleus MDL/VMT skins, shader dispatch, VHV isolation and saved proxies.

blender --background --factory-startup --python-exit-code 1 --python this_file.py
  -- <game/tf folder> [artifact directory]
"""
import hashlib
import importlib
import json
from pathlib import Path
import sys
import tempfile
import types

import bpy

from sys import path as _sys_path
from pathlib import Path as _Path
_sys_path.insert(0, str(_Path(__file__).resolve().parent))
from _support import game_path

ROOT = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(ROOT.parent))
package = types.ModuleType('source_bsp_nucleus_test'); package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
props = importlib.import_module(package.__name__ + '.models.prop_import')
vertex = importlib.import_module(package.__name__ + '.materials.vertexlit_material')
proxies = importlib.import_module(package.__name__ + '.materials.texture_proxies')
io = importlib.import_module(package.__name__ + '.bsp.bsp_lightmap_io')
arguments = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
game = Path(arguments[0] if arguments else game_path('SFM_TF'))
artifacts = Path(arguments[1]) if len(arguments) > 1 else None
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.fps = 30
assets = [*(game / 'materials/models/props_nucleus').glob('*'),
          *(game / 'models/props_nucleus').glob('*')]
digests = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in assets if path.is_file()}
models = props._Models(game, True)
try:
    for path in sorted((game / 'models/props_nucleus').glob('*.mdl')):
        record = models.model('models/props_nucleus/' + path.name)
        assert record['container'].objects, path.name
        for obj, plan in zip(record['container'].objects, record['plans']):
            assert len(obj.material_slots) == len(plan[2]), path.name
            assert obj.data.uv_layers.get('material'), path.name
        print('NUCLEUS_MODEL_OK', path.name, [plan[2] for plan in record['plans']])
    for path in sorted((game / 'materials/models/props_nucleus').glob('*.vmt')):
        material = models.material('models/props_nucleus/' + path.stem, True)
        assert material.get('sbsp_base_image'), (path.name, models.warnings)
        assert material['sbsp_base_image'].packed_file, path.name
        if material['sbsp_vmt_shader'] == 'vertexlitgeneric':
            assert material.get('sbsp_vertex_material_schema') == vertex.SCHEMA
        else:
            assert material.get('sbsp_prop_unlit'), path.name
            assert 'Source prop vertex lighting' not in material.node_tree.nodes
    energy = models.material('models/props_nucleus/mp_energy2', True)
    values = json.loads(energy['sbsp_vmt_parameters'])
    assert len(list(proxies.proxy_entries(values))) == 2
    assert energy['sbsp_vmt_texture_texture2'].packed_file
    assert energy.node_tree.nodes.get('$basetexturetransform TextureScroll')
    assert energy.node_tree.nodes.get('$texture2transform TextureScroll')
    assert energy.node_tree.nodes.get('Source additive blending')
    modulate = models.material('models/props_nucleus/mp_energy', True)
    assert modulate.node_tree.nodes.get('Source modulate transmission')
    assert modulate['sbsp_base_image'].colorspace_settings.name == 'Non-Color'
    assert not energy.use_backface_culling and not modulate.use_backface_culling
    assert not models.warnings, models.warnings
finally:
    models.cleanup()

document = io.read_document(game / 'maps/arena_nucleus.bsp')
original_props = props.static_props
props.static_props = lambda doc: [p for p in original_props(doc) if '/props_nucleus/' in p.model.lower()]
try:
    summary = props.import_static_props(bpy.context, document,
        dict(import_id='nucleus-validation', source_sha256=document.source_sha256,
             source_path=document.path, lighting_mode=document.mode), str(game))
finally:
    props.static_props = original_props
assert summary['imported'] == 13, summary
assert not [w for w in summary['warnings'] if 'lighting' not in w.lower() and 'vhv' not in w.lower()], summary
objects = [obj for obj in scene.objects if 'sbsp_prop_index' in obj]
energy_props = [obj for obj in objects if obj['sbsp_prop_model'].endswith('mp_energy.mdl')]
assert len(energy_props) == 2
assert {obj['sbsp_prop_skin'] for obj in energy_props} == {0, 1}
assert {slot.material['sbsp_vmt_shader'] for obj in energy_props for slot in obj.material_slots} == {'modulate', 'unlittwotexture'}
assert all(slot.link == 'OBJECT' for obj in energy_props for slot in obj.material_slots)
assert energy_props[0].material_slots[0].material != energy_props[1].material_slots[0].material
for obj in energy_props:
    attr = obj.data.color_attributes.get(vertex.BAKED_ATTRIBUTE)
    if attr is None:
        attr = obj.data.color_attributes.new(name=vertex.BAKED_ATTRIBUTE, type='FLOAT_COLOR', domain='POINT')
    attr.data.foreach_set('color', [0, 0, 0, 1] * len(attr.data))
for mode in ('GAME', 'BAKED', 'BLENDER'):
    for obj in objects:
        props.set_prop_preview(obj, mode)
    for obj in energy_props:
        for slot in obj.material_slots:
            assert slot.material.get('sbsp_prop_unlit')
            assert not slot.material.get(vertex.BAKED_PROPERTY)
            assert not slot.material.get('sbsp_use_game_lightmaps')
            assert 'Source prop vertex lighting' not in slot.material.node_tree.nodes
animated = next(slot.material for obj in energy_props for slot in obj.material_slots
                if slot.material['sbsp_vmt_shader'] == 'unlittwotexture')
scene.frame_set(16)
assert abs(animated.node_tree.nodes[proxies.TIME_NODE].outputs[0].default_value - 0.5) < 1e-6
with tempfile.TemporaryDirectory(dir=ROOT) as directory:
    target = artifacts if artifacts else Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    path = target / 'nucleus-validation.blend'
    name = animated.name
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    bpy.ops.wm.open_mainfile(filepath=str(path))
    animated = bpy.data.materials[name]
    scene = bpy.context.scene
    scene.render.fps = 60
    scene.frame_set(16)
    assert abs(animated.node_tree.nodes[proxies.TIME_NODE].outputs[0].default_value - 0.25) < 1e-6
    assert len(list(proxies.proxy_entries(json.loads(animated['sbsp_vmt_parameters'])))) == 2
    assert animated['sbsp_vmt_texture_texture2'].packed_file
assert all(hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in digests.items())
print('SOURCE_BSP_NUCLEUS_PROPS_OK', json.dumps(summary))
