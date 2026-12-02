"""Ordered VMT proxy parsing and validation, without Blender or game assets."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'addon'))
from _support import ROOT as _ADDON_ROOT
from sbsp_unit.assets.texture_data import parse_keyvalues, read_vmt
from sbsp_unit.materials.texture_proxies import (proxy_entries, scroll_settings, transform_proxies,
                             has_transform_proxy, Arithmetic, LinearRamp, Sine, TextureTransform)


VMT = '''UnlitTwoTexture {
    $basetexture models/props_nucleus/mp_energy
    $texture2 models/props_nucleus/mp_energy_2
    Proxies {
        TextureScroll { texturescrollvar $basetexturetransform texturescrollrate 2 texturescrollangle 5 }
        TextureScroll { texturescrollvar $texture2transform texturescrollrate 1.8 texturescrollangle 0 }
        TextureScroll { texturescrollvar $ignored } [$X360]
    }
}'''

VORTEX = '''UnlitGeneric {
    $basetexture models/props_lakeside_event/vortex_lakeside
    $additive 1
    $angle 0
    $translate "[0 0]"
    $center "[0.5 0.5]"
    Proxies {
        LinearRamp { rate -4 initialValue 0 resultVar $angle }
        TextureTransform {
            translateVar $translate rotateVar $angle centerVar $center
            resultVar $basetexturetransform
        }
    }
}'''


class TextureProxyTests(unittest.TestCase):
    def test_arithmetic_proxies_feed_transform(self):
        _, values = parse_keyvalues('''UnlitGeneric {
            $shift "[1 2]"
            Proxies {
                Sine { resultvar $wave }
                Multiply { srcvar1 $wave srcvar2 2 resultvar $amount }
                Add { srcvar1 $shift srcvar2 $amount resultvar $offset }
                TextureTransform { translatevar $offset resultvar $basetexturetransform }
            }
        }''')
        transforms, warnings = transform_proxies(values)
        wave = Sine('$wave', 1, 0, 1, 0)
        amount = Arithmetic('multiply', wave, 2)
        self.assertEqual(warnings, [])
        self.assertEqual(transforms['$basetexturetransform'][1].translate,
                         (Arithmetic('add', 1, amount), Arithmetic('add', 2, amount)))

    def test_duplicate_proxies_keep_order_through_json(self):
        shader, values = parse_keyvalues(VMT)
        self.assertEqual(shader, 'unlittwotexture')
        self.assertEqual(len(values['proxies']), 2)
        entries = list(proxy_entries(json.loads(json.dumps(values))))
        self.assertEqual([name for name, _ in entries], ['texturescroll', 'texturescroll'])
        settings = [scroll_settings(value) for _, value in entries]
        self.assertEqual([value[0] for value in settings], ['$basetexturetransform', '$texture2transform'])
        self.assertEqual([value[1] for value in settings], [2, 1.8])
        self.assertEqual([value[3] for value in settings], [1, 1])

    def test_patch_keeps_both_inherited_proxies(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'base.vmt').write_text(VMT)
            (root / 'patch.vmt').write_text('Patch { include base insert { $nocull 1 } }')
            _, values = read_vmt(root / 'patch.vmt', root)
            self.assertEqual(len(list(proxy_entries(values))), 2)
            self.assertEqual(values['$nocull'], '1')

    def test_water_sines_and_component_assignments_drive_uv_translation(self):
        _, values = parse_keyvalues('''Water {
            $temp "[0 0]" $curr 0 $curr2 0
            Proxies {
                Sine { sineperiod 24 sinemin -0.5 sinemax 0.5 resultvar $curr }
                Sine { sineperiod 16 sinemin 0.5 sinemax -0.5 resultvar $curr2 }
                Equals { srcvar1 $curr2 resultvar "$temp[0]" }
                Equals { srcvar1 $curr resultvar "$temp[1]" }
                TextureTransform { translatevar $temp resultvar $bumptransform }
            }
        }''')
        transforms, warnings = transform_proxies(values)
        self.assertEqual(warnings, [])
        self.assertEqual(transforms['$bumptransform'][1].translate,
                         (Sine('$curr2', 16, .5, -.5, 0), Sine('$curr', 24, -.5, .5, 0)))

    def test_empty_patch_proxy_block_preserves_included_proxies(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'base.vmt').write_text(VMT)
            (root / 'patch.vmt').write_text('Patch { include base replace { Proxies { } } }')
            _, values = read_vmt(root / 'patch.vmt', root)
            self.assertEqual(len(list(proxy_entries(values))), 2)

    def test_legacy_proxy_dictionary_and_malformed_inputs(self):
        legacy = {'proxies': {'TextureScroll': {'texturescrollvar': '$BaseTextureTransform'}}}
        entries = list(proxy_entries(legacy))
        self.assertEqual(entries[0][0], 'texturescroll')
        self.assertEqual(scroll_settings(entries[0][1]), ('$basetexturetransform', 1, 0, 1))
        for proxy in ({}, {'texturescrollvar': '$x', 'texturescrollrate': '$speed'},
                      {'texturescrollvar': '$x', 'texturescrollangle': 'nan'},
                      {'texturescrollvar': '$x', 'texturescale': 'inf'}):
            with self.subTest(proxy=proxy), self.assertRaises(ValueError):
                scroll_settings(proxy)
        for malformed in (None, 5, 'TextureScroll', [None, ['bad'], ['name', 1]]):
            self.assertEqual(list(proxy_entries({'proxies': malformed})), [])

    def test_vortex_chain_preserves_two_component_vectors(self):
        _, values = parse_keyvalues(VORTEX)
        transforms, warnings = transform_proxies(json.loads(json.dumps(values)))
        self.assertEqual(warnings, [])
        name, transform = transforms['$basetexturetransform']
        self.assertEqual(name, 'texturetransform')
        self.assertEqual(transform, TextureTransform((0.5, 0.5), (1, 1),
                                                    LinearRamp('$angle', -4, 0), (0, 0)))
        self.assertTrue(has_transform_proxy(values, '$BaseTextureTransform'))

    def test_transform_defaults_and_explicit_scale(self):
        transforms, warnings = transform_proxies({'proxies': [
            ('texturetransform', {'resultvar': '$basetexturetransform'})]})
        self.assertEqual(warnings, [])
        self.assertEqual(transforms['$basetexturetransform'][1],
                         TextureTransform((0.5, 0.5), (1, 1), 0, (0, 0)))
        values = {'$pivot': '[0.2 0.7]', '$scale': '[2 3]', '$shift': '[-0.1 0.25]',
                  '$angle': '45', 'proxies': [('texturetransform', {
                      'resultvar': '$basetexturetransform', 'centervar': '$pivot',
                      'scalevar': '$scale', 'translatevar': '$shift', 'rotatevar': '$angle'})]}
        transforms, warnings = transform_proxies(values)
        self.assertEqual(warnings, [])
        self.assertEqual(transforms['$basetexturetransform'][1],
                         TextureTransform((0.2, 0.7), (2, 3), 45, (-0.1, 0.25)))

    def test_ordered_matrix_snapshots_and_mixed_writers(self):
        _, values = parse_keyvalues(VORTEX)
        entries = values['proxies']
        entries.extend([
            ('linearramp', {'rate': '9', 'initialvalue': '30', 'resultvar': '$angle'}),
            ('texturetransform', {'rotatevar': '$angle', 'resultvar': '$texture2transform'})])
        transforms, warnings = transform_proxies(values)
        self.assertEqual(warnings, [])
        self.assertEqual(transforms['$basetexturetransform'][1].rotate, LinearRamp('$angle', -4, 0))
        self.assertEqual(transforms['$texture2transform'][1].rotate, LinearRamp('$angle', 9, 30))
        scroll = ('texturescroll', {'texturescrollvar': '$basetexturetransform'})
        entries.append(scroll)
        self.assertEqual(transform_proxies(values)[0]['$basetexturetransform'][0], 'texturescroll')
        entries.pop(); entries.insert(0, scroll)
        self.assertEqual(transform_proxies(values)[0]['$basetexturetransform'][0], 'texturetransform')

    def test_ramp_can_reference_constants_and_preceding_ramps(self):
        _, values = parse_keyvalues(VORTEX)
        values['$speed'] = '-2'
        values['proxies'].insert(0, ('linearramp', {
            'rate': '$speed', 'initialvalue': '10', 'resultvar': '$initial'}))
        values['proxies'][1][1]['initialvalue'] = '$initial'
        transforms, warnings = transform_proxies(values)
        self.assertEqual(warnings, [])
        self.assertEqual(transforms['$basetexturetransform'][1].rotate,
                         LinearRamp('$angle', -4, LinearRamp('$initial', -2, 10)))

    def test_unsupported_inputs_are_reported_without_crashing(self):
        _, values = parse_keyvalues(VORTEX)
        values['$center'] = '[nan 0.5]'
        self.assertTrue(transform_proxies(values)[1])
        _, values = parse_keyvalues(VORTEX)
        values['proxies'].reverse()
        self.assertTrue(any('before its writer' in warning for warning in transform_proxies(values)[1]))
        transforms, warnings = transform_proxies({'proxies': [
            ('linearramp', {'rate': 1, 'resultvar': '$alpha'})]})
        self.assertFalse(transforms)
        self.assertTrue(any('$alpha' in warning for warning in warnings))
        for settings in ({'rotatevar': '$missing'}, {'rotatevar': '45'},
                         {'resultvar': '$angle[0]'}, {'scalevar': '$missing'}):
            values = {'proxies': [('texturetransform', {'resultvar': '$basetexturetransform', **settings})]}
            with self.subTest(settings=settings):
                self.assertTrue(transform_proxies(values)[1])


if __name__ == '__main__':
    unittest.main()
