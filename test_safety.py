import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
import bambu2ff as b

NS = b.MODEL_NS[1:-1]
def model(width=10):
    return f'''<model xmlns="{NS}"><resources><object type="model" id="1"><mesh><vertices>
    <vertex x="0" y="0" z="0"/><vertex x="{width}" y="10" z="30"/>
    </vertices><triangles/></mesh></object><object id="2"><components><component objectid="1"/></components></object>
    </resources><build><item printable="1" objectid="2"/></build></model>'''

class Safety(unittest.TestCase):
    def test_inline_nested_and_reordered_attributes(self):
        xml = model()
        with zipfile.ZipFile(io.BytesIO(), 'w') as z:
            foot = b.object_footprints(z,xml)
        self.assertEqual(foot['2'],[0,0,0,10,10,30])
        out, moved, warnings = b.arrange_items(xml,foot,256,256)
        self.assertEqual(moved,1)
        self.assertIn('transform=',out)
        self.assertIn('<vertex x="10" y="10" z="30"/>',out)
    def test_z_rotation_contributes_to_xy_bounds(self):
        t = [1,0,0,0,0,1,0,-1,0,0,0,0]
        self.assertEqual(b._bbox_under(t,[0,0,0,10,10,30]),[0,-30,10,0])
    def test_missing_or_nonfitting_geometry_fails(self):
        with self.assertRaises(ValueError): b.arrange_items(model(),{},256,256)
        with self.assertRaises(ValueError): b.arrange_items(model(),{'2':[0,0,0,500,10,30]},256,256)
    def test_same_file_and_hardlink_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d)/'input.3mf'; src.write_bytes(b'original')
            dst = Path(d)/'alias.3mf'; os.link(src,dst)
            for out in [src,dst]:
                with self.assertRaises(ValueError): b.convert(src,out,None,'','')
            self.assertEqual(src.read_bytes(),b'original')
    def test_failed_conversion_preserves_existing_destination(self):
        with tempfile.TemporaryDirectory() as d:
            src,dst = Path(d)/'in.3mf',Path(d)/'out.3mf'
            with zipfile.ZipFile(src,'w') as z: z.writestr('Metadata/project_settings.config','{}')
            dst.write_bytes(b'keep me')
            def fail(z,cfg,tmp,*args):
                tmp.write_bytes(b'partial')
                raise ValueError('cannot arrange')
            with patch.object(b,'_convert_open',side_effect=fail):
                with self.assertRaises(ValueError): b.convert(src,dst,None,'','')
            self.assertEqual(dst.read_bytes(),b'keep me')
            self.assertEqual(len(list(Path(d).glob('.bambu2ff-*'))),0)
    def test_full_conversion_retains_primary_plate_and_validates_placement(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d)/'in.3mf', Path(d)/'out.3mf'
            with zipfile.ZipFile(src,'w') as z:
                z.writestr('Metadata/project_settings.config','{}')
                z.writestr('Metadata/model_settings.config','<config><plate></plate><plate></plate></config>')
                z.writestr('3D/3dmodel.model',model())
                z.writestr('Metadata/plate_1.json','{}')
                z.writestr('Metadata/plate_2.json','{}')
            lib=Mock()
            lib.flat.return_value={'nozzle_diameter':['0.4'], 'printable_area':['0x0','256x256']}
            with patch.object(b,'build_config',return_value={'nozzle_diameter':['0.4']}), patch.object(b,'slicer_app_tag',return_value='test'):
                b.convert(src,dst,lib,'test','test',False)
            with zipfile.ZipFile(dst) as z:
                self.assertIsNone(z.testzip())
                self.assertIn('Metadata/plate_1.json',z.namelist())
                self.assertNotIn('Metadata/plate_2.json',z.namelist())
                self.assertIn('transform=',z.read('3D/3dmodel.model').decode())

    def test_external_component(self):
        outer=f'<model xmlns="{NS}" xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06"><resources><object id="4"><components><component objectid="1" p:path="/3D/part.model"/></components></object></resources></model>'
        buffer=io.BytesIO()
        with zipfile.ZipFile(buffer,'w') as z: z.writestr('3D/part.model',model())
        with zipfile.ZipFile(buffer) as z: self.assertEqual(b.object_footprints(z,outer)['4'],[0,0,0,10,10,30])

class ProfileRegression(unittest.TestCase):
    def test_shared_parent_keeps_its_namespace_and_reads_nested_bases(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            profiles = {
                'Flashforge/filament/base.json': {'name':'base', 'filament_diameter':['2.85']},
                'Flashforge/filament/PLA.json': {'name':'PLA', 'inherits':'Generic PLA'},
                'OrcaFilamentLibrary/filament/Generic.json': {'name':'Generic PLA','inherits':'base'},
                'OrcaFilamentLibrary/filament/base/base.json': {'name':'base','filament_diameter':['1.75']},
            }
            for name, data in profiles.items():
                path=root/name; path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(json.dumps(data))
            lib=b.ProfileLibrary(root/'Flashforge')
            self.assertEqual(lib.flat('filament','PLA')['filament_diameter'],['1.75'])

    def test_plate_mapping_uses_automatic_policy(self):
        text='<config><plate><metadata key="filament_map_mode" value="Manual"/><metadata key="filament_maps" value="1 1 1 1"/></plate></config>'
        result, _, _ = b.rewrite_model_settings(text,4)
        self.assertIn('value="Auto For Flush"',result)
        self.assertIn('value="1 2 3 4"',result)

    def test_config_preserves_single_element_arrays_and_tower_choice(self):
        from unittest.mock import Mock
        lib=Mock()
        machine={'printer_model':'Flashforge Creator 5 Pro','printable_height':'300',
                 'nozzle_diameter':['0.4']*4, 'physical_extruder_map':['0']}
        lib.flat.side_effect=lambda kind,name: machine if kind=='machine' else ({'filament_diameter':['1.75']} if kind=='filament' else {})
        reference={'physical_extruder_map':['0'],'enable_prime_tower':'1'}
        with patch.object(b,'ff_filament_profile',return_value='PLA'):
            def config(source,override=None):
                return b.build_config(lib,source,'printer','process',[{'type':'PLA','colour':'#FFFFFF'}]*4,False,
                    keep_prime_tower=override,reference=reference,
                    shapes={'physical_extruder_map':1,'enable_prime_tower':1})
            self.assertEqual(config({'enable_prime_tower':'1'})['physical_extruder_map'],['0'])
            self.assertEqual(config({'enable_prime_tower':'1'})['enable_prime_tower'],'1')
            self.assertEqual(config({'enable_prime_tower':'0'})['enable_prime_tower'],'0')
            self.assertEqual(config({'enable_prime_tower':'1'},False)['enable_prime_tower'],'0')
            self.assertEqual(config({'enable_prime_tower':'0'},True)['enable_prime_tower'],'1')

if __name__=='__main__': unittest.main()
