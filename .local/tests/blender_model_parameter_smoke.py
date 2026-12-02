"""Check alpha-masked model tint and view-dependent self illumination in Cycles."""
import importlib
from pathlib import Path
import sys
import tempfile
import types

import bpy

ROOT = Path(__file__).resolve().parents[2] / 'addon'
package = types.ModuleType('sbsp_model_parameter_test'); package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
materials = importlib.import_module(package.__name__ + '.materials.prop_material')
props = importlib.import_module(package.__name__ + '.models.prop_import')
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = 'CYCLES'
scene.cycles.samples = 1
scene.cycles.use_denoising = False
scene.render.resolution_x = scene.render.resolution_y = 16
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'OPEN_EXR'
scene.render.image_settings.color_depth = '32'
scene.world = bpy.data.worlds.new('black world')
scene.world.color = (0, 0, 0)

base = bpy.data.images.new('base', width=1, height=1, alpha=True, float_buffer=True)
base.colorspace_settings.name = 'Non-Color'
base.alpha_mode = 'CHANNEL_PACKED'
base.pixels[:] = [0.6, 0.4, 0.2, 0.25]
bpy.ops.mesh.primitive_plane_add(size=4)
obj = bpy.context.object
obj.data.uv_layers[0].name = 'material'
attr = obj.data.color_attributes.new(name='SourcePropLighting', type='FLOAT_COLOR', domain='POINT')
material = bpy.data.materials.new('model parameters')
obj.data.materials.append(material)
bpy.ops.object.camera_add(location=(0, 0, 5))
scene.camera = bpy.context.object
scene.camera.data.type = 'ORTHO'; scene.camera.data.ortho_scale = 2

with tempfile.TemporaryDirectory(dir=ROOT) as directory:
    for parameters, light, expected in (
        ({'$color': '[0.5 1 1]', '$blendtintbybasealpha': '1',
          '$blendtintcoloroverbase': '0'}, 1, (0.525, 0.4, 0.2)),
        ({'$selfillum': '1', '$selfillumfresnel': '1',
          '$selfillumfresnelminmaxexp': '[0.2 0.8 2]'}, 0, (0.12, 0.08, 0.04)),
    ):
        materials.build_prop_material(material, base, parameters=parameters)
        attr.data.foreach_set('color', [light, light, light, 1] * len(attr.data))
        props.set_prop_preview(obj, 'GAME')
        scene.render.filepath = str(Path(directory) / 'probe.exr')
        bpy.ops.render.render(write_still=True)
        rendered = bpy.data.images.load(scene.render.filepath, check_existing=False)
        pixel = rendered.pixels[:4]
        assert max(abs(pixel[i] - expected[i]) for i in range(3)) < 1e-4, (parameters, pixel, expected)
        bpy.data.images.remove(rendered)
    materials.build_prop_material(material, base, parameters={
        '$envmap': 'env_cubemap', '$phong': '1', '$envmapfresnel': '1',
        '$phongfresnelranges': '[0.2 0.5 0.8]'})
    assert any(node.label == '$envmapfresnel' for node in material.node_tree.nodes)
print('MODEL_PARAMETER_SMOKE_OK')

