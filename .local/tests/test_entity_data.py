"""TF2 entity initial visual state and malformed inputs."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'addon'))
from _support import ROOT as _ADDON_ROOT
from sbsp_unit.bsp.entity_data import POINT_CLASSES, integer, model_state, vector


class EntityTests(unittest.TestCase):
    def test_control_point_uses_initial_team_model_skin_and_body(self):
        entity = {'classname': 'team_control_point', 'point_default_owner': '3',
                  'team_model_3': 'models/test.mdl', 'team_model_0': 'models/neutral.mdl'}
        self.assertEqual(model_state(entity), ('models/test.mdl', 1, 3))
        entity['point_default_owner'] = '0'
        self.assertEqual(model_state(entity), ('models/neutral.mdl', 2, 0))
        entity['spawnflags'] = '2'
        self.assertEqual(model_state(entity)[0], '')

    def test_flag_pickups_and_brush_entities(self):
        self.assertEqual(model_state({'classname': 'item_teamflag', 'teamnum': '2'})[:2],
                         ('models/flag/briefcase.mdl', 0))
        self.assertEqual(model_state({'classname': 'item_healthkit_small'})[0],
                         'models/items/medkit_small.mdl')
        self.assertEqual(model_state({'classname': 'item_ammopack_large'})[0],
                         'models/items/ammopack_large.mdl')
        self.assertEqual(model_state({'classname': 'trigger_capture_area', 'model': '*7'})[0], '')
        self.assertIn('info_player_teamspawn', POINT_CLASSES)

    def test_invalid_numbers_do_not_break_import(self):
        self.assertEqual(integer({'teamnum': 'nan'}, 'teamnum', 3), 3)
        self.assertEqual(vector({'origin': 'nan 2 3'}, 'origin'), (0., 0., 0.))
        self.assertEqual(vector({'origin': '1 2 3'}, 'origin'), (1., 2., 3.))


if __name__ == '__main__':
    unittest.main()
