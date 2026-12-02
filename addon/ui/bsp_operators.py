"""Blender file import and skybox tools for BSP maps."""
import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy.types import Operator
from bpy_extras.io_utils import ImportHelper

from ..bsp.bsp_io import UNITS_SCALE, parse_sky_cameras
from ..bsp.map_import import import_map
from .import_settings import apply_import_defaults, default_game_directory


class IMPORT_OT_tf2_bsp_faces_lightmaps(Operator, ImportHelper):
    """Import TF2/Source BSP brush faces with original lightmaps + displacement geometry"""
    bl_idname = "import_scene.tf2_bsp_faces_lightmaps"
    bl_label = "TF2 BSP Faces + Lightmaps + Displacements (.bsp)"
    bl_options = {'REGISTER', 'UNDO'}

    filename_ext = ".bsp"
    filter_glob: StringProperty(
        default="*.bsp",
        options={'HIDDEN'},
        maxlen=255,
    )

    mounted_map: StringProperty(
        name='Mounted map',
        description='Virtual BSP path in the selected game',
        options={'HIDDEN'},
    )

    flip_lightmap_v: BoolProperty(
        name="Flip lightmap V",
        description="Flip lightmap UV vertically (Blender vs Source convention)",
        default=False,
    )

    convert_to_meters: BoolProperty(
        name="Convert Hammer units to meters",
        description=("Parent this map to an empty scaled using 1 Hammer unit = 0.0254 meters; "
                     "keep the imported objects' local transforms and mesh data unchanged"),
        default=False,
    )

    use_alt_texstring_mode: BoolProperty(
        name="Alt texdata string mode",
        description=(
            "If some maps show wrong material names, try toggling this.\n"
            "Standard: nameID indexes a table of offsets.\n"
            "Alt: nameID is treated as direct offset into string data."
        ),
        default=False,
    )
    
    tf_materials_dir: StringProperty(
        name="Game / Materials Folder",
        description="Game installation, game folder (such as tf), or materials folder",
        subtype='DIR_PATH',
        default="",
    )

    auto_load_textures: BoolProperty(
        name="Load VMT materials and textures",
        description="Load VMT materials and textures from the BSP and game mounts; pack original DDS mip data when supported",
        default=True,
    )

    emissive_materials_cast_light: BoolProperty(
        name="Emissive materials cast light",
        description=("Allow imported material glow and baked-lighting previews to illuminate the scene; "
                     "when disabled, their emission is visible only to the camera"),
        default=False,
    )

    load_lightmap_images: BoolProperty(
        name="Load original lightmap images",
        description=("Disable for much faster imports under Blender lighting. "
                     "Game lightmap preview, baking and BSP export require these images; "
                     "reimport with this enabled to use those features"),
        default=True,
    )

    use_lightmap_atlases: BoolProperty(
        name="Use lightmap atlases",
        description="Pack original lightmap passes into shared float images for faster import; keep per-face sampling, baking and BSP export",
        default=True,
    )

    setup_lightmap_shadows: BoolProperty(
        name="Set up shadows on lightmaps",
        description="Create Cycles shadow catchers and compositor nodes for added models; increases import time",
        default=False,
    )

    import_lights: BoolProperty(
        name="Import Source lights",
        description="Import Source lights, sky ambient and Eevee reflection probes at cubemap positions",
        default=True,
    )

    import_3d_skybox: BoolProperty(
        name="Set up 3D skybox (Cycles)",
        description="Use Ray Portal materials on Source sky surfaces to show the 3D skybox in Cycles",
        default=True,
    )

    import_2d_skybox: BoolProperty(
        name="Import 2D skybox",
        description="Load the map's six sky textures from the BSP and selected game, including HDR skies",
        default=True,
    )

    load_static_props: BoolProperty(
        name="Import prop models",
        description="Load static props and supported entity/detail models from the game",
        default=True,
    )

    import_entities: BoolProperty(
        name="Import common entities",
        description="Import control points, pickups, team spawns and common brush/model entities",
        default=True,
    )

    import_decals: BoolProperty(
        name="Import decals and overlays",
        description="Project compiled overlays and static decals onto their map surfaces",
        default=True,
    )

    import_foliage: BoolProperty(
        name="Import foliage and detail props",
        description="Import the map's compiled detail sprites and supported detail models",
        default=True,
    )

    load_prop_vertex_lighting: BoolProperty(
        name="Read prop lighting",
        description="Read matching prop lightmaps and LDR/HDR vertex lighting from the BSP",
        default=True,
    )

    lighting_mode: EnumProperty(
        name="Lighting",
        items=[('AUTO', 'Auto (prefer HDR)', 'Use HDR when present, otherwise LDR'),
               ('LDR', 'LDR', 'Import faces and lighting from the LDR lumps'),
               ('HDR', 'HDR', 'Import faces and lighting from the HDR lumps')],
        default='AUTO',
    )

    def execute(self, context):
        apply_import_defaults(self, context)
        if not self.properties.is_property_set('tf_materials_dir'):
            self.tf_materials_dir = default_game_directory(context)
        return import_map(context, self, self.report)

    def invoke(self, context, event):
        apply_import_defaults(self, context)
        if not self.properties.is_property_set('tf_materials_dir'):
            self.tf_materials_dir = default_game_directory(context)
        return ImportHelper.invoke(self, context, event)


class TF2_OT_apply_3d_skybox_transform(bpy.types.Operator):
    """Scale selected 3D skybox geometry around the sky_camera origin"""
    bl_idname = "tf2.apply_3d_skybox_transform"
    bl_label = "Apply 3D Skybox Transform"

    bsp_path: bpy.props.StringProperty(
        name="BSP Path",
        description="Path to the BSP this scene was imported from",
        subtype='FILE_PATH',
        default="",
    )

    sky_index: bpy.props.IntProperty(
        name="Sky Camera Index",
        description="Index of sky_camera to use (0 = first)",
        default=0,
        min=0,
    )

    def execute(self, context):
        if not self.bsp_path:
            self.report({'ERROR'}, "No BSP path set")
            return {'CANCELLED'}

        cams = parse_sky_cameras(self.bsp_path, units_scale=UNITS_SCALE)
        if not cams:
            self.report({'ERROR'}, "No sky_camera entities found in BSP")
            return {'CANCELLED'}

        cam = cams[min(self.sky_index, len(cams) - 1)]
        origin = cam["origin"]
        scale = cam["scale"]

        if scale <= 0.0:
            scale = 16.0

        print(
            f"[INFO] Applying 3D skybox transform using sky_camera {cam['index']}: "
            f"origin={tuple(origin)}, scale={scale}"
        )

        sel = [obj for obj in context.selected_objects if obj.type == 'MESH']
        if not sel:
            self.report({'WARNING'}, "No mesh objects selected")
            return {'CANCELLED'}

        for obj in sel:
            me = obj.data
            mw = obj.matrix_world
            inv_mw = mw.inverted()
            root = obj.parent
            while root and root.get('sbsp_kind') != 'map_root':
                root = root.parent
            world_origin = root.matrix_world @ origin if root else origin

            for v in me.vertices:
                w = mw @ v.co
                w_new = world_origin + (w - world_origin) * scale
                v.co = inv_mw @ w_new

        self.report(
            {'INFO'},
            f"3D skybox transform applied to {len(sel)} objects using sky_camera {cam['index']}"
        )
        return {'FINISHED'}
