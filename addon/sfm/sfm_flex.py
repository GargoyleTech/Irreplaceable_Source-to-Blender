"""Read Source MDL vertex flexes and evaluate the studio flex rules."""
from collections import defaultdict
from dataclasses import dataclass
import re
import json

import numpy as np

from ..models.mdl_mesh import _Reader


@dataclass
class FlexModel:
    controllers: list
    rules: list
    descriptor_count: int
    shapes: dict

    def program(self, controls):
        program = FlexDrivers()
        inputs = []
        for index, (name, minimum, maximum) in enumerate(self.controllers):
            if name not in controls:
                inputs.append('0')
                continue
            variable = f'c{index}'
            program.paths[variable] = f'Face: {name}'
            if minimum == maximum or (minimum, maximum) == (0, 1):
                inputs.append(variable)
            else:
                inputs.append(f'({minimum:.9g}+{maximum - minimum:.9g}*{variable})')

        def normalized(index, low=0, high=1):
            if index < 0:
                return '0'
            _, minimum, maximum = self.controllers[index]
            if maximum == minimum:
                return str(low)
            fraction = program.compose(f'min(1,max(0,({{}}-({minimum:.9g}))/({maximum - minimum:.9g})))',
                                       inputs[index])
            return program.compose(f'({low}+{high - low}*{{}})', fraction) if (low, high) != (0, 1) else fraction

        outputs = ['0'] * self.descriptor_count
        binary = {4: '({}+{})', 5: '({}-{})', 6: '({}*{})',
                  7: '({0}/{1} if {1}>.0001 else 0)', 13: 'max({},{})', 14: 'min({},{})'}
        for descriptor, operations in self.rules:
            stack = []
            for op, operand in operations:
                if op == 1:
                    stack.append(operand)
                elif op in (2, 3):
                    stack.append((inputs if op == 2 else outputs)[operand])
                elif op in binary:
                    right, left = stack.pop(), stack.pop()
                    stack.append(program.compose(binary[op], left, right))
                elif op == 8:
                    stack[-1] = program.compose('(-({}))', stack[-1])
                elif op in (15, 16):
                    sign = '-' if op == 15 else ''
                    stack.append(program.compose(f'min(1,max(0,{sign}({{}})))', inputs[operand]))
                elif op == 17:
                    control = inputs[int(stack.pop())]
                    limits = stack[-4:]
                    del stack[-4:]
                    stack.append(program.compose('({}*{})', program.ramp(control, limits), inputs[operand]))
                elif op in (18, 19):
                    value = '1'
                    for _ in range(operand):
                        value = program.compose('({}*{})', value, stack.pop())
                    if op == 18:
                        stack.append(value)
                    else:
                        stack[-1] = program.compose('({}*(1-{}))', stack[-1], value)
                elif op in (20, 21):
                    close = normalized(int(stack.pop()))
                    stack.pop()  # The SDK reads blink but does not use it here.
                    eye = normalized(int(stack.pop()), -1, 1)
                    vertical = normalized(operand)
                    template = '((1-max({},0))*(1-{})*{})' if op == 20 else '((1+min({},0))*{}*{})'
                    stack.append(program.compose(template, eye, vertical, close))
                else:
                    raise ValueError(f'Unknown studio flex opcode {op}')
            outputs[descriptor] = str(stack[0])
        program.outputs = outputs
        return program


_VARIABLES = re.compile(r'\b[cv]\d+\b')


def id_property_path(name):
    return '[' + json.dumps(name, ensure_ascii=False) + ']'


class FlexDrivers:
    """Compile studio rules to Blender's native, saveable driver expressions."""
    def __init__(self):
        self.paths = {}
        self.helpers = {}
        self.cached_helpers = {}
        self.outputs = []
        self.installed = set()

    def compose(self, template, *args):
        args = list(args)
        expression = template.format(*args)
        # Blender stores up to 255 characters per driver expression.
        while len(expression) > 240:
            index = max(range(len(args)), key=lambda i: len(str(args[i])))
            part = str(args[index])
            if len(part) < 6:
                raise ValueError('Studio flex formula exceeds Blender driver limits')
            variable = self.cached_helpers.get(part)
            if variable is None:
                variable = f'v{len(self.helpers)}'
                self.helpers[variable] = part
                self.paths[variable] = f'sfm_flex_calc_{len(self.helpers) - 1}'
                self.cached_helpers[part] = variable
            args[index] = variable
            expression = template.format(*args)
        return expression

    def ramp(self, value, limits):
        start, full, hold, end = limits
        rising = f'({{0}}-({start:.9g}))/({full-start:.9g})' if full > start else '1'
        falling = f'(({end:.9g})-{{0}})/({end-hold:.9g})' if end > hold else '1'
        if full == start or end == hold:
            return self.compose(f'(min(1,{rising},{falling}) if ({start:.9g})<{{0}}<({end:.9g}) else 0)', value)
        return self.compose(f'max(0,min(1,{rising},{falling}))', value)

    def add_driver(self, control_owner, destination, path, expression):
        driver = destination.driver_add(path).driver
        driver.type = 'SCRIPTED'
        for name in sorted(set(_VARIABLES.findall(expression))):
            target_path = id_property_path(self.paths[name])
            if name in self.helpers and name not in self.installed:
                self.installed.add(name)
                control_owner[self.paths[name]] = 0.0
                self.add_driver(control_owner, control_owner, target_path, self.helpers[name])
            variable = driver.variables.new()
            variable.name = name
            variable.type = 'SINGLE_PROP'
            variable.targets[0].id = control_owner
            variable.targets[0].data_path = target_path
        driver.expression = expression


def read_flex(data):
    mdl = _Reader(data, 'MDL flex')
    count, desc_offset, nctrl, controller_offset, nrule, rule_offset = mdl.unpack('<6i', 260)
    if not count or not nrule:
        return None
    names = [mdl.string(offset + mdl.unpack('<i', offset)[0])
             for offset in mdl.table(desc_offset, count, 4)]
    controllers = []
    for offset in mdl.table(controller_offset, nctrl, 20):
        _, name, _, lo, hi = mdl.unpack('<iiiff', offset)
        controllers.append((mdl.string(offset + name).casefold(), lo, hi))
    rules = []
    for offset in mdl.table(rule_offset, nrule, 12):
        descriptor, nops, ops_offset = mdl.unpack('<3i', offset)
        operations = []
        for op_offset in mdl.table(offset + ops_offset, nops, 8):
            op, operand = mdl.unpack('<2i', op_offset)
            if op == 1:
                operand, = mdl.unpack('<f', op_offset + 4)
            operations.append((op, operand))
        rules.append((descriptor, operations))

    body_count, body_offset = mdl.unpack('<2i', 232)
    shapes = {}
    for body_index, body in enumerate(mdl.table(body_offset, body_count, 16)):
        _, nmodels, _, model_offset = mdl.unpack('<4i', body)
        for model_index, model in enumerate(mdl.table(body + model_offset, nmodels, 148)):
            nmeshes, mesh_offset = mdl.unpack('<2i', model + 72)
            groups = defaultdict(dict)
            for mesh in mdl.table(model + mesh_offset, nmeshes, 116):
                _, vertex_offset, nflex, flex_offset = mdl.unpack('<4i', mesh + 8)
                for flex in mdl.table(mesh + flex_offset, nflex, 60):
                    desc, *limits, nverts, verts_offset, pair = mdl.unpack('<i4f3i', flex)
                    limits = tuple(limits)
                    mode, = mdl.unpack('<B', flex + 32)
                    # StudioMDL writes half floats on disk. The engine's MDL
                    # cache converts them to fixed point after loading.
                    for vert in mdl.table(flex + verts_offset, nverts, 18 if mode == 1 else 16):
                        index, _, side, x, y, z = mdl.unpack('<HBB3e', vert)
                        for descriptor, weight in ((desc, 1 - side / 255 if pair else 1), (pair, side / 255 if pair else 0)):
                            if weight and (x or y or z):
                                deltas = groups[(descriptor, limits)]
                                key = index + vertex_offset
                                current = deltas.get(key, (0.0, 0.0, 0.0))
                                deltas[key] = tuple(a + b * weight for a, b in zip(current, (x, y, z)))
            if groups:
                shapes[(body_index, model_index)] = [(desc, names[desc], limits, deltas)
                                                      for (desc, limits), deltas in groups.items()]
    return FlexModel(controllers, rules, count, shapes)


def import_flex(flex, meshes, record, owner, controls, tracks, curves):
    """Animate source flex controllers and evaluate MDL shape weights at playback."""
    program = flex.program(controls)
    for name in set(program.paths.values()):
        control = name.removeprefix('Face: ')
        if control not in controls:
            continue
        track = tracks.get(control)
        default = track.default if track and track.default is not None else controls[control]
        owner[name] = track.keys[0][1] if track and track.keys else default
        owner.id_properties_ui(name).update(min=0.0, max=1.0, soft_min=0.0, soft_max=1.0,
                                            default=default, description='SFM facial controller')
        if track and track.keys:
            curves.add(owner, id_property_path(name), track.keys, group='Facial Controls', track=track)

    created = {}
    for mesh in meshes:
        plan = mesh.get('sfm_plan_index')
        if plan is None or not record.get('source_vertices'):
            continue
        body, variant, _ = record['plans'][plan]
        groups = flex.shapes.get((body, variant))
        if not groups:
            continue
        if plan in created:
            mesh.data = created[plan]
            continue
        source_vertices = record['source_vertices'][plan]
        mesh.data = created[plan] = mesh.data.copy()
        basis = mesh.shape_key_add(name='Basis', from_mix=False)
        positions = np.empty(len(source_vertices) * 3, dtype=np.float32)
        basis.data.foreach_get('co', positions)
        positions = positions.reshape(-1, 3)
        indices = defaultdict(list)
        for index, source in enumerate(source_vertices):
            indices[source].append(index)
        for descriptor, name, limits, deltas in groups:
            vertex_indices, offsets = [], []
            for source, delta in deltas.items():
                for index in indices.get(source, ()):
                    vertex_indices.append(index)
                    offsets.append(delta)
            if not vertex_indices:
                continue
            coordinates = positions.copy()
            coordinates[vertex_indices] += offsets
            key = mesh.shape_key_add(name=name, from_mix=False)
            key.data.foreach_set('co', coordinates.ravel())
            expression = program.ramp(program.outputs[descriptor], limits)
            program.add_driver(owner, key, 'value', expression)
