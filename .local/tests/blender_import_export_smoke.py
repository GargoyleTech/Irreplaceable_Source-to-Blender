import importlib.util
from pathlib import Path
import sys
import tempfile
import bpy

root = Path(__file__).resolve().parents[2] / 'addon'
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bsp_lightmap_io import fixture
spec = importlib.util.spec_from_file_location('sbsp_integration', root / '__init__.py', submodule_search_locations=[str(root)])
addon = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = addon
spec.loader.exec_module(addon)
addon.register()
from sbsp_integration.bsp import bsp_lightmap_io as storage
from sbsp_integration.lightmaps import lightmap_import as imp
from sbsp_integration.lightmaps import lightmap_export as exp
with tempfile.TemporaryDirectory() as temporary:
    path = Path(temporary) / 'fixture.bsp'
    path.write_bytes(fixture(bump=True, compressed=True))
    doc = storage.read_document(path)
    face = dict(doc.faces[0], lm_group=doc.layout[8], normal=(0, 0, 1))
    meta = imp.face_metadata(face, doc.texinfos, dict(import_id='integration', source_sha256=doc.source_sha256, source_path=str(path), lighting_mode=doc.mode))
    image, material = imp.get_or_create_lightmap_material(face, doc.lighting, {}, meta)
    image.name = 'Renamed without lightmap pattern'
    patches, count = exp.collect_replacements(doc, 'integration', 'ORIGINAL')
    assert patches == {} and count == 1
    output = exp.write_lightmaps_to_bsp_copy(str(path), import_id='integration')
    assert Path(output[0]).read_bytes() == path.read_bytes()
    pixels = list(image.pixels[:]); pixels[0] = 2.0; image.pixels.foreach_set(pixels)
    patches, _ = exp.collect_replacements(doc, 'integration', 'ORIGINAL')
    assert list(patches) == [(8, 0, 'base')]
    exp.write_lightmaps_to_bsp_copy(str(path), import_id='integration')
    changed = storage.read_document(output[0])
    assert changed.lighting[24:] == doc.lighting[24:]
addon.unregister()
print('SOURCE_BSP_IMPORT_EXPORT_SMOKE_OK')
