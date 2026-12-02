# Architecture & Development

## Module Layout

All runtime add-on modules live under `addon/`. `addon/__init__.py` exposes Blender's add-on metadata and calls `addon/reload.py` to refresh child modules in dependency order on **F8** reload. `addon/ui/registration.py` registers operators, panels, menus, and `load_post` handlers. Add any new runtime module to `addon/reload.py` before modules that import from it.

| Folder | Responsibility |
| --- | --- |
| `addon/ui/` | Preferences, import/export operators, mounted-map browser, and baking panels |
| `addon/assets/` | Game profiles, Steam discovery, VPK/pak/loose mounts, VMT and VTF readers |
| `addon/bsp/` | BSP v20/21 lump I/O, LZMA decompression, geometry, displacement normals, entities, decals/overlays, foliage |
| `addon/models/` | MDL/VVD/VTX geometry, sequences, static/dynamic props, VHV and PPL data |
| `addon/materials/` | Blender shader graphs and VMT proxy compilation |
| `addon/lighting/` | Source lights, Cycles node groups, Eevee approximations, cubemaps, skyboxes, lightmap shadows |
| `addon/lightmaps/` | RGBExp32 codec, layout validation, atlases, mesh UVs, RNM/SSBump previews, BSP-copy export |
| `addon/baking/` | Brush, prop-vertex, and PPL bake jobs, scene state snapshots, sampling, export validation |
| `addon/sfm/` | ASCII DMX (`keyvalues2`) parsing, shot/timeline animation, facial flexes, rigs, constraints, sequencer tracks |

## Entry Points & Invariants

- **BSP import**: `addon/ui/bsp_operators.py` and `addon/ui/map_browser.py` resolve preferences and delegate to `addon/bsp/map_import.py`.
- **SFM import**: `addon/ui/sfm_operator.py` delegates to `addon/sfm/sfm_import.py`, sharing the `addon/assets/` and `addon/models/` pipelines and invoking the BSP import operator for referenced maps.
- **Displacement normals**: `addon/bsp/displacement_normals.py` reconstructs Source incident-cell grid normals and stitches shared edges/corners/T-junctions using BSP neighbor records only (no mesh welding or proximity matching).
- **Compatibility**: Keep `GameProfile` enum numbers in `addon/assets/game_profiles.py`, Blender operator `bl_idname`s, and `sbsp_*` custom property keys stable for saved `.blend` files.

## Running Tests

Pure-Python unit tests (no Blender required):

```bash
python -m unittest discover -s .local/tests
```

Blender smoke tests (background mode):

```bash
blender --background --factory-startup --python-exit-code 1 --python .local/tests/<script>.py
```

Asset-dependent checks use Steam auto-discovery or environment overrides (`SBSP_GAME_TF2`, `SBSP_GAME_SFM_TF`, `SBSP_GAME_PORTAL2_INSTALL`, etc.). Keep local fixtures, logs, and generated exports under `.local/tmp/` or `.local/artifacts/` (both gitignored).
