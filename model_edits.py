"""Local, allow-listed edits. AI supplies proposals, never executable code."""
import collections
import hashlib
import json
import math
from pathlib import Path
import tempfile
import zipfile
import xml.etree.ElementTree as ET

EYE_HASHES = {'10':'17eb3c5ac9375053a6e8a7f5ea5885255ec2d55ee627111bf3b9259028db6822',
              '11':'c4d92b79b982647784dc2378d7a71f227c0a6165cfa18d536012691a8d59ab76'}

def read_project(path):
    with zipfile.ZipFile(path) as z:
        if sum(i.file_size for i in z.infolist()) > 160_000_000:
            raise ValueError('This project is too large for the chat editor (160 MB expanded limit).')
        files={n:z.read(n) for n in z.namelist()}
    root=ET.fromstring(files['3D/3dmodel.model'])
    ns={'m':root.tag.split('}')[0][1:]}
    return files,root,ET.fromstring(files['Metadata/model_settings.config']),ns

def meta(element,key,default=''):
    node=element.find("metadata[@key='%s']"%key)
    return node.get('value',default) if node is not None else default

def set_meta(element,key,value):
    node=element.find("metadata[@key='%s']"%key)
    if node is None:node=ET.SubElement(element,'metadata',{'key':key})
    node.set('value',str(value))

def fingerprint(mesh):
    return hashlib.sha256(' '.join(' '.join(v.attrib.values()) for block in mesh for v in block).encode()).hexdigest()

def supports_pupils(root,ns):
    resources=root.find('m:resources',ns)
    if resources.find("m:object[@id='13']",ns) is not None:return False
    for ident,expected in EYE_HASHES.items():
        mesh=resources.find("m:object[@id='%s']/m:mesh"%ident,ns)
        if mesh is None or fingerprint(mesh)!=expected:return False
    return resources.find("m:object[@id='12']/m:components",ns) is not None

def inspect(path):
    files,root,settings,ns=read_project(path)
    cfg=json.loads(files['Metadata/project_settings.config'])
    build={i.get('objectid') for i in root.findall('m:build/m:item',ns)}
    result={'filename':Path(path).name,'sha256':hashlib.sha256(Path(path).read_bytes()).hexdigest(),
            'colors':cfg.get('filament_colour',[]),'objects':[],
            'can_integrate_pumpkin_pupils':supports_pupils(root,ns)}
    for obj in settings.findall('object'):
        if obj.get('id') not in build:continue
        item={'id':obj.get('id'),'name':meta(obj,'name')[:160],'filament':meta(obj,'extruder','1'),'parts':[]}
        for part in obj.findall('part'):
            mesh=root.find("m:resources/m:object[@id='%s']/m:mesh"%part.get('id'),ns)
            painted=mesh is not None and any(any(k.split('}')[-1] in ['paint_color','mmu_segmentation'] for k in t.attrib) for t in mesh.findall('m:triangles/m:triangle',ns))
            item['parts'].append({'id':part.get('id'),'name':meta(part,'name')[:160],
                                  'role':part.get('subtype'),'filament':meta(part,'extruder',item['filament']),'has_facet_painting':painted})
        result['objects'].append(item)
    if result['can_integrate_pumpkin_pupils']:
        result['recognized_parts']={'2':'pumpkin body','5':'stem (includes non-printing support blocker)',
                                     '12':'two eyeballs','7':'separate pupil','9':'separate pupil'}
    return result

def cross(a,b):return [a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]]
def sub(a,b):return [x-y for x,y in zip(a,b)]
def edges(faces):return [(a,b) for f in faces for a,b in zip(f,f[1:]+f[:1])]

def fill_pupils(root,settings,ns):
    if not supports_pupils(root,ns):
        raise ValueError('Pupil integration currently supports only the recognized, unmodified pumpkin eye meshes.')
    prefix='{'+ns['m']+'}'
    resources=root.find('m:resources',ns)
    assembly=resources.find("m:object[@id='12']/m:components",ns)
    sm=settings.find("object[@id='12']")
    for eye,newid in [('10','13'),('11','14')]:
        mesh=resources.find("m:object[@id='%s']/m:mesh"%eye,ns)
        v=[[float(n.get(a)) for a in ['x','y','z']] for n in mesh.find('m:vertices',ns)]
        triangles=[[int(n.get(a)) for a in ['v1','v2','v3']] for n in mesh.find('m:triangles',ns)]
        faces=[]
        for f in triangles:
            p=[v[i] for i in f]; c=[sum(q[a] for q in p)/3 for a in range(3)]
            n=cross(sub(p[1],p[0]),sub(p[2],p[0]))
            if math.hypot(*c[:2])<3 and c[2]>7 and (sum(n[a]*c[a] for a in [0,1])<0 or c[2]<9):
                faces.append(list(reversed(f)))
        counts=collections.Counter(tuple(sorted(e)) for e in edges(faces))
        boundary=[e for e in edges(faces) if counts[tuple(sorted(e))]==1]
        vertices=sorted({i for e in boundary for i in e})
        if len(boundary)!=125 or len(vertices)!=125 or any(sum(i in e for e in boundary)!=2 for i in vertices):
            raise ValueError('Unexpected pupil socket boundary; no edits applied.')
        # Sphere fitted to this fingerprint-verified source mesh (millimeters).
        center=([-0.0000516859,0.0000197769,-0.953396851] if eye=='10' else
                [0.0000355422,-0.0000650369,-0.953114382])
        radius=13.0034055
        previous={i:i for i in vertices}
        for fraction in [0.66,0.33]:
            ring={}
            for i in vertices:
                xy=[center[a]+fraction*(v[i][a]-center[a]) for a in [0,1]]
                zz=center[2]+math.sqrt(radius**2-sum((xy[a]-center[a])**2 for a in [0,1]))
                ring[i]=len(v);v.append(xy+[zz])
            for a,b in boundary:
                faces.extend([[previous[b],previous[a],ring[a]],[previous[b],ring[a],ring[b]]])
            previous=ring
        apex=len(v);v.append([center[0],center[1],center[2]+radius])
        faces.extend([[previous[b],previous[a],apex] for a,b in boundary])
        counts=collections.Counter(tuple(sorted(e)) for e in edges(faces))
        volume=sum(sum(v[f[0]][a]*cross(v[f[1]],v[f[2]])[a] for a in range(3)) for f in faces)/6
        if set(counts.values())!={2} or volume<=0:raise ValueError('Pupil mesh validation failed.')
        obj=ET.SubElement(resources,prefix+'object',{'id':newid,'type':'model'})
        mesh=ET.SubElement(obj,prefix+'mesh');vs=ET.SubElement(mesh,prefix+'vertices');ts=ET.SubElement(mesh,prefix+'triangles')
        used=sorted({i for f in faces for i in f});mapping={old:new for new,old in enumerate(used)}
        for i in used:ET.SubElement(vs,prefix+'vertex',dict(zip(['x','y','z'],[format(a,'.9g') for a in v[i]])))
        for f in faces:ET.SubElement(ts,prefix+'triangle',dict(zip(['v1','v2','v3'],[str(mapping[i]) for i in f])))
        original=assembly.find("m:component[@objectid='%s']"%eye,ns)
        ET.SubElement(assembly,prefix+'component',{'objectid':newid,'transform':original.get('transform')})
        part=ET.SubElement(sm,'part',{'id':newid,'subtype':'normal_part'})
        set_meta(part,'name','Integrated pupil '+eye);set_meta(part,'extruder','3')
    for oid in ['7','9']:
        for parent in [root.find('m:build',ns),settings.find('assemble')]:
            if parent is not None:
                for item in list(parent):
                    if item.get('objectid',item.get('object_id'))==oid:parent.remove(item)
        obj=settings.find("object[@id='%s']"%oid)
        if obj is not None:settings.remove(obj)
        for plate in settings.findall('plate'):
            for inst in plate.findall('model_instance'):
                if meta(inst,'object_id')==oid:plate.remove(inst)
    for plate in settings.findall('plate'):
        if not plate.findall('model_instance'):settings.remove(plate)
    # The supported recipe carries the four intended model colors.
    for oid,slot in [('2',1),('5',4),('12',2)]:assign_color(root,settings,ns,oid,'',slot)
    for part in sm.findall('part'):
        if part.get('id') in ['13','14']:set_meta(part,'extruder',3)

def assign_color(root,settings,ns,oid,pid,slot):
    if type(slot) is not int or not 1<=slot<=4:raise ValueError('Choose filament slot 1–4.')
    if oid not in {i.get('objectid') for i in root.findall('m:build/m:item',ns)}:
        raise ValueError('The selected object is not in the print layout.')
    obj=settings.find("object[@id='%s']"%oid)
    if obj is None:raise ValueError('Unknown object.')
    parts=[p for p in obj.findall('part') if p.get('subtype')=='normal_part' and (not pid or p.get('id')==pid)]
    if not parts:raise ValueError('No printable part matched this color change.')
    if not pid:set_meta(obj,'extruder',slot)
    for part in parts:
        set_meta(part,'extruder',slot)
        # Explicit whole-part color overrides prior facet painting too.
        mesh=root.find("m:resources/m:object[@id='%s']/m:mesh"%part.get('id'),ns)
        if mesh is None:raise ValueError('External component edits are not supported yet.')
        for tri in mesh.findall('m:triangles/m:triangle',ns):
            for key in list(tri.attrib):
                if key.split('}')[-1] in ['paint_color','mmu_segmentation']:del tri.attrib[key]

def apply(path,proposal,output,nozzle='0.4'):
    from bambu2ff import main as convert
    path=Path(path);output=Path(output)
    if output.exists() or path.resolve()==output.resolve():raise ValueError('Choose a new output filename.')
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    if proposal.get('source_sha256')!=digest:raise ValueError('The source changed. Ask AI again before applying.')
    actions=proposal.get('actions')
    if not isinstance(actions,list) or not 1<=len(actions)<=20:raise ValueError('No valid proposed edits.')
    files,root,settings,ns=read_project(path)
    cfg=json.loads(files['Metadata/project_settings.config'])
    for action in actions:
        if action.get('kind')=='integrate_pumpkin_pupils':
            fill_pupils(root,settings,ns)
            cfg['filament_colour']=['#FF9016','#FFFFFF','#000000','#00AE42']
            cfg['filament_type']=['PLA']*4
        elif action.get('kind')=='assign_color':
            slot=action.get('slot');color=action.get('color','')
            import re
            if not re.fullmatch(r'#[0-9A-Fa-f]{6}',color):raise ValueError('Color must be #RRGGBB.')
            assign_color(root,settings,ns,str(action.get('object_id')),str(action.get('part_id','')),slot)
            colors=list(cfg.get('filament_colour',[]))
            types=list(cfg.get('filament_type',[]))
            while len(colors)<slot:colors.append('#FFFFFF')
            while len(types)<slot:types.append('PLA')
            colors[slot-1]=color;cfg['filament_colour']=colors;cfg['filament_type']=types
        else:raise ValueError('Unsupported edit; no output was written.')
    ET.register_namespace('',ns['m'])
    files['3D/3dmodel.model']=ET.tostring(root,encoding='utf-8',xml_declaration=True)
    files['Metadata/model_settings.config']=ET.tostring(settings,encoding='utf-8',xml_declaration=True)
    files['Metadata/project_settings.config']=json.dumps(cfg).encode()
    with tempfile.TemporaryDirectory(prefix='bambu2ff-edit-') as d:
        temp=Path(d)/'edited.3mf'
        with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED) as z:
            for name,data in files.items():z.writestr(name,data)
        if convert([str(temp),'-o',str(output),'-p','Flashforge Creator 5 Pro '+nozzle+' nozzle']):
            raise ValueError('Conversion failed.')
    return str(output)
