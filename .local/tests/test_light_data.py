"""Source SDK light bytes and independently calculated response expectations."""
from pathlib import Path
import math
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'addon'))
from _support import ROOT as _ADDON_ROOT
from sbsp_unit.lighting import light_data as lights
from sbsp_unit.bsp import bsp_lightmap_io as storage
from test_bsp_lightmap_io import fixture


def worldlight(kind=1, version=0, origin=(1, 2, 3), intensity=(2, 1, 0.5),
               direction=(0, 0, -1), style=0):
    vectors = (*origin, *intensity, *direction)
    if version:
        vectors += (4, 5, 6)
    return struct.pack('<' + ('12f' if version else '9f') + '3i7f3i',
                       *vectors, -1, kind, style, 0.9, 0.7, 2, 0, 0, 0, 1, 1, 7, -1)


def document(entities=b'', world=b'', version=0, hdr=False, compressed=False):
    data = bytearray(fixture(hdr=hdr, compressed=compressed))
    for index, payload, lump_version in ((0, entities, 0), (54 if hdr else 15, world, version)):
        encoded = storage.compress_lump(payload) if compressed and payload else payload
        struct.pack_into('<iiiI', data, 8 + 16 * index, len(data), len(encoded), lump_version,
                         len(payload) if compressed and payload else 0)
        data.extend(encoded)
    return storage.parse_document(data)


class CubemapTests(unittest.TestCase):
    def test_compiled_cubemap_samples_include_stripped_entity_positions(self):
        blob = struct.pack('<3iB3x', 7840, -5888, 96, 0) + struct.pack('<3iB3x', -5, 12, -64, 6)
        samples = lights.parse_cubemap_samples(blob)
        self.assertEqual([(s.origin, s.size, s.index, s.source) for s in samples], [
            ((7840, -5888, 96), 0, 0, 'compiled'), ((-5, 12, -64), 6, 1, 'compiled')])
        with self.assertRaises(ValueError):
            lights.parse_cubemap_samples(blob[:-1])

    def test_cubemap_entity_fallback_keeps_authored_position(self):
        samples = lights.cubemap_samples_from_entities([
            {'classname': 'worldspawn'},
            {'classname': 'env_cubemap', 'origin': '1.5 -2 3', 'cubemapsize': '6'},
            {'classname': 'env_cubemap', 'origin': 'bad'},
        ])
        self.assertEqual([(s.origin, s.size, s.index, s.source) for s in samples],
                         [((1.5, -2.0, 3.0), 6, 1, 'entity')])


class EntityTests(unittest.TestCase):
    def test_runtime_projected_lights_are_separate_and_keep_source_settings(self):
        entities = lights.entities_from_blob(
            b'{"classname" "light_spot" "_light" "255 255 255 1"}'
            b'{"classname" "env_projectedtexture" "targetname" "light_shadowed_01" '
            b'"origin" "8388.02 -5756.23 207.59" "angles" "12.3028 179.246 -1.13035" '
            b'"lightfov" "80" "nearz" "16" "farz" "1200" "enableshadows" "1" '
            b'"spawnflags" "3" "lightcolor" "123 156 181 100" '
            b'"texturename" "effects/flashlight002"}')
        projected = lights.parse_projected_lights(entities)
        self.assertEqual(len(lights.parse_entity_lights(entities)), 1)
        self.assertEqual(len(projected), 1)
        light = projected[0]
        self.assertEqual((light.entity_index, light.name, light.fov, light.near, light.far),
                         (1, 'light_shadowed_01', 80, 16, 1200))
        self.assertTrue(light.enabled and light.shadows)
        self.assertEqual(light.texture, 'effects/flashlight002')
        self.assertAlmostEqual(light.intensity[0], (123 / 255) ** 2.2 * 100 / 255)
        self.assertAlmostEqual(lights.projector_response(256, 1200), 100 / 256)
        self.assertAlmostEqual(lights.projector_response(960, 1200), 100 / 960 * 0.5)
        self.assertEqual(lights.projector_response(1200, 1200), 0)

    def test_projector_defaults_disabled_and_color_brightness(self):
        projectors = lights.parse_projected_lights([
            {'classname': 'env_projectedtexture'},
            {'classname': 'env_projectedtexture', 'spawnflags': '0', 'lightcolor': '255 128 0 0',
             'brightnessscale': '2'},
        ])
        self.assertTrue(projectors[0].enabled)
        self.assertFalse(projectors[1].enabled)
        self.assertEqual(projectors[1].intensity[0], 2.0)
        self.assertAlmostEqual(projectors[1].intensity[1], 2 * (128 / 255) ** 2.2)

    def test_inline_entities_comments_and_quoted_braces(self):
        result = lights.entities_from_blob(b'// header\n{"ClassName" "light" "targetname" "{a}//b"}\n{}\0')
        self.assertEqual(result, [{'classname': 'light', 'targetname': '{a}//b'}, {}])

    def test_unbalanced_entity_rejected(self):
        for blob in (b'{ "a" }', b'{ "a" "b"', b'{{}}'):
            with self.subTest(blob=blob), self.assertRaises(ValueError):
                lights.entities_from_blob(blob)

    def test_source_gamma_brightness_and_legacy_forms(self):
        color = lights.light_for_string('255 128 0 510')
        self.assertAlmostEqual(color[0], 2)
        self.assertAlmostEqual(color[1], (128 / 255) ** 2.2 * 2)
        self.assertEqual(color[2], 0)
        self.assertEqual(lights.light_for_string('255'), (1, 1, 1))
        self.assertEqual(lights.light_for_string('255 0 0'), (1, 0, 0))
        self.assertEqual(lights.light_for_string('0 0 0 0'), (0, 0, 0))
        for text in ('-1 -1 -1 1', '', '1 2', 'nan 1 1', 'inf'):
            self.assertIsNone(lights.light_for_string(text))

    def test_hdr_negative_sentinel_falls_back_and_scales(self):
        entity = {'_light': '255 0 0 255', '_lighthdr': '-1 -1 -1 1', '_lightscalehdr': '3'}
        self.assertEqual(lights.entity_intensity(entity, True), (3, 0, 0))
        self.assertEqual(lights.entity_intensity(entity, False), (1, 0, 0))
        entity['_lighthdr'] = '0 255 0 510'
        self.assertEqual(lights.entity_intensity(entity, True), (0, 6, 0))
        self.assertEqual(lights.light_for_string('255 0 0 255 0 0 255 510', True), (0, 0, 2))

    def test_angle_pitch_and_target_direction(self):
        direction = lights.light_direction({'angles': '-30 90 0'}, {})
        for actual, expected in zip(direction, (0, math.sqrt(3) / 2, -0.5)):
            self.assertAlmostEqual(actual, expected)
        self.assertEqual(lights.light_direction({'origin': '1 2 3', 'target': 'aim'},
                                              {'aim': {'origin': '1 2 13'}}), (0, 0, 1))

    def test_legacy_attenuation_normalized_at_100_source_units(self):
        for coefficients in ({'_constant_attn': '1'}, {'_linear_attn': '1'},
                             {'_quadratic_attn': '1'},
                             {'_constant_attn': '2', '_linear_attn': '3', '_quadratic_attn': '4'}, {}):
            light = lights.parse_entity_lights([dict(classname='light', _light='255 255 255 255', **coefficients)])[0]
            self.assertAlmostEqual(light.intensity[0] * lights.distance_response(light, 100), 1)

    def test_sub_epsilon_coefficients_default_to_constant(self):
        light = lights.SourceLight('POINT')
        lights.set_entity_falloff(light, {'_constant_attn': '-1', '_linear_attn': '0.0001'})
        self.assertEqual((light.constant, light.linear, light.quadratic), (1, 0, 0))

    def test_distance_fit_and_hard_fade(self):
        light = lights.SourceLight('POINT')
        lights.set_entity_falloff(light, {'_fifty_percent_distance': '100', '_zero_percent_distance': '200', '_hardfalloff': '1'})
        self.assertAlmostEqual(lights.distance_response(light, 100), 0.5)
        self.assertEqual((light.fade_start, light.fade_end), (175, 200))
        self.assertGreater(lights.distance_response(light, 175), 0)
        self.assertEqual(lights.distance_response(light, 200), 0)
        c, l, q, d0 = lights.fitted_attenuation(100, 50)
        self.assertEqual(d0, 200)
        self.assertAlmostEqual(1 / (c + 100 * l + 10000 * q), 0.5)

    def test_slow_fitted_curve_caps_and_fades(self):
        light = lights.SourceLight('POINT')
        lights.set_entity_falloff(light, {'_fifty_percent_distance': '100', '_zero_percent_distance': '100000'})
        self.assertLess(light.quadratic, 0)
        self.assertGreater(light.cap_distance, 0)
        self.assertAlmostEqual(lights.distance_response(light, 100), 0.5)
        self.assertEqual(lights.distance_response(light, light.fade_end), 0)

    def test_negative_distance_fit_retains_compiler_failure_coefficients(self):
        # Lakeside's -1/0 distances make the SDK solver fail before changing
        # its initial (a=0, b=1, c=0), then normalize b to -2.
        light = lights.parse_entity_lights([dict(
            classname='light', _light='255 255 255 255',
            _fifty_percent_distance='-1', _zero_percent_distance='0',
            _constant_attn='3000', _quadratic_attn='1')])[0]
        self.assertEqual((light.constant, light.linear, light.quadratic), (0, -2, 0))
        self.assertEqual(light.intensity, (1, 1, 1))
        self.assertEqual(lights.distance_response(light, 100), -0.005)

    def test_spot_defaults_half_angles_and_omni_sentinel(self):
        default = lights.parse_entity_lights([{'classname': 'light_spot'}])[0]
        self.assertAlmostEqual(default.inner_cos, math.cos(math.radians(10)))
        self.assertEqual(default.inner_cos, default.outer_cos)
        omni = lights.parse_entity_lights([{'classname': 'light_spot', '_inner_cone': '180', '_cone': '180'}])[0]
        self.assertEqual(omni.kind, 'POINT')

    def test_only_first_environment_and_separate_hdr_ambient(self):
        entity = dict(classname='light_environment', _light='255 255 255 255',
                      _ambient='255 0 0 255', _ambienthdr='0 255 0 255', _ambientscalehdr='2')
        parsed = lights.parse_entity_lights([entity, entity], hdr=True)
        self.assertEqual([light.kind for light in parsed], ['SUN', 'AMBIENT'])
        self.assertEqual(parsed[1].intensity, (0, 2, 0))


class CompiledTests(unittest.TestCase):
    def test_sdk_and_sfm_record_layouts(self):
        for version in (0, 1):
            parsed, warnings = lights.parse_worldlights(worldlight(version=version), version)
            self.assertEqual(warnings, [])
            light = parsed[0]
            self.assertEqual((light.origin, light.intensity, light.kind), ((1, 2, 3), (2, 1, 0.5), 'POINT'))
            self.assertEqual((light.flags, light.texinfo, light.owner), (1, 7, -1))
            self.assertEqual(light.shadow_offset, (4, 5, 6) if version else (0, 0, 0))

    def test_invalid_records_fail_before_scene_mutation(self):
        for blob, version in ((b'x', 0), (worldlight(), 3), (worldlight(intensity=(float('nan'), 1, 1)), 0)):
            with self.subTest(version=version), self.assertRaises(ValueError):
                lights.parse_worldlights(blob, version)

    def test_unknown_emit_type_is_reported(self):
        parsed, warnings = lights.parse_worldlights(worldlight(kind=4))
        self.assertEqual(parsed, [])
        self.assertIn('unsupported emit type 4', warnings[0])

    def test_compressed_lumps_and_compiled_intensity_not_scaled_twice(self):
        entity = b'{"classname" "light" "origin" "1 2 3" "_light" "255 255 255 255" "_quadratic_attn" "1" "targetname" "lamp"}'
        parsed, warnings = lights.lights_from_document(document(entity, worldlight(), version=0, compressed=True))
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].intensity, (2, 1, 0.5))
        self.assertEqual(parsed[0].name, 'lamp')
        self.assertEqual(parsed[0].entity_index, 0)
        self.assertEqual(warnings, [])

    def test_stripped_static_entities_still_import(self):
        parsed, warnings = lights.lights_from_document(document(b'{}', worldlight()))
        self.assertEqual((len(parsed), parsed[0].source), (1, 'worldlight'))
        self.assertIn('stripped', warnings[0])

    def test_hdr_does_not_fall_back_to_ldr_worldlights(self):
        entity = b'{"classname" "light" "_light" "255 0 0 255" "_lightHDR" "0 255 0 255"}'
        doc = document(entity, worldlight(), hdr=True)
        data = bytearray(doc.data)
        # Retain only an LDR worldlight table in an otherwise HDR BSP.
        data[8 + 15 * 16:8 + 16 * 16] = data[8 + 54 * 16:8 + 55 * 16]
        struct.pack_into('<iiiI', data, 8 + 54 * 16, 0, 0, 0, 0)
        parsed, _ = lights.lights_from_document(storage.parse_document(data))
        self.assertEqual(parsed[0].source, 'entity')
        self.assertEqual(parsed[0].intensity, (0, 1, 0))

    def test_colocated_spots_match_by_direction(self):
        entity = (b'{"classname" "light_spot" "origin" "1 2 3" "targetname" "down" "pitch" "-90"}'
                  b'{"classname" "light_spot" "origin" "1 2 3" "targetname" "right" "angle" "90"}')
        world = worldlight(kind=2, direction=(0, 1, 0)) + worldlight(kind=2)
        parsed, _ = lights.lights_from_document(document(entity, world))
        self.assertEqual([light.name for light in parsed], ['right', 'down'])

    def test_stripped_fitted_curve_reconstructs_safe_default_cap(self):
        record = bytearray(worldlight())
        struct.pack_into('<3f', record, 64, 10.0, 0.2, -0.01)
        parsed, _ = lights.lights_from_document(document(b'{}', record))
        self.assertAlmostEqual(parsed[0].cap_distance, 10.0, places=5)
        self.assertEqual(lights.distance_response(parsed[0], 1000), 0)


class ResponseTests(unittest.TestCase):
    def test_negative_falloff_is_not_converted_to_positive_brightness(self):
        light = lights.SourceLight('POINT', constant=0, linear=-2)
        for distance, expected in ((0.25, -0.5), (1, -0.5), (20, -0.025), (100, -0.005)):
            with self.subTest(distance=distance):
                self.assertAlmostEqual(lights.distance_response(light, distance), expected)

    def test_falloff_can_change_sign_and_zero_denominator_is_dark(self):
        light = lights.SourceLight('POINT', constant=2, linear=-1)
        self.assertEqual(lights.distance_response(light, 1), 1)
        self.assertEqual(lights.distance_response(light, 2), 0)
        self.assertEqual(lights.distance_response(light, 4), -0.5)
        self.assertEqual(lights.distance_response(lights.SourceLight('POINT', constant=0), 10), 0)

    def test_near_clamp_applies_to_points_but_not_surfaces(self):
        point = lights.SourceLight('POINT', constant=0, quadratic=1)
        surface = lights.SourceLight('SURFACE')
        self.assertEqual(lights.distance_response(point, 0.25), 1)
        self.assertEqual(lights.distance_response(surface, 0.25), 16)

    def test_quintic_midpoint_and_cutoff(self):
        light = lights.SourceLight('POINT', fade_start=10, fade_end=30)
        self.assertEqual(lights.distance_response(light, 20), 0.5)
        self.assertEqual(lights.distance_response(light, 31), 0)
        light.fade_end, light.radius = -1, 15
        self.assertEqual(lights.distance_response(light, 16), 0)

    def test_spot_cosine_times_fringe_and_zero_exponent(self):
        light = lights.SourceLight('SPOT', inner_cos=0.9, outer_cos=0.7, exponent=2)
        self.assertAlmostEqual(lights.angular_response(light, 0.8), 0.8 * 0.5 ** 2)
        self.assertEqual(lights.angular_response(light, 0.95), 0.95)
        self.assertEqual(lights.angular_response(light, 0.7), 0)
        light.exponent = 0
        self.assertAlmostEqual(lights.angular_response(light, 0.8), 0.4)


if __name__ == '__main__':
    unittest.main()
