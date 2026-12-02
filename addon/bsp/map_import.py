"""Orchestrate the Source BSP map import pipeline."""
import uuid

import bpy

from .bsp_io import UNITS_SCALE, parse_faces_and_lightmaps
from .bsp_lightmap_io import parse_document, read_document
from .detail_import import import_detail_props
from .entity_import import import_entities
from .overlay_import import import_overlays
from .scene_setup import parent_import_to_meter_root
from ..assets.game_mount import GameMount
from ..assets.texture_data import materials_directory
from ..assets.texture_import import assign_vmt_textures_to_objects
from ..lighting import dynamic_shadows
from ..lighting.light_data import lights_from_document
from ..lighting.light_import import import_source_lights, set_light_collection_defaults
from ..lighting.skybox_assets import sky_faces
from ..lighting.skybox_import import setup_skybox
from ..lighting.skybox_nodes import create_sky_group, install_sky_world
from ..lightmaps.lightmap_import import create_displacement_objects, create_face_objects_with_lightmaps, prepare_lightmap_atlases
from ..lightmaps.lightmap_preview import set_scene_lighting
from ..materials.lmg_material import set_camera_only_glow
from ..models.prop_import import import_static_props


def import_map(context, options, report):
    mount = None
    game_path = bpy.path.abspath(options.tf_materials_dir)
    if options.auto_load_textures or options.load_static_props or options.mounted_map:
        if not game_path:
            report({'ERROR'}, 'Set a game folder in the importer or Source BSP add-on preferences')
            return {'CANCELLED'}
        try:
            materials_directory(game_path)
            mount = GameMount(game_path)
        except (ValueError, OSError, RuntimeError) as error:
            report({'ERROR'}, f'Game mount: {error}')
            return {'CANCELLED'}
    try:
        if options.mounted_map:
            asset = mount.find(options.mounted_map)
            if asset is None:
                raise FileNotFoundError(f'Mounted map not found: {options.mounted_map}')
            document = parse_document(asset.data, path=str(asset.path) if asset.path else asset.source,
                                      lighting_mode=options.lighting_mode)
        else:
            document = read_document(options.filepath, options.lighting_mode)
        parsed_lights = lights_from_document(document) if options.import_lights else None
        (
            brush_faces,
            texinfos,
            lighting_blob,
            all_faces,
            dispinfos,
            dispverts,
        ) = parse_faces_and_lightmaps(
            document.path,
            use_alt_texstring_mode=options.use_alt_texstring_mode,
            document=document,
        )
    except Exception as e:
        report({'ERROR'}, f"Failed to parse BSP: {e}")
        print("[ERROR] Exception in parse_faces_and_lightmaps:", e)
        return {'CANCELLED'}

    lm_cache = {'load_lightmap_images': options.load_lightmap_images}
    import_context = {
        'import_id': uuid.uuid4().hex,
        'source_sha256': document.source_sha256,
        'source_path': document.path,
        'lighting_mode': document.mode,
    }
    if options.mounted_map:
        import_context['mounted_map'] = options.mounted_map
        import_context['game_directory'] = game_path

    if options.load_lightmap_images and options.use_lightmap_atlases:
        prepare_lightmap_atlases(brush_faces, all_faces, dispinfos, dispverts,
                                texinfos, lighting_blob, lm_cache, import_context,
                                options.flip_lightmap_v)

    create_face_objects_with_lightmaps(
        context,
        brush_faces,
        texinfos,
        lighting_blob,
        lm_cache=lm_cache,
        flip_lightmap_v=options.flip_lightmap_v,
        import_context=import_context,
    )

    create_displacement_objects(
        context,
        all_faces,
        dispinfos,
        dispverts,
        texinfos,
        lighting_blob,
        lm_cache=lm_cache,
        flip_lightmap_v=options.flip_lightmap_v,
        import_context=import_context,
    )

    for key, value in import_context.items():
        context.scene['sbsp_' + key] = value
    if not options.mounted_map:
        for key in ('sbsp_mounted_map', 'sbsp_game_directory'):
            if key in context.scene:
                del context.scene[key]
    if mount is not None:
        context.scene.sbsp_materials_dir = options.tf_materials_dir
    context.scene['sbsp_job_id'] = ''
    context.scene['sbsp_job_manifest'] = ''
    context.scene['sbsp_bake_summary'] = ''
    context.scene['sbsp_bake_skipped'] = ''
    context.scene['sbsp_bake_directional'] = False

    light_message = ''
    light_summary = None
    if options.import_lights:
        light_summary = import_source_lights(
            context, document, import_context, units_scale=UNITS_SCALE, parsed=parsed_lights,
            normalize_direction=options.convert_to_meters, game_path=game_path, mount=mount)
        light_message = (f"; {len(light_summary['objects'])} lights, "
                         f"{light_summary['ambient']} sky ambient "
                         f"and {len(light_summary['reflection_probes'])} reflection probes "
                         f"({len(light_summary['warnings'])} light notes)")

    texture_message = ''
    if options.auto_load_textures:
        objects = [obj for obj in context.scene.objects
                   if obj.get('sbsp_import_id') == import_context['import_id']]
        summary = assign_vmt_textures_to_objects(game_path, objects, document=document, mount=mount)
        texture_message = f"; textures on {summary['objects']} objects ({len(summary['warnings'])} material warnings)"

    prop_message = ''
    if options.load_static_props:
        try:
            prop_summary = import_static_props(
                context, document, import_context, game_path,
                load_textures=options.auto_load_textures,
                load_vertex_lighting=options.load_prop_vertex_lighting, units_scale=UNITS_SCALE, mount=mount)
            prop_message = (f"; {prop_summary['imported']}/{prop_summary['total']} static props, "
                            f"{prop_summary['vertex_lit']} with vertex lighting, {prop_summary['lightmapped']} lightmapped")
        except Exception as error:
            report({'WARNING'}, f'Props: {error}')
            print('[Source BSP props] Import failed:', error)

    decal_message = ''
    if options.import_decals:
        try:
            decals = import_overlays(context, document, all_faces, texinfos, import_context,
                                     game_path, load_textures=options.auto_load_textures,
                                     mount=mount, units_scale=UNITS_SCALE)
            decal_message = f"; {decals['overlays']} overlay surfaces, {decals['decals']} decals"
            if decals['warnings']:
                report({'WARNING'}, f"Decals: {len(decals['warnings'])} notes (see System Console)")
        except Exception as error:
            report({'WARNING'}, f'Decals: {error}')
            print('[Source BSP decals] Import failed:', error)

    entity_message = ''
    if options.import_entities:
        try:
            entities = import_entities(context, document, import_context, game_path,
                                           load_models=options.load_static_props,
                                           load_textures=options.auto_load_textures,
                                           mount=mount, units_scale=UNITS_SCALE)
            entity_message = f"; {entities['entities']} entities, {entities['models']} entity models"
            if entities['warnings']:
                report({'WARNING'}, f"Entities: {len(entities['warnings'])} notes (see System Console)")
        except Exception as error:
            report({'WARNING'}, f'Entities: {error}')
            print('[Source BSP entities] Import failed:', error)

    foliage_message = ''
    if options.import_foliage:
        try:
            foliage = import_detail_props(context, document, import_context, game_path,
                                          load_textures=options.auto_load_textures,
                                          load_models=options.load_static_props,
                                          mount=mount, units_scale=UNITS_SCALE,
                                          separate_skybox=options.import_3d_skybox)
            foliage_message = f"; {foliage['sprites']} foliage sprites, {foliage['models']} detail models"
            if foliage['warnings']:
                report({'WARNING'}, f"Foliage: {len(foliage['warnings'])} notes (see System Console)")
        except Exception as error:
            report({'WARNING'}, f'Foliage: {error}')
            print('[Source BSP foliage] Import failed:', error)

    sky_message = ''
    sky_group = None
    if options.import_2d_skybox:
        try:
            sky_assets = sky_faces(document, game_path, mount=mount)
            if sky_assets['name']:
                sky_group, sky_warnings = create_sky_group(sky_assets, import_context['import_id'])
                sky_warnings = sky_assets['warnings'] + sky_warnings
                if sky_group:
                    install_sky_world(context, sky_group, import_context)
                    sky_message = f"; 2D sky {sky_assets['name']}"
                if sky_warnings:
                    report({'WARNING'}, f"2D skybox: {len(sky_warnings)} asset warnings (see System Console)")
                    for warning in sky_warnings:
                        print('[Source BSP 2D skybox]', warning)
        except Exception as error:
            report({'WARNING'}, f'2D skybox: {error}')
            print('[Source BSP 2D skybox] Setup failed:', error)
    if options.import_3d_skybox or sky_group:
        try:
            sky_summary = setup_skybox(context, document, import_context, units_scale=UNITS_SCALE,
                                       sky_group=sky_group, use_3d=options.import_3d_skybox,
                                       root_space=options.convert_to_meters)
            if sky_summary['cameras']:
                sky_message += f"; {sky_summary['portals']} 3D sky portals (Cycles)"
            for warning in sky_summary['warnings']:
                report({'WARNING'}, f'3D skybox: {warning}')
                print('[Source BSP skybox]', warning)
        except Exception as error:
            report({'WARNING'}, f'3D skybox: {error}')
            print('[Source BSP skybox] Setup failed:', error)

    set_scene_lighting(context.scene)
    materials = {slot.material for obj in context.scene.objects
                 if obj.type == 'MESH' and obj.get('sbsp_import_id') == import_context['import_id']
                 for slot in obj.material_slots if slot.material is not None}
    for material in materials:
        set_camera_only_glow(material, not options.emissive_materials_cast_light)
    if options.convert_to_meters:
        parent_import_to_meter_root(context, import_context)

    shadow_message = ''
    if options.setup_lightmap_shadows and options.load_lightmap_images:
        receivers = dynamic_shadows.setup_dynamic_shadows(context)
        if receivers:
            shadow_message = f'; shadows on {receivers} lightmapped surfaces'

    if light_summary and context.scene.render.engine != light_summary['initial_engine']:
        # The optional shadow setup can switch the scene to Cycles during
        # import; keep the newly created lights matched to that final mode.
        set_light_collection_defaults(context.scene, light_summary['cycles_collection'],
                                      light_summary['eevee_collection'])
        dynamic_shadows.update_dynamic_shadows(context.scene)

    report(
        {'INFO'},
        (
            f"Imported {len(brush_faces)} brush faces "
            f"and {len(dispinfos)} displacement entries{light_message}{texture_message}{prop_message}{decal_message}{entity_message}{foliage_message}{sky_message}{shadow_message} (see System Console)."
        )
    )
    return {'FINISHED'}
