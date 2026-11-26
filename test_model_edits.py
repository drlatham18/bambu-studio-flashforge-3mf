import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from unittest.mock import patch
import model_edits as m

class ModelEdits(unittest.TestCase):
    def fixture(self,folder):
        path=Path(folder)/'input.3mf'
        model='''<model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"><resources><object id="1"><mesh><vertices><vertex x="0" y="0" z="0"/></vertices><triangles><triangle v1="0" v2="0" v3="0" paint_color="1"/></triangles></mesh></object><object id="2"><components><component objectid="1"/></components></object></resources><build><item objectid="2"/></build></model>'''
        settings='''<config><object id="2"><metadata key="name" value="Body"/><metadata key="extruder" value="1"/><part id="1" subtype="normal_part"><metadata key="extruder" value="1"/></part><part id="3" subtype="support_blocker"><metadata key="extruder" value="0"/></part></object></config>'''
        with zipfile.ZipFile(path,'w') as z:
            z.writestr('3D/3dmodel.model',model)
            z.writestr('Metadata/model_settings.config',settings)
            z.writestr('Metadata/project_settings.config',json.dumps({'filament_colour':['#FFFFFF']}))
        return path
    def test_color_assigns_printable_parts_and_removes_old_paint(self):
        with tempfile.TemporaryDirectory() as d:
            src=self.fixture(d);before=src.read_bytes();_,root,settings,ns=m.read_project(src)
            m.assign_color(root,settings,ns,'2','',3)
            obj=settings.find('object')
            self.assertEqual(m.meta(obj,'extruder'),'3')
            self.assertEqual(m.meta(obj.find("part[@id='1']"),'extruder'),'3')
            self.assertEqual(m.meta(obj.find("part[@id='3']"),'extruder'),'0')
            self.assertNotIn('paint_color',root.find('.//m:triangle',ns).attrib)
            self.assertEqual(src.read_bytes(),before)
    def test_modifier_unknown_part_and_invalid_slot_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            _,root,settings,ns=m.read_project(self.fixture(d))
            for oid,pid,slot in [('2','3',1),('99','',1),('2','',5),('2','',True)]:
                with self.assertRaises(ValueError):m.assign_color(root,settings,ns,oid,pid,slot)
    def test_stale_source_and_unsupported_actions_never_write(self):
        with tempfile.TemporaryDirectory() as d:
            src=self.fixture(d);dst=Path(d)/'out.3mf'
            for digest in ['stale',hashlib.sha256(src.read_bytes()).hexdigest()]:
                with self.assertRaises(ValueError):m.apply(src,{'source_sha256':digest,'actions':[{'kind':'run_shell'}]},dst)
                self.assertFalse(dst.exists())
    def test_unrecognized_mesh_cannot_receive_pumpkin_recipe(self):
        with tempfile.TemporaryDirectory() as d:
            src=self.fixture(d);_,root,settings,ns=m.read_project(src)
            self.assertFalse(m.inspect(src)['can_integrate_pumpkin_pupils'])
            with self.assertRaises(ValueError):m.fill_pupils(root,settings,ns)
    def test_existing_destination_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            src=self.fixture(d);dst=Path(d)/'out.3mf';dst.write_bytes(b'keep')
            with self.assertRaises(ValueError):m.apply(src,{},dst)
            self.assertEqual(dst.read_bytes(),b'keep')
if __name__=='__main__':unittest.main()
