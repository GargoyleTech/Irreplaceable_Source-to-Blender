"""Composite new Cycles shadows over imported, already-lit surfaces."""

import bpy
from bpy.app.handlers import persistent

from ..baking.bake_materials import surface_transport_material


ROLE = 'sbsp_shadow_role'
SOURCE = 'sbsp_shadow_source'
ACTIVE = 'sbsp_dynamic_shadows_active'
AOV = 'Source Lightmap Receiver'
VERSION = 1


def _layer_collection(root, collection):
    if root.collection == collection:
        return root
    for child in root.children:
        found = _layer_collection(child, collection)
        if found is not None:
            return found
    return None


def _owned_collection(scene, role, name):
    for collection in scene.collection.children:
        if collection.get(ROLE) == role:
            return collection
    collection = bpy.data.collections.new(name)
    collection[ROLE] = role
    scene.collection.children.link(collection)
    return collection


def _receiver(obj):
    return (obj.type == 'MESH' and obj.get('sbsp_schema') == 1
            and not obj.get('sbsp_sky') and obj.visible_shadow)


def _receiver_aov(material):
    tree = material.node_tree if material else None
    switch = tree.nodes.get('Use lightmap preview') if tree else None
    if switch is None:
        return
    node = next((node for node in tree.nodes if node.get(ROLE) == 'mask'), None)
    if node is None:
        node = tree.nodes.new('ShaderNodeOutputAOV')
        node[ROLE] = 'mask'
        node.name = node.label = AOV
        node.location = (switch.location.x, switch.location.y + 180)
    node.aov_name = AOV
    if not node.inputs['Value'].is_linked:
        tree.links.new(switch.outputs[0], node.inputs['Value'])


def _isolate_receiver(scene, obj):
    # Keep the existing hierarchy. Static surfaces are catchers in the auxiliary
    # layer, so their already-baked mutual shadows are not composited again.
    for parent in tuple(obj.users_collection):
        if parent.get(ROLE) == 'receivers':
            continue
        collection = next((child for child in parent.children
                           if child.get(ROLE) == 'receivers'
                           and child.get('sbsp_shadow_scene') == scene), None)
        if collection is None:
            collection = bpy.data.collections.new(parent.name + ' - Lightmapped')
            collection[ROLE] = 'receivers'
            collection['sbsp_shadow_scene'] = scene
            parent.children.link(collection)
        collection.objects.link(obj)
        parent.objects.unlink(obj)


def _proxy(source, collection, materials):
    proxy = source.copy()
    proxy.name = 'Source shadow - ' + source.name
    # Proxies share geometry, but must never become import/export/bake targets.
    for key in tuple(proxy.keys()):
        if key.startswith('sbsp_'):
            del proxy[key]
    proxy[ROLE] = 'catcher'
    proxy[SOURCE] = source
    proxy.animation_data_clear()
    proxy.constraints.clear()
    proxy.parent = None
    follow = proxy.constraints.new('COPY_TRANSFORMS')
    follow.name = 'Follow imported surface'
    follow.target = source
    proxy.is_shadow_catcher = True
    proxy.hide_select = True
    collection.objects.link(proxy)
    for slot in proxy.material_slots:
        source_material = slot.material
        if source_material not in materials:
            material = surface_transport_material(source_material)
            material.name = 'Source shadow - ' + (source_material.name if source_material else 'Diffuse')
            material[ROLE] = 'transport'
            if source_material is not None:
                material[SOURCE] = source_material
            materials[source_material] = material
        slot.link = 'OBJECT'
        slot.material = materials[source_material]
    return proxy


def _sync_layers(scene, base, shadow, catchers):
    def sync(source, target):
        for child in target.children:
            original = source.children.get(child.name)
            role = child.collection.get(ROLE)
            if role == 'catchers':
                child.exclude = False
                child.hide_viewport = False
                child.holdout = False
                child.indirect_only = False
                continue
            if original is not None:
                child.exclude = original.exclude or role == 'receivers'
                child.hide_viewport = original.hide_viewport
                child.holdout = original.holdout
                child.indirect_only = original.indirect_only
                sync(original, child)
    sync(base.layer_collection, shadow.layer_collection)
    for layer in scene.view_layers:
        if layer == shadow:
            continue
        collection = _layer_collection(layer.layer_collection, catchers)
        if collection is not None:
            collection.exclude = True


def _render_objects(root):
    if root.exclude or root.collection.hide_render:
        return set()
    objects = set(root.collection.objects)
    for child in root.children:
        objects.update(_render_objects(child))
    return objects


def _compositor(scene, base, shadow):
    tree = scene.compositing_node_group
    if tree is None:
        tree = bpy.data.node_groups.new('Source BSP Compositor', 'CompositorNodeTree')
        scene.compositing_node_group = tree
        tree.interface.new_socket(name='Image', in_out='OUTPUT', socket_type='NodeSocketColor')
        output = tree.nodes.new('NodeGroupOutput')
        output.location = (700, 180)
        render = tree.nodes.new('CompositorNodeRLayers')
        render.scene, render.layer = scene, base.name
        render.location = (-400, 180)
        tree.links.new(render.outputs['Image'], output.inputs['Image'])
    # A shared compositor must not acquire references to another scene's layers.
    elif tree.users > 1:
        tree = tree.copy()
        scene.compositing_node_group = tree

    nodes, links = tree.nodes, tree.links
    aov = base.aovs.get(AOV)
    if aov is None:
        aov = base.aovs.add()
        aov.name = AOV
    aov.type = 'VALUE'
    shadow_limit = next((node for node in nodes if node.get(ROLE) == 'limit'), None)
    if shadow_limit is None:
        shadow_limit = nodes.new('ShaderNodeVectorMath')
        shadow_limit[ROLE] = 'limit'
        shadow_limit.name = shadow_limit.label = 'Source - Shadows only'
        shadow_limit.operation = 'MINIMUM'
        shadow_limit.inputs[1].default_value = (1, 1, 1)
        shadow_limit.location = (-120, -180)
    shadow_node = next((node for node in nodes if node.get(ROLE) == 'pass'), None)
    if shadow_node is None:
        shadow_node = nodes.new('CompositorNodeRLayers')
        shadow_node[ROLE] = 'pass'
        shadow_node.name = shadow_node.label = 'Source - New model shadows'
        shadow_node.location = (-400, -180)
    shadow_node.scene, shadow_node.layer = scene, shadow.name
    links.new(shadow_node.outputs['Shadow Catcher'], shadow_limit.inputs[0])
    # Preserve user grading/effects by inserting at the original render input,
    # rather than replacing the existing output or clearing the node graph.
    for render in tuple(nodes):
        if (render.bl_idname != 'CompositorNodeRLayers' or render == shadow_node
                or render.scene not in (None, scene) or render.layer != base.name):
            continue
        image = render.outputs['Image']
        destinations = [link.to_socket for link in image.links
                        if link.to_node.get(ROLE) != 'multiply']
        multiply = next((link.to_node for link in image.links
                         if link.to_node.get(ROLE) == 'multiply'), None)
        if multiply is None:
            multiply = nodes.new('ShaderNodeMix')
            multiply[ROLE] = 'multiply'
            multiply.name = multiply.label = 'Source - Shadows on lightmaps'
            multiply.data_type = 'RGBA'
            multiply.blend_type = 'MULTIPLY'
            multiply.clamp_result = False
            multiply.location = (render.location.x + 260, render.location.y)
            mask = nodes.new('ShaderNodeMath')
            mask[ROLE] = 'factor'
            mask.name = mask.label = 'Source - Lightmapped surfaces only'
            mask.operation = 'MULTIPLY'
            mask.location = (render.location.x + 40, render.location.y - 260)
            links.new(render.outputs[AOV], mask.inputs[0])
            driver = mask.inputs[1].driver_add('default_value').driver
            driver.type = 'AVERAGE'
            variable = driver.variables.new()
            variable.name = 'shadows_enabled'
            variable.type = 'SINGLE_PROP'
            target = variable.targets[0]
            target.id_type, target.id = 'SCENE', scene
            target.data_path = '["' + ACTIVE + '"]'
            links.new(mask.outputs[0], multiply.inputs[0])
            links.new(image, multiply.inputs[6])
            links.new(shadow_limit.outputs['Vector'], multiply.inputs[7])
        for socket in destinations:
            links.new(multiply.outputs[2], socket)
    scene.render.use_compositing = True


def setup_dynamic_shadows(context):
    """Build one persistent shadow layer per scene; repeated imports reuse it."""
    scene = context.scene
    receivers = [obj for obj in scene.objects if _receiver(obj)]
    if not any(slot.material and slot.material.node_tree
               and slot.material.node_tree.nodes.get('Use lightmap preview')
               for obj in receivers for slot in obj.material_slots):
        return 0
    base = next((layer for layer in scene.view_layers
                 if layer.name == scene.get('sbsp_shadow_base_layer')), context.view_layer)
    catchers = _owned_collection(scene, 'catchers', 'Source BSP - Shadow Catchers')
    existing = {obj.get(SOURCE): obj for obj in catchers.objects}
    materials = {slot.material.get(SOURCE): slot.material
                 for obj in catchers.objects for slot in obj.material_slots
                 if slot.material and slot.material.get(SOURCE)}
    for source in receivers:
        for slot in source.material_slots:
            _receiver_aov(slot.material)
        _isolate_receiver(scene, source)
        if source not in existing:
            _proxy(source, catchers, materials)
    shadow = next((layer for layer in scene.view_layers
                   if layer.name == scene.get('sbsp_shadow_layer')), None)
    if shadow is None:
        shadow = scene.view_layers.new('Source BSP Shadows')
    shadow.cycles.use_pass_shadow_catcher = True
    scene['sbsp_shadow_base_layer'] = base.name
    scene['sbsp_shadow_layer'] = shadow.name
    scene['sbsp_shadow_setup_version'] = VERSION
    scene.render.engine = 'CYCLES'
    _sync_layers(scene, base, shadow, catchers)
    _compositor(scene, base, shadow)
    update_dynamic_shadows(scene)
    return len(receivers)


def update_dynamic_shadows(scene, _context=None):
    if not scene.get('sbsp_shadow_setup_version'):
        return
    shadow = scene.view_layers.get(scene.get('sbsp_shadow_layer', ''))
    base = scene.view_layers.get(scene.get('sbsp_shadow_base_layer', ''))
    catchers = next((c for c in scene.collection.children if c.get(ROLE) == 'catchers'), None)
    active = bool(scene.sbsp_dynamic_shadows and scene.sbsp_lighting_preview == 'GAME'
                  and scene.render.engine == 'CYCLES' and shadow and base and catchers)
    scene[ACTIVE] = active
    if shadow is not None:
        shadow.use = active
    if catchers is not None and base is not None and shadow is not None:
        _sync_layers(scene, base, shadow, catchers)
        visible = _render_objects(base.layer_collection)
        for proxy in catchers.objects:
            source = proxy.get(SOURCE)
            proxy.hide_render = source is None or source.hide_render or source not in visible
            if source is not None:
                for slot in source.material_slots:
                    _receiver_aov(slot.material)
    if scene.compositing_node_group:
        scene.compositing_node_group.update_tag()


@persistent
def _prepare_render(scene, _depsgraph=None):
    update_dynamic_shadows(scene)


@persistent
def _load(_unused=None):
    for scene in bpy.data.scenes:
        update_dynamic_shadows(scene)


_prepare_render.sbsp_dynamic_shadow_handler = True
_load.sbsp_dynamic_shadow_handler = True


def register():
    bpy.types.Scene.sbsp_dynamic_shadows = bpy.props.BoolProperty(
        name='Shadows on lightmaps', default=True,
        description='Composite shadows from added models over game lightmaps in Cycles renders',
        update=update_dynamic_shadows)
    for handlers, callback in ((bpy.app.handlers.render_pre, _prepare_render),
                               (bpy.app.handlers.load_post, _load)):
        for handler in tuple(handlers):
            if getattr(handler, 'sbsp_dynamic_shadow_handler', False):
                handlers.remove(handler)
        handlers.append(callback)


def unregister():
    for handlers in (bpy.app.handlers.render_pre, bpy.app.handlers.load_post):
        for handler in tuple(handlers):
            if getattr(handler, 'sbsp_dynamic_shadow_handler', False):
                handlers.remove(handler)
    del bpy.types.Scene.sbsp_dynamic_shadows
