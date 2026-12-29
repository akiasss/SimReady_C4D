import os, shutil, tempfile, zipfile
from pathlib import Path

def unpack(file, parent):
    with zipfile.ZipFile(file) as z:
        items = [f for f in z.infolist() if not f.is_dir()]
        if len(items)>8000 or sum(f.file_size for f in items)>4*1024**3:
            raise ValueError("Archive is too large")
        roots, names = [], set()
        for f in items:
            parts = f.filename.split('/')
            if any(not p or p in ('.','..') or p.endswith((' ','.')) or any(c in p for c in ':\\') or Path(p).is_reserved() for p in parts):
                raise ValueError('Invalid archive path')
            if f.filename.lower() in names: raise ValueError('Duplicate path')
            names.add(f.filename.lower())
            if len(parts)==3 and parts[1]=='simready_usd' and parts[-1].lower().endswith(('.usd','.usda','.usdc')):
                roots.append(f.filename)
        if len(roots)!=1: raise ValueError("Expected a single SimReady USD root")
        target = Path(tempfile.mkdtemp(prefix='USD_',dir=str(parent)))
        try:
            for f in items:
                out = target / f.filename
                out.parent.mkdir(parents=True,exist_ok=True)
                with z.open(f) as src, out.open('xb') as dst:
                    shutil.copyfileobj(src,dst,1024*1024)
            return str(target / roots[0])
        except Exception:
            shutil.rmtree(target,ignore_errors=True)
            raise
import c4d, threading
from c4d import gui, plugins, documents
PLUGIN_ID=10698341
BASE=Path(__file__).resolve().parent
def walk(o):
    while o:
        yield o
        yield from walk(o.GetDown())
        o=o.GetNext()

def load(path,with_materials=False):
    d=documents.BaseDocument()
    flags=c4d.SCENEFILTER_OBJECTS|c4d.SCENEFILTER_MERGESCENE
    if with_materials:flags|=c4d.SCENEFILTER_MATERIALS
    if not documents.MergeDocument(d,str(path),flags,None):
        raise RuntimeError('Cannot read USD: '+str(path))
    return d

def native_package(path):
    root=Path(path).parent
    if (root/'payloads'/'materials.usda').is_file():return False
    return any((root/'payloads').glob('*_meshes.usdc')) or any(
        re.fullmatch(r'[a-fA-F0-9]{64}',x.stem) for x in (root/'textures').glob('*.*'))

def relink_native(src,path):
    # USD import may leave paths relative to the source layer or as file URLs.
    import maxon
    root=Path(path).parent.resolve()
    images={x.name.lower():x.resolve() for d in (root/'textures',root/'Textures')
            for x in d.glob('*') if x.is_file() and x.resolve().is_relative_to(root)}
    if not images:return
    refs=[]
    documents.GetAllAssetsNew(src,False,'',c4d.ASSETDATA_FLAG_0,refs)
    jobs={}
    for ref in refs:
        owner=ref.get('owner')
        node=ref.get('nodePath')
        name=Path(unquote(str(ref.get('filename','')))).name.lower()
        if owner and node and name in images:
            jobs.setdefault(owner,[]).append((node,images[name]))
    for owner,slots in jobs.items():
        try:
            space=maxon.Id('com.redshift3d.redshift4c4d.class.nodespace')
            nm=owner.GetNodeMaterialReference()
            if not nm.HasSpace(space):continue
            graph=nm.GetGraph(space)
            with graph.BeginTransaction() as tr:
                for node,target in slots:
                    shader=graph.GetNode(maxon.NodePath(str(node)))
                    if not shader.IsValid():continue
                    tex=shader.GetInputs().FindChild('com.redshift3d.redshift4c4d.nodes.core.texturesampler.tex0')
                    if tex.IsValid():tex.FindChild('path').SetDefaultValue(maxon.Url(str(target)))
                tr.Commit()
        except Exception as exc:
            print('SimReady: keeping original USD texture links',repr(exc))

def collision_proxy(obj):
    parent=obj.GetUp()
    while parent:
        if parent.GetName().lower()=='colliders':return True
        parent=parent.GetUp()
    return False

def assemble(path,scale,native=None):
    keep=native is not None and native_package(path)
    src=load(path,True) if keep else load(path)
    copies={}
    if keep:
        relink_native(src,path)
        import maxon
        rs=maxon.Id('com.redshift3d.redshift4c4d.class.nodespace')
    objects=list(walk(src.GetFirstObject()))
    poses={o.GetName():o.GetMg() for o in objects}
    meshes=[o for o in objects if o.CheckType(c4d.Opolygon)]
    if any(o.GetTag(c4d.Tuvw) and not o.GetName().lower().startswith('collider_') for o in meshes):
        meshes=[o for o in meshes if not (re.fullmatch(r'collider_\d+',o.GetName(),re.I) and not o.GetTag(c4d.Tuvw))]
    visible=[o for o in meshes if not collision_proxy(o)]
    if visible:meshes=visible
    pairs=[(o,o.GetMg()) for o in meshes]
    if not pairs:
        folder=Path(path).parent/'payloads'
        geo=folder/'geometries.usd'
        if not geo.is_file():raise ValueError('USD contains no readable polygon geometry')
        payload=load(geo)
        links={}
        layer=folder/'base.usda'
        if layer.is_file():
            body=layer.read_text('utf8',errors='replace')
            for name,meta in re.findall(r'def\s+(?:Xform|Mesh)\s+"([^"]+)"\s*\(([^{}]*?)\)\s*\{',body,re.S):
                for target in re.findall(r'@[^@]+@</(?:Instances|Geometries)/([^/>]+)>',meta):
                    if name in poses:links.setdefault(target,[]).append(name)
        for o in walk(payload.GetFirstObject()):
            if not o.CheckType(c4d.Opolygon):continue
            name=o.GetName()
            parents=links.get(name,[])
            if not parents:
                key=name.replace('_mesh_','_obj_')
                if key in poses:parents=[key]
                else:
                    prefix=re.sub(r'\d+$','',key)
                    choices=[k for k in poses if k.startswith(prefix) and k[len(prefix):].isdigit()]
                    if len(choices)==1:parents=choices
            if not parents:raise ValueError('No unambiguous USD binding for '+name)
            pairs.extend((o,poses[k]*o.GetMg()) for k in dict.fromkeys(parents))
    if not pairs:raise ValueError('No polygon meshes found')
    group=c4d.BaseObject(c4d.Onull)
    group.SetName(Path(path).stem)
    for o,m in pairs:
        part=o.GetClone()
        while part.GetDown():part.GetDown().Remove()
        for tag in part.GetTags():
            if tag.CheckType(c4d.Ttexture):tag.Remove()
        if keep:
            for source_tag in o.GetTags():
                if not source_tag.CheckType(c4d.Ttexture):continue
                mat=source_tag.GetMaterial()
                if not mat or not mat.GetNodeMaterialReference().HasSpace(rs):continue
                if mat not in copies:
                    clone=mat.GetClone()
                    if clone.GetName().startswith('generated_'):
                        clone.SetName(Path(path).stem+' '+str(len(copies)+1))
                    copies[mat]=clone
                    native.append(clone)
                tag=source_tag.GetClone()
                tag.SetMaterial(copies[mat])
                part.InsertTag(tag,part.GetLastTag())
        part.InsertUnderLast(group)
        part.SetMl(m)
    group.SetRelScale(c4d.Vector(scale,scale,scale))
    return group


MAP_KIND={'alb':'alb','albedo':'alb','basecolor':'alb','diffuse':'alb',
          'nor':'nor','normal':'nor','normalmap':'nor','orm':'orm',
          'roughness':'roughmap','roughmap':'roughmap',
          'metallic':'metalmap','metalness':'metalmap','metalmap':'metalmap',
          'bump':'height','height':'height'}

def map_kind(stem):
    stem=stem.lower()
    if stem.endswith(('_base_color','_base-color')):return 'alb'
    return MAP_KIND.get(stem.rsplit('_',1)[-1])

def visual_data(path):
    root=Path(path).parent
    layers=root/'payloads'
    files=[layers/x for x in ('materials.usda','instances.usda')]
    if not all(f.is_file() for f in files):return {},{}
    mats,instances=[f.read_text('utf8',errors='replace') for f in files]
    specs,bind={},{}
    for mesh,name in re.findall(r'material:binding\s*=\s*</Instances/([^/]+)/VisualMaterials/([^>]+)>',instances):
        if mesh not in bind:bind[mesh]=name
    for name,body in re.findall(r'def Material "([^"]+)"(.*?)(?=def Material "|\Z)',mats,re.S):
        maps={}
        for rel in re.findall(r'inputs:file\s*=\s*@([^@]+)@',body):
            if ':' in rel or rel.startswith(('/','\\')):continue
            f=(layers/rel).resolve()
            if f.is_relative_to(root.resolve()) and f.is_file():
                kind=map_kind(f.stem)
                if kind:maps[kind]=str(f)
        for k in ('opacity','roughness','metallic'):
            v=re.search(r'float inputs:'+k+r'\s*=\s*([0-9.]+)',body)
            if v:maps[k]=float(v[1])
        uv=re.search(r'float2 inputs:scale = \(([\d.]+), ([\d.]+)\)',body)
        if uv:maps['uv']=tuple(map(float,uv.groups()))
        color=re.search(r'(?:color3f|float3) inputs:diffuseColor\s*=\s*\(([^)]+)\)',body)
        if not color and 'inputs:diffuseColor.connect' not in body:
            color=re.search(r'color3f inputs:diffuse_color_constant\s*=\s*\(([^)]+)\)',body)
        if color:
            rgb=tuple(float(v.strip()) for v in color[1].split(','))
            if len(rgb)==3 and all(math.isfinite(v) for v in rgb):maps['color']=rgb
        for k in ('transmission_weight','geometry_opacity','cutout_opacity','glass_ior','ior'):
            value=re.search(r'float inputs:'+k+r'\s*=\s*([\d.eE+-]+)',body)
            if value:maps[k]=float(value[1])
        thin=re.search(r'bool inputs:(?:geometry_)?thin_walled\s*=\s*(1|0|true|false)',body)
        if thin:maps['thin']=thin[1] in ('1','true')
        tint=re.search(r'color3f inputs:(?:transmission_color|glass_color)\s*=\s*\(([^)]+)\)',body)
        if tint:maps['tint']=tuple(float(v) for v in tint[1].split(','))
        if 'transmission_weight' not in maps and 'glass' in name.lower() and 'glass_ior' in maps:
            maps['transmission_weight']=1.
        if maps:specs[name]=maps
    return specs,bind

def redshift(name,maps):
    import maxon
    mat=c4d.BaseMaterial(c4d.Mmaterial)
    mat.SetName(name)
    graph=mat.GetNodeMaterialReference().CreateDefaultGraph(maxon.Id('com.redshift3d.redshift4c4d.class.nodespace'))
    base='com.redshift3d.redshift4c4d.nodes.core.'
    def port(node,key,out=False):
        ports=node.GetOutputs() if out else node.GetInputs()
        return next(i for i in ports.GetChildren() if str(i.GetId()).split('.')[-1]==key)
    def add(kind):return graph.AddChild('',maxon.Id(base+kind))
    def tex(k):
        node=add('texturesampler')
        slot=port(node,'tex0')
        slot.FindChild('path').SetDefaultValue(maxon.Url(maps[k]))
        if k!='alb':slot.FindChild('colorspace').SetDefaultValue('RS_INPUT_COLORSPACE_RAW')
        if 'uv' in maps:port(node,'scale').SetDefaultValue(maxon.Vector(*maps['uv'],1.))
        return port(node,'outcolor',True)
    with graph.BeginTransaction() as tr:
        st=next(x for x in graph.GetRoot().GetChildren() if str(x.GetId()).startswith('standardmaterial'))
        if 'alb' in maps:tex('alb').Connect(port(st,'base_color'))
        elif 'color' in maps:port(st,'base_color').SetDefaultValue(maxon.Color(*maps['color']))
        if 'orm' in maps:
            split=add('rscolorsplitter')
            tex('orm').Connect(port(split,'input'))
            port(split,'outg',True).Connect(port(st,'refl_roughness'))
            port(split,'outb',True).Connect(port(st,'metalness'))
        else:
            if 'roughmap' in maps:tex('roughmap').Connect(port(st,'refl_roughness'))
            else:port(st,'refl_roughness').SetDefaultValue(maps.get('roughness',.35))
            if 'metalmap' in maps:tex('metalmap').Connect(port(st,'metalness'))
            else:port(st,'metalness').SetDefaultValue(maps.get('metallic',0.))
        if 'nor' in maps or 'height' in maps:
            kind='nor' if 'nor' in maps else 'height'
            bump=add('bumpmap')
            port(bump,'inputtype').SetDefaultValue(1 if kind=='nor' else 0)
            tex(kind).Connect(port(bump,'input'))
            port(bump,'out',True).Connect(port(st,'bump_input'))
        if maps.get('transmission_weight',0)>0:
            port(st,'refr_weight').SetDefaultValue(min(1.,maps['transmission_weight']))
            port(st,'refr_color').SetDefaultValue(maxon.Color(*maps.get('tint',(1.,1.,1.))))
            port(st,'refl_ior').SetDefaultValue(maps.get('glass_ior',maps.get('ior',1.5)))
            port(st,'refr_thin_walled').SetDefaultValue(maps.get('thin',False))
            a=maps.get('geometry_opacity',maps.get('cutout_opacity',1.))
        else:a=maps.get('opacity',1.)
        port(st,'opacity_color').SetDefaultValue(maxon.Color(a,a,a))
        tr.Commit()
    return mat

def split_parts(group):
    overrides={}
    for original in list(group.GetChildren()):
        tags=[t for t in original.GetTags() if t.CheckType(c4d.Tpolygonselection) and t.GetBaseSelect().GetCount()]
        if len(tags)<2:continue
        total=original.GetPolygonCount()
        if sum(t.GetBaseSelect().GetCount() for t in tags)!=total:continue
        covered=c4d.BaseSelect()
        for t in tags:covered.Merge(t.GetBaseSelect())
        if covered.GetCount()!=total:continue
        try:
            tmp=documents.BaseDocument()
            src=original.GetClone()
            tmp.InsertObject(src)
            pieces=[]
            for tag in tags:
                name=tag.GetName()
                selection=tag.GetBaseSelect()
                selection.CopyTo(src.GetPolygonS())
                piece=c4d.utils.SendModelingCommand(command=c4d.MCOMMAND_SPLIT,list=[src],
                    mode=c4d.MODELINGCOMMANDMODE_POLYGONSELECTION,doc=tmp)[0]
                if piece.GetPolygonCount()!=selection.GetCount():raise ValueError('Incomplete polygon split')
                if src.GetTag(c4d.Tuvw) and not piece.GetTag(c4d.Tuvw):raise ValueError('Missing UVs')
                for t in piece.GetTags():
                    if t.CheckType(c4d.Tpolygonselection) or t.CheckType(c4d.Ttexture):t.Remove()
                for original_tag in original.GetTags():
                    if not original_tag.CheckType(c4d.Ttexture):continue
                    if original_tag[c4d.TEXTURETAG_RESTRICTION] not in ('',name):continue
                    cloned=original_tag.GetClone()
                    cloned[c4d.TEXTURETAG_RESTRICTION]=''
                    cloned.SetMaterial(original_tag.GetMaterial())
                    piece.InsertTag(cloned,piece.GetLastTag())
                piece.GetPolygonS().DeselectAll()
                piece.GetPointS().DeselectAll()
                piece.SetName(name)
                piece.SetMl(original.GetMl())
                pieces.append(piece)
        except Exception as exc:
            print('Keeping original mesh:',exc)
            continue
        for piece in pieces:
            piece.InsertBefore(original)
            overrides[piece.GetName()]=piece.GetName()
        original.Remove()
    return overrides

def scan_maps(path,parts):
    root=Path(path).parent
    folder=root/'textures'
    if len(parts)!=1 or not parts[0].GetTag(c4d.Tuvw) or not folder.is_dir():return {},{}
    if not folder.resolve().is_relative_to(root.resolve()):return {},{}
    groups={}
    for f in folder.iterdir():
        if f.suffix.lower() not in ('.png','.jpg','.jpeg','.tif','.tiff','.exr') or not f.is_file():continue
        if not f.resolve().is_relative_to(folder.resolve()):continue
        prefix,_,suffix=f.stem.lower().rpartition('_')
        kind=map_kind(f.stem)
        if f.stem.lower().endswith(('_base_color','_base-color')):prefix=f.stem.lower()[:-11]
        if prefix and kind:
            groups.setdefault(prefix,{})[kind]=str(f)
    choices=[k for k,v in groups.items() if 'alb' in v]
    primary=[k for k in choices if k.endswith(('_lod00','_lod0'))]
    if primary:choices=primary
    if len(choices)!=1:return {},{}
    name=Path(path).stem
    return {name:groups[choices[0]]},{parts[0].GetName():name}

def setup_materials(group,path,overrides):
    specs,bind=visual_data(path)
    if not specs:specs,bind=scan_maps(path,group.GetChildren())
    made={}
    for part in group.GetChildren():
        key=part.GetName()
        slots=[(overrides.get(key,bind.get(key)),'')]
        slots.extend((t.GetName(),t.GetName()) for t in part.GetTags() if t.CheckType(c4d.Tpolygonselection))
        for name,selection in slots:
            if name not in specs:continue
            if name not in made:made[name]=redshift(name,specs[name])
            tag=c4d.TextureTag()
            tag.SetMaterial(made[name])
            tag[c4d.TEXTURETAG_PROJECTION]=c4d.TEXTURETAG_PROJECTION_UVW
            tag[c4d.TEXTURETAG_RESTRICTION]=selection
            part.InsertTag(tag,part.GetLastTag())
    return list(made.values())

def take_drop(doc,token):
    marker=doc.SearchObject(token)
    if marker is None or not marker.CheckType(c4d.Onull) or marker.GetDown():return None
    slot=[marker.GetUp(),marker.GetPred()]
    marker.Remove()
    c4d.EventAdd()
    return slot

def validate_slot(doc,slot):
    if slot is None:return
    parent,pred=slot
    for obj in slot:
        if obj is not None and (not obj.IsAlive() or obj.GetDocument()!=doc):
            raise ValueError('Drop target no longer exists')
    if pred is not None and pred.GetUp()!=parent:
        raise ValueError('Drop target moved')


def place_group(doc,group,slot):
    if slot is None:
        doc.InsertObject(group)
        return
    validate_slot(doc,slot)
    doc.InsertObject(group,slot[0],slot[1])
    slot[1]=group

def insert(doc,path,scale,materials=True,split=False,slot=None):
    validate_slot(doc,slot)
    made=[]
    group=assemble(path,scale,made if materials else None)
    overrides=split_parts(group) if split else {}
    if materials and not made:
        try:made=setup_materials(group,path,overrides)
        except Exception as e:
            print('SimReady materials:',repr(e))
            for part in group.GetChildren():
                for t in part.GetTags():
                    if t.CheckType(c4d.Ttexture):t.Remove()
    doc.StartUndo()
    try:
        for mat in made:
            doc.InsertMaterial(mat)
            doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,mat)
        place_group(doc,group,slot)
        doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,group)
    finally:doc.EndUndo()
    c4d.EventAdd()
    return group,len(made)


import json, re, urllib.request, urllib.parse, queue, time, hashlib
from concurrent.futures import ThreadPoolExecutor

DATA = Path(os.environ.get('LOCALAPPDATA',str(Path.home()))) / 'SimReadyC4D'
NAMES = [n for n in json.loads((BASE/'models.json').read_text('utf8')) if re.fullmatch(r'[A-Za-z0-9_-]+',n)]
CATS = ['All categories']+sorted(set(n.split('_')[0] for n in NAMES),key=str.lower)
RU = {'чайник':'kettle','чайники':'kettle','еда':'food','вытяжка':'extractor','стол':'table','стул':'chair','торт':'cake','кружка':'mug','коробка':'box','лампа':'lamp','бутылка':'bottle','ложка':'spoon','яблоко':'apple','книга':'book','очки':'eyeglasses','кофе':'coffee','кухня':'kitchen'}
HF = 'https://huggingface.co/'
REPO = 'datasets/nvidia/simready-assets/'
RAW = HF+REPO+'resolve/main/'

def pretty(n):
    return re.sub('([a-z])([A-Z])',r'\1 \2',n.replace('_',' ')).title()

import socket, urllib.error, ssl, sys, subprocess

def show_folder(path):
    if sys.platform == 'darwin':
        subprocess.Popen(['/usr/bin/open', str(Path(path).absolute())])
    else:
        os.startfile(str(path))

_tls_lock = threading.Lock()
_tls_context = None

def verified_context():
    global _tls_context
    with _tls_lock:
        if _tls_context is None:
            context = ssl.create_default_context()
            if sys.platform == 'darwin':
                # Embedded Python may have no usable default CA file.
                context.load_verify_locations(cafile=str(BASE/'cacert.pem'))
            _tls_context = context
        return _tls_context


class LookupFailure(Exception):
    pass

def request(url):
    req=urllib.request.Request(url,headers={'User-Agent':'SimReady-C4D/0.15'})
    for attempt in range(3):
        try:
            return urllib.request.urlopen(req,timeout=35,context=verified_context())
        except OSError as exc:
            reason=getattr(exc,'reason',exc)
            if isinstance(reason,ssl.SSLCertVerificationError):
                host=urllib.parse.urlsplit(url).hostname
                raise LookupFailure('TLS verification failed for %s. Check date, proxy and CA trust. %s' % (host,reason.verify_message)) from exc
            if not isinstance(reason,socket.gaierror) and getattr(reason,'errno',None)!=11001:
                raise
            if attempt==2:
                raise LookupFailure('DNS lookup failed. Check connection or DNS and retry.') from exc
            time.sleep(.5*(attempt+1))

MAIN='nvidia/simready-assets'
CENTRAL=json.loads((BASE/'central.json').read_text('utf8'))
META={}
for code,rev in CENTRAL.items():
    repo,slug=code.rsplit('/',1)
    key=slug if repo==MAIN else repo.replace('/','--')+'__'+slug
    META[key]=(repo,slug,rev)
EXTRA=set(NAMES)-set(META)
NAMES=list(dict.fromkeys(NAMES+list(META)))
def info(n):return META.get(n,(MAIN,n,'main'))
def label(n):
    repo,slug,_=info(n)
    return pretty((slug.partition('_')[2] or slug) if repo==MAIN else slug)
def category(n):
    repo,slug,_=info(n)
    return slug.split('_')[0] if repo==MAIN else '@'+repo.split('/')[0]
NAMESET=set(NAMES)
CATS=['All categories']+sorted({category(n) for n in NAMES},key=str.lower)
def raw(n):
    repo,_,rev=info(n)
    return HF+'datasets/'+repo+'/resolve/'+rev+'/'
def listing(n):
    repo,slug,rev=info(n)
    prefix=HF+'api/datasets/'+repo+'/tree/'+rev+'/'
    url=prefix+slug+'?recursive=true'
    rows=[]
    for page in range(12):
        with request(url) as r:
            rows.extend(x for x in json.load(r) if x['type']=='file' and x['path'].startswith(slug+'/'))
            link=re.search(r'<([^>]+)>;\s*rel="next"',r.headers.get('Link',''))
            if not link:return rows
            url=link.group(1)
            if not url.startswith(prefix):raise ValueError('Unexpected listing URL')
    raise ValueError('Too many files')
def rootfile(files):
    roots=[x['path'] for x in files if x['path'].lower().endswith(('.usd','.usda','.usdc','.usdz')) and '/.thumbs/' not in x['path']]
    if not roots:raise ValueError('Package has no USD')
    return min(roots,key=lambda p:(p.count('/'),not p.split('/')[-1].startswith('sm_'),len(p)))
def cache_dir(doc):
    path=doc.GetDocumentPath()
    return (Path(path) if path and Path(path).is_absolute() else DATA)/'SimReady_Cache'

def safe_dir(root,folder):
    if root.resolve()!=root.parent.resolve()/root.name or folder.resolve()!=root.resolve()/folder.relative_to(root):
        raise ValueError('Linked cache directories are unsupported.')
    folder.mkdir(parents=True,exist_ok=True)

def signature(f):
    st=f.stat()
    return [st.st_size,st.st_mtime_ns]

def record(root,kind,n,files):
    index=root/'.index'
    safe_dir(root,index)
    records={f.relative_to(root).as_posix():signature(f) for f in files if f.is_file()}
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf8',dir=index,delete=False) as tmp:
        json.dump(records,tmp)
    Path(tmp.name).replace(index/(kind+'-'+n+'.json'))

def cached_items(root):
    index=root/'.index'
    if not index.is_dir() or index.resolve()!=root.parent.resolve()/root.name/'.index':return
    for entry in index.glob('*.json'):
        kind,_,n=entry.stem.partition('-')
        if kind not in ('geometry','thumbs') or n not in NAMESET or entry.is_symlink():continue
        try:
            data=json.loads(entry.read_text('utf8'))
            files=[]
            for key,stamp in data.items():
                f=root/key
                if f.resolve()!=root.resolve()/key or not f.resolve().is_relative_to(root.resolve()):break
                if kind=='thumbs':
                    if f!=root/'thumbs'/(n+'.png'):break
                elif not f.is_relative_to(root/'geometry'/n) or (f.suffix.lower() not in ('.usd','.usda','.usdc','.usdz') and f.name!='CREDIT.txt'):break
                if signature(f)!=stamp:break
                files.append((f,stamp))
            else:
                if files:yield entry,kind,files
        except (ValueError,AttributeError,OSError,TypeError,RuntimeError):continue

def clear_items(root,items):
    for entry,kind,files in items:
        if any(f.resolve()!=root.parent.resolve()/root.name/f.relative_to(root) or signature(f)!=stamp for f,stamp in files):continue
        for f,_ in files:
            f.unlink()
            parent=f.parent
            while parent!=root:
                try:parent.rmdir()
                except OSError:break
                parent=parent.parent
        entry.unlink()

def thumb(n,root):
    out=root/'thumbs'/(n+'.png')
    safe_dir(root,out.parent)
    if out.is_file():return out
    old=DATA/'thumbs'/out.name
    if old.is_file():
        with old.open('rb') as src:data=src.read(16000000)
        if data.startswith(b'\x89PNG'):return store_thumb(root,n,out,data)
    return network_thumb(root,n,out)

def store_thumb(root,n,out,data):
    with tempfile.NamedTemporaryFile(dir=out.parent,delete=False) as tmp:tmp.write(data)
    Path(tmp.name).replace(out)
    record(root,'thumbs',n,[out])
    return out

def network_thumb(root,n,out):
    repo,slug,rev=info(n)
    pending=[slug+'/simready_usd/.thumbs/256x256/'+('sm_'+slug+'_01' if repo==MAIN else slug)+'.usd_transparent.png']
    if repo.startswith('PalatialSim/'):pending[0]=pending[0].replace('_transparent','')
    try:r=request(raw(n)+pending[0])
    except urllib.error.HTTPError as err:
        if err.code!=404:raise
        choices=[x['path'] for x in listing(n) if '/.thumbs/' in x['path'] and x['path'].endswith('.png') and '/textures/' not in x['path'].lower()]
        if not choices:raise ValueError('No PNG thumbnail')
        name=min(choices,key=lambda x:(x.count('/'),'transparent' not in x))
        r=request(raw(n)+urllib.parse.quote(name))
    with r:data=r.read(16000000)
    if not data.startswith(b'\x89PNG'):raise ValueError('Invalid thumbnail')
    return store_thumb(root,n,out,data)

from types import SimpleNamespace
from urllib.parse import unquote

def receipt_path(folder):
    return DATA/'receipts'/(hashlib.sha256(str(folder.absolute()).casefold().encode()).hexdigest()+'.json')

def remember_package(folder,files):
    target=receipt_path(folder)
    target.parent.mkdir(exist_ok=True,parents=True)
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf8',dir=target.parent,delete=False) as tmp:
        json.dump(files,tmp)
    Path(tmp.name).replace(target)

def package_plan(folder):
    n=folder.name
    if n not in NAMESET or not folder.is_absolute() or folder.resolve()!=folder or not folder.is_dir():
        raise ValueError('Not a regular SimReady package folder.')
    repo,slug,rev=info(n)
    credit=folder/'CREDIT.txt'
    if credit.resolve()!=credit or not credit.is_file() or credit.read_text('utf8').splitlines()[:2]!=[repo+' / '+slug,HF+'datasets/'+repo+'/tree/'+rev+'/'+slug]:
        raise ValueError('Cannot verify package ownership. No files deleted.')
    receipt=receipt_path(folder)
    if receipt.exists():
        expected=json.loads(receipt.read_text('utf8'))
    else:
        # Pre-0.10 packages have no local receipt. Compare names and sizes with their source.
        expected={row['path'][len(slug)+1:]:[row['size'],None] for row in listing(n) if '/.thumbs/' not in row['path']}
        if not expected:raise ValueError('Unable to verify legacy download.')
        expected['CREDIT.txt']=signature(credit)
    files={}
    for key,stamp in expected.items():
        f=folder/key
        if not key or '..' in Path(key).parts or ':' in key or f.resolve()!=f or not f.is_relative_to(folder):
            raise ValueError('Unsafe path. Nothing deleted.')
        if not f.is_file():continue
        current=signature(f)
        if stamp[0]!=current[0] or stamp[1] is not None and stamp!=current:
            raise ValueError('Package contains modified files. Nothing deleted.')
        files[f]=current
    if credit not in files or len(files)<2:raise ValueError('No verified package files found.')
    return files

def in_use(folder,files):
    doc=documents.GetFirstDocument()
    while doc:
        refs=[]
        if documents.GetAllAssetsNew(doc,False,'',c4d.ASSETDATA_FLAG_0,refs)==c4d.GETALLASSETSRESULT_FAILED:
            raise ValueError('Could not check scene references.')
        for ref in refs:
            raw=str(ref.get('filename') or '')
            if not raw:continue
            if raw.startswith('file:///'):raw=unquote(raw[8:])
            path=Path(raw)
            if not path.is_absolute():
                if any(x.name.lower()==path.name.lower() for x in files):return doc.GetDocumentName()
                continue
            if path.resolve().is_relative_to(folder):return doc.GetDocumentName()
        doc=doc.GetNext()
    return None

def remove_verified(folder,files):
    if folder.resolve()!=folder or folder.name not in NAMESET:raise ValueError('Folder changed.')
    for f,stamp in files.items():
        if f.resolve()!=f or not f.is_relative_to(folder) or signature(f)!=stamp:raise ValueError('Files changed. Check the folder.')
    dirs={folder}
    for f in sorted(files,key=lambda x:x.name=='CREDIT.txt'):
        f.unlink()
        parent=f.parent
        while parent!=folder:
            dirs.add(parent)
            parent=parent.parent
    for directory in sorted(dirs,key=lambda x:-len(x.parts)):
        try:directory.rmdir()
        except OSError:pass
    receipt_path(folder).unlink(missing_ok=True)

def empty_package_dirs(dest,files):
    # Only accept empty directories corresponding to actual package paths.
    allowed={parent for row in files for parent in Path(*row['path'].split('/')[1:]).parents}
    stack=[dest]
    found=[]
    while stack:
        path=stack.pop()
        if (path.relative_to(dest) not in allowed or path.is_symlink() or
                getattr(path.lstat(),'st_file_attributes',0) & 0x400 or
                not path.is_dir() or path.resolve()!=path.absolute()):
            raise ValueError('Incomplete package or other files found. Check the asset folder before retrying.')
        found.append(path)
        stack.extend(path.iterdir())
    return list(reversed(found))

def publish_package(stage,dest,files):
    if not dest.exists() and not dest.is_symlink():
        stage.rename(dest)
        return
    # Windows can keep empty texture directories open after rendering.
    empty_package_dirs(dest,files)
    created={}
    try:
        for src in stage.rglob('*'):
            if not src.is_file():continue
            out=dest/src.relative_to(stage)
            safe_dir(dest,out.parent)
            with src.open('rb') as reader,out.open('xb') as writer:
                try:
                    shutil.copyfileobj(reader,writer,1024*1024)
                finally:
                    writer.close()
                    created[out]=signature(out)
    except Exception:
        for out,stamp in created.items():
            try:
                if out.resolve()==out and signature(out)==stamp:out.unlink()
            except OSError:pass
        raise
    shutil.rmtree(stage,ignore_errors=True)

def fetch(n,folder,report,cancel,preview=False,progress=None):
    repo,slug,rev=info(n)
    report('Reading package · '+slug)
    files=[x for x in listing(n) if '/.thumbs/' not in x['path']]
    root=rootfile(files)
    if preview:
        files=[f for f in files if f['path'].lower().endswith(('.usd','.usda','.usdc','.usdz'))]
    total=sum(f['size'] for f in files)
    if total>4*1024**3:raise ValueError('Larger than 4 GiB')
    if preview and total>250000000:raise ValueError('Preview over 250 MB. Download the asset first.')
    Path(folder).mkdir(exist_ok=True,parents=True)
    dest=Path(folder)/n
    main=Path(*root.split('/')[1:])
    if dest.exists():
        if (dest/main).is_file():return str(dest/main)
        empty_package_dirs(dest,files)
    stage=Path(tempfile.mkdtemp(dir=folder,prefix='.asset-'))
    try:
        known={}
        completed=0
        for i,f in enumerate(files):
            if cancel.is_set():raise InterruptedError('Canceled')
            parts=f['path'].split('/')[1:]
            if any(not t or t.endswith(('.', ' ')) or ':' in t or '\\' in t or Path(t).is_reserved() for t in parts):raise ValueError('Invalid asset path')
            p=stage.joinpath(*parts)
            p.parent.mkdir(parents=True,exist_ok=True)
            key=f.get('oid') or f['path']
            if key in known:
                shutil.copyfile(known[key],p)
            else:
                for attempt in range(3):
                    try:
                        with request(raw(n)+urllib.parse.quote(f['path'])) as r,p.open('wb') as out:
                            while True:
                                if cancel.is_set():raise InterruptedError('Canceled')
                                block=r.read(1048576)
                                if not block:break
                                out.write(block)
                                if progress:progress(completed+out.tell(),total)
                                report(('%s · %.1f / %.1f MB · %d/%d')%('3D' if preview else 'Download',(completed+out.tell())/1e6,total/1e6,i+1,len(files)))
                        if p.stat().st_size!=f['size']:raise OSError('Incomplete file: '+p.name)
                        break
                    except OSError:
                        if attempt==2 or cancel.wait(attempt+1):raise
                known[key]=p
            completed+=f['size']
            if progress:progress(completed,total)
        (stage/'CREDIT.txt').write_text(repo+' / '+slug+'\n'+HF+'datasets/'+repo+'/tree/'+rev+'/'+slug+'\nSee the source package for authorship and license. Preview thumbnails omitted.',encoding='utf8')
        if cancel.is_set():raise InterruptedError('Canceled')
        if not preview:
            stamps={f.relative_to(stage).as_posix():signature(f) for f in stage.rglob('*') if f.is_file()}
        publish_package(stage,dest,files)
        if not preview:remember_package(dest,{key:signature(dest/key) for key in stamps})
        return str(dest/main)
    except Exception:
        shutil.rmtree(stage,ignore_errors=True)
        raise


import math
V=c4d.Vector
BG=V(.16,.165,.173)
TXT=V(.79,.80,.82)
BLUE=V(.52,.72,1)
DARK=V(.115,.118,.124)
def coords(a,msg):
    delta=a.Global2Local() or {'x':0,'y':0}
    return msg[c4d.BFM_INPUT_X]+delta['x'],msg[c4d.BFM_INPUT_Y]+delta['y']

class Area(gui.GeUserArea):
    error=''
    def box(self,x,y,w,h,c):
        self.DrawSetPen(c)
        self.DrawRectangle(int(x),int(y),int(x+w-1),int(y+h-1))
    def text(self,t,x,y,w,col=TXT,bg=BG,center=False):
        if w<10:return
        if self.DrawGetTextWidth(t)>w:
            t=t[:max(1,int(w/4))]
            while t and self.DrawGetTextWidth(t+'…')>w:t=t[:-1]
            t+='…'
        self.DrawSetTextCol(col,bg)
        self.DrawText(t,int(x+(w-self.DrawGetTextWidth(t))/2 if center else x),int(y))
    def DrawMsg(self,x1,y1,x2,y2,msg):
        try:
            self.OffScreenOn()
            self.SetClippingRegion(0,0,self.GetWidth(),self.GetHeight())
            self.box(0,0,self.GetWidth(),self.GetHeight(),BG)
            self.paint(self.GetWidth(),self.GetHeight())
            self.error=''
        except Exception as e:
            self.error=repr(e)
            self.text(str(e),6,6,self.GetWidth()-12)
    def drag(self,msg,fn):
        self.MouseDragStart(c4d.BFM_INPUT_MOUSELEFT,msg[c4d.BFM_INPUT_X],msg[c4d.BFM_INPUT_Y],c4d.MOUSEDRAGFLAGS_DONTHIDEMOUSE)
        try:
            while True:
                r,dx,dy,_=self.MouseDrag()
                if r!=c4d.MOUSEDRAGRESULT_CONTINUE:break
                if dx or dy:fn(dx,dy)
        finally:result=self.MouseDragEnd()
        return result!=c4d.MOUSEDRAGRESULT_ESCAPE and r!=c4d.MOUSEDRAGRESULT_ESCAPE and c4d.MOUSEDRAGRESULT_FINISHED in (r,result)

class SearchLabel(Area):
    def __init__(self,p):
        super().__init__()
        self.panel=p
    def GetMinSize(self):return (self.panel.sidebar,21)
    def paint(self,w,h):
        self.text('Search downloads' if self.panel.sources.active==6 else 'Categories',8,3,w-38,V(.67))
        self.DrawSetPen(TXT)
        self.DrawLine(w-14,12,w-9,17)
        for i in range(12):
            a=i*math.pi/6
            b=(i+1)*math.pi/6
            self.DrawLine(w-17+round(5*math.cos(a)),9+round(5*math.sin(a)),w-17+round(5*math.cos(b)),9+round(5*math.sin(b)))

class ThumbSlider(Area):
    def __init__(self,panel):
        super().__init__()
        self.panel=panel
    def GetMinSize(self):return (152,24)
    def paint(self,w,h):
        y=h//2
        lo,hi=10,w-10
        if hi<=lo:return
        x=lo+round((hi-lo)*(self.panel.tile-MIN_TILE)/(MAX_TILE-MIN_TILE))
        accent=V(.505,.536,.854)
        for a,b,color in [(lo,hi,V(.105)),(lo,x,accent)]:
            if b>a:
                self.box(a,y-2,b-a,5,color)
                for end in (a,b):self.DrawEllipseFill([end,y],[2.5,2.5])
        self.DrawSetPen(accent)
        self.DrawEllipseFill([x,y],[6.5,6.5])
    def set_size(self,value):
        p=self.panel
        value=max(MIN_TILE,min(MAX_TILE,round(value)))
        if p.tile==value:return
        p.tile=value
        p.resize=True
        p.save_tile_at=time.monotonic()+.4
        self.Redraw()
    def at(self,x):
        self.set_size(MIN_TILE+(MAX_TILE-MIN_TILE)*(x-10)/max(1,self.GetWidth()-20))
    dragging=False
    def finish_drag(self):
        if self.dragging:
            self.dragging=False
            self.panel.SetTimer(100)
            self.panel.save_tile_at=time.monotonic()+.3
    def poll(self):
        if not self.dragging:return
        state=c4d.BaseContainer()
        if not self.GetInputState(c4d.BFM_INPUT_MOUSE,c4d.BFM_INPUT_MOUSELEFT,state):
            self.finish_drag()
            return
        self.update_drag(coords(self,state)[0],bool(state[c4d.BFM_INPUT_VALUE]))
    def update_drag(self,x,pressed):
        if not self.dragging:return
        self.at(x-self.grab)
        if not pressed:self.finish_drag()
    def InputEvent(self,msg):
        if (msg[c4d.BFM_INPUT_DEVICE]!=c4d.BFM_INPUT_MOUSE or
            msg[c4d.BFM_INPUT_CHANNEL]!=c4d.BFM_INPUT_MOUSELEFT):return False
        x,_=coords(self,msg)
        if not msg[c4d.BFM_INPUT_VALUE]:
            self.update_drag(x,False)
            return True
        if msg[c4d.BFM_INPUT_DOUBLECLICK]:
            self.finish_drag()
            self.set_size(DEFAULT_TILE)
            return True
        center=10+(self.GetWidth()-20)*(self.panel.tile-MIN_TILE)/(MAX_TILE-MIN_TILE)
        self.grab=x-center if abs(x-center)<=7 else 0
        self.dragging=True
        self.panel.SetTimer(20)
        self.update_drag(x,True)
        return True
    def Message(self,msg,result):
        if msg.GetId()==c4d.BFM_GETCURSORINFO:
            result.SetString(c4d.RESULT_BUBBLEHELP,'Thumbnail size - double-click to reset')
            result.SetInt32(c4d.RESULT_CURSOR,c4d.MOUSE_NORMAL)
            return True
        return super().Message(msg,result)

class Grid(Area):
    def __init__(self,p):
        super().__init__()
        self.panel=p
        self.hover=None
        self.hot=-1
        self.top=0
        self.frame=None
    def GetMinSize(self):return (400,260)
    def Sized(self,w,h):self.panel.resize=True
    def left(self):return self.panel.sidebar
    def rect(self,i):
        p=self.panel
        x0=self.left()+6
        w=self.GetWidth()-x0-9
        h=self.GetHeight()
        x=i%p.cols
        y=i//p.cols
        return x0+x*w//p.cols,y*h//p.rows,(x+1)*w//p.cols-x*w//p.cols,(y+1)*h//p.rows-y*h//p.rows
    @staticmethod
    def metrics(h,n,visible,start):
        track=max(1,h-2)
        size=min(track,max(20,int(track*visible/max(1,n))))
        limit=max(0,n-visible)
        travel=track-size
        top=1+travel*min(limit,max(0,start))/max(1,limit)
        return top,size,travel,limit
    def bar(self,x,h,n,visible,start):
        if n<=visible:return
        self.box(x,1,4,h-2,DARK)
        top,size,_,_=self.metrics(h,n,visible,start)
        self.box(x,round(top),4,size,V(.41))
    def drag_bar(self,msg,y,kind):
        p=self.panel
        h=self.GetHeight()
        if kind=='side':
            n,visible,start=len(p.cats),h//23,self.top
        elif kind=='jobs':
            n,visible,start=len(p.rows_list()),max(1,(h-30)//62),p.offset
        else:
            n,visible,start=math.ceil(len(p.matches)/p.cols),p.rows,p.start//p.cols
        top,size,travel,limit=self.metrics(h,n,visible,start)
        if not limit or not travel:return
        offset=y-top if round(top)<=y<round(top)+size else size*.5
        current=start
        def apply(value):
            nonlocal current
            if value==current:return
            current=value
            if kind=='jobs':p.offset=value
            elif kind=='side':self.top=value
            else:
                p.start=value*p.cols
                p.showpage()
                return
            self.Redraw()
        def follow(pos):
            apply(round(limit*min(1,max(0,(pos-offset-1)/travel))))
        def move(dx,dy):
            state=c4d.BaseContainer()
            if self.GetInputState(c4d.BFM_INPUT_MOUSE,c4d.BFM_INPUT_MOUSELEFT,state):
                follow(coords(self,state)[1])
        follow(y)
        if not self.drag(msg,move):apply(start)
    def paint(self,w,h):
        p=self.panel
        if p.sources.active==6:return self.downloads(w,h)
        left=self.left()
        self.box(0,0,left,h,V(.145))
        self.box(left,0,3,h,DARK)
        self.frame=None
        for j,k in enumerate(p.cats[self.top:self.top+h//23]):
            active=self.top+j==p.cat
            bg=DARK if active else V(.145)
            self.box(2,j*23,left-10,22,bg)
            self.text(pretty(k),9,j*23+3,left-20,BLUE if active else TXT,bg)
        self.bar(left-10,h,len(p.cats),h//23,self.top)
        self.bar(w-6,h,math.ceil(len(p.matches)/p.cols),p.rows,p.start//p.cols)
        for i,n in enumerate(p.page):
            x,y,cw,ch=self.rect(i)
            size=max(1,min(p.tile-12,cw-12,ch-28))
            image_top=y+5+(ch-28-size)//2
            bmp=p.bitmaps.get(n)
            if bmp:
                # BMP_ALLOWALPHA composites against the current pen.
                self.DrawSetPen(BG)
                self.DrawBitmap(bmp,x+(cw-size)//2,image_top,size,size,0,0,bmp.GetBw(),bmp.GetBh(),c4d.BMP_NORMALSCALED|c4d.BMP_ALLOWALPHA)
            else:self.text('Retry' if n in p.failed else 'Loading…',x+5,y+ch//2,cw-10,V(.58),BG,True)
            job=p.active_job(n)
            if job:
                self.box(x+5,y+ch-26,cw-10,3,DARK)
                self.box(x+5,y+ch-26,max(2,int((cw-10)*job.fraction)),3,BLUE)
            chosen=n in p.marked if p.marked else n==p.selected
            self.text(label(n),x+6,image_top+size+2,cw-12,BLUE if chosen else TXT,BG,True)
            if n==self.hover:
                for j in range(len(TOOLS)):
                    self.icon(x+(cw-24*len(TOOLS))//2+j*24,y+4,j,n,j==self.hot)
            elif n in p.stars:self.icon(x+4,y+4,0,n,False)
            if chosen:
                self.frame=(x+1,y+1,cw-2,ch-2)
                self.box(x+1,y+1,cw-2,1,BLUE)
                self.box(x+1,y+ch-2,cw-2,1,BLUE)
                self.box(x+1,y+1,1,ch-2,BLUE)
                self.box(x+cw-2,y+1,1,ch-2,BLUE)
        if not p.page:self.text('No matching models',left+18,15,w-left-24)
    def icon(self,x,y,j,n,hot):
        k,_,paths=TOOLS[j]
        if k==113 and self.panel.active_job(n):paths=[(3,3,13,13),(3,13,13,3)]
        self.box(x,y,24,23,V(.25,.29,.36) if hot else DARK)
        self.DrawSetPen(V(1,.73,.32) if j==0 and n in self.panel.stars else BLUE if hot else TXT)
        for path in paths:
            for a in range(0,len(path)-2,2):
                self.DrawLine(x+4+path[a],y+3+path[a+1],x+4+path[a+2],y+3+path[a+3])
    def downloads(self,w,h):
        p=self.panel
        items=p.rows_list()
        visible=max(1,(h-30)//62)
        p.offset=max(0,min(p.offset,len(items)-visible))
        self.box(0,0,w,27,DARK)
        self.text('Downloads   /   %d'%len(items),10,5,w-200,TXT,DARK)
        self.text('Up to 3 at once',w-160,5,148,TXT,DARK,True)
        if not items:self.text('No downloads found',12,47,w-24)
        for i,j in enumerate(items[p.offset:p.offset+visible]):
            y=29+i*62
            self.box(0,y+60,w-10,1,DARK)
            self.text(label(j.n),10,y+3,w-350,TXT)
            self.text(j.state,w-335,y+3,140,BLUE)
            self.text(j.detail or str(j.folder),10,y+26,w-210,V(.62))
            if j.active():
                self.box(10,y+50,w-220,3,DARK)
                self.box(10,y+50,max(2,int((w-220)*j.fraction)),3,BLUE)
                self.text('%d%%'%int(100*j.fraction),w-192,y+17,72,TXT,BG,True)
            elif j.folder.is_dir():self.text('Folder',w-192,y+17,72,BLUE,BG,True)
            action='Cancel' if j.active() else 'Retry' if j.state in ('Failed','Canceled') else 'Delete…'
            if p.deleting and p.deleting[0] is j:action='Checking…'
            self.box(w-109,y+11,94,30,DARK)
            self.text(action,w-109,y+17,94,V(1,.58,.53) if action.startswith('Delete') else TXT,DARK,True)
        self.bar(w-7,h,len(items),visible,p.offset)
    def download_input(self,msg,x,y):
        p=self.panel
        items=p.rows_list()
        visible=max(1,(self.GetHeight()-30)//62)
        ch=msg[c4d.BFM_INPUT_CHANNEL]
        if ch==c4d.BFM_INPUT_MOUSEWHEEL:
            p.offset=max(0,min(max(0,len(items)-visible),p.offset+(-2 if msg[c4d.BFM_INPUT_VALUE]>0 else 2)))
            self.Redraw()
        elif ch==c4d.BFM_INPUT_MOUSELEFT and msg[c4d.BFM_INPUT_VALUE] and not msg[c4d.BFM_INPUT_DOUBLECLICK]:
            w=self.GetWidth()
            if x>=w-10:
                self.drag_bar(msg,y,'jobs')
                return True
            idx=int((y-29)//62)
            if 0<=idx<visible and p.offset+idx<len(items) and 11<=(y-29)%62<41:
                j=items[p.offset+idx]
                if w-109<=x<w-15:p.disk_action(j)
                elif w-192<=x<w-120 and not j.active() and j.folder.is_dir():show_folder(j.folder)
        return True
    def on_title(self,i,y):
        _,b,w,h=self.rect(i)
        size=max(1,min(self.panel.tile-12,w-12,h-28))
        return b+5+(h-28-size)//2+size<=y<b+h
    def hit(self,x,y):
        if x<self.left()+4 or x>=self.GetWidth()-9 or y<0 or y>=self.GetHeight():return None,-1
        for i,n in enumerate(self.panel.page):
            a,b,w,h=self.rect(i)
            if a<=x<a+w and b<=y<b+h:
                j=int((x-a-(w-24*len(TOOLS))//2)//24)
                return n,j if 0<=j<len(TOOLS) and b+4<=y<b+27 else -1
        return None,-1
    def track(self,x,y):
        n,j=self.hit(x,y)
        if (n,j)!=(self.hover,self.hot):
            self.hover,self.hot=n,j
            self.Redraw()
    def Message(self,msg,result):
        if msg.GetId()==c4d.BFM_GETCURSORINFO:
            x,y=coords(self,msg)
            self.track(x,y)
            if abs(x-self.left())<4:
                result.SetInt32(c4d.RESULT_CURSOR,getattr(c4d,'MOUSE_HSIZE',c4d.MOUSE_NORMAL))
                result.SetString(c4d.RESULT_BUBBLEHELP,'Drag to resize categories')
                return True
            if self.hover in self.panel.page and self.on_title(self.panel.page.index(self.hover),y):
                result.SetString(c4d.RESULT_BUBBLEHELP,'Drag name to Objects / Drag image to viewport')
                result.SetInt32(c4d.RESULT_CURSOR,c4d.MOUSE_NORMAL)
                return True
            if self.hot>=0:
                result.SetString(c4d.RESULT_BUBBLEHELP,'Cancel' if TOOLS[self.hot][0]==113 and self.panel.active_job(self.hover) else TOOLS[self.hot][1])
                result.SetInt32(c4d.RESULT_CURSOR,c4d.MOUSE_NORMAL)
                return True
        return super().Message(msg,result)
    def drag_objects(self,msg,n):
        p=self.panel
        if p.busy:return
        import uuid
        doc=documents.GetActiveDocument()
        source=documents.BaseDocument()
        token='SimReady_'+uuid.uuid4().hex
        marker=c4d.BaseObject(c4d.Onull)
        marker.SetName(token)
        source.InsertObject(marker)
        # The Object Manager copies the temporary null at the exact drop position.
        # A canceled drag or an unrelated destination must never start a download.
        try:
            self.HandleMouseDrag(msg,c4d.DRAGTYPE_ATOMARRAY,[marker],0)
        except (TypeError,RuntimeError) as ex:
            p.SetString(121,'Objects drag unavailable: '+str(ex))
            return
        slot=take_drop(doc,token)
        if slot is None or doc!=documents.GetActiveDocument():return
        names=[item for item in p.matches if item in p.marked] if n in p.marked else [n]
        p.enqueue(114,names,slot=slot)
    def drag_asset(self,msg,n,x,y):
        p=self.panel
        doc=documents.GetActiveDocument()
        moved=False
        dxsum=dysum=0
        def move(dx,dy):
            nonlocal moved,dxsum,dysum
            dxsum+=dx
            dysum+=dy
            if not moved and math.hypot(dxsum,dysum)>=6:
                moved=True
                p.SetString(121,'Busy · wait for the current task' if p.busy else 'Drop in the active viewport')
        ok=self.drag(msg,move)
        self.last_drag=(ok,round(dxsum),round(dysum))
        if not ok:
            if moved and not p.busy:p.SetString(121,'Drag canceled')
            return
        try:
            view=doc.GetActiveBaseDraw()
            win=view.GetEditorWindow()
            state=c4d.BaseContainer()
            if not win.BfGetInputState(c4d.BFM_INPUT_MOUSE,c4d.BFM_INPUT_MOUSELEFT,state):
                raise RuntimeError('No pointer')
            gx,gy=win.Local2Global()
            vx,vy=win.Local2Screen()
            u,v=state[c4d.BFM_INPUT_X]-gx,state[c4d.BFM_INPUT_Y]-gy
            origin=self.Local2Screen()
            sx,sy=vx+u,vy+v
            lx,ly=sx-origin['x'],sy-origin['y']
            self.last_drag+=(round(u),round(v),round(lx),round(ly))
            if not moved or math.hypot(lx-x,ly-y)<6:return
            if p.busy:
                p.SetString(121,'Busy · wait for the current task')
                return
            if doc!=documents.GetActiveDocument() or state[c4d.BFM_INPUT_VALUE]:
                p.SetString(121,'Drag canceled')
                return
            frame=view.GetFrame()
            blocked=(-4<=lx<self.GetWidth()+4 and -85<=ly<self.GetHeight()+33)
            if p.popup.IsOpen():
                area=p.popup.view
                corner=area.Local2Screen()
                blocked |= (-4<=sx-corner['x']<area.GetWidth()+4 and
                            -85<=sy-corner['y']<area.GetHeight()+33)
            if blocked or not (frame['cl']<=u<=frame['cr'] and frame['ct']<=v<=frame['cb']):
                p.SetString(121,'Drop on an uncovered part of the active viewport')
                return
        except (AttributeError,RuntimeError,TypeError,KeyError,ValueError) as exc:
            self.last_drag+=(str(exc),)
            if moved:p.SetString(121,'Viewport unavailable · use the import arrow')
            return
        p.SetString(121,'')
        p.action(114,n)

    def InputEvent(self,msg):
        if msg[c4d.BFM_INPUT_DEVICE]!=c4d.BFM_INPUT_MOUSE:return False
        x,y=coords(self,msg)
        p=self.panel
        if p.sources.active==6:return self.download_input(msg,x,y)
        left=self.left()
        ch=msg[c4d.BFM_INPUT_CHANNEL]
        if ch==c4d.BFM_INPUT_MOUSEWHEEL:
            d=-1 if msg[c4d.BFM_INPUT_VALUE]>0 else 1
            if x<left:
                self.top=max(0,min(self.top+3*d,len(p.cats)-self.GetHeight()//23))
                self.Redraw()
            else:p.flip(d)
            return True
        if ch!=c4d.BFM_INPUT_MOUSELEFT or not msg[c4d.BFM_INPUT_VALUE]:return False
        if left-4<=x<left+4:
            base=p.sidebar
            def adjust(dx,dy):
                nonlocal base
                base+=dx
                p.sidebar=int(max(116,min(330,self.GetWidth()-265,base)))
                self.Redraw()
            self.drag(msg,adjust)
            p.LayoutChanged(210)
            p.resize=True
            p.persist()
            return True
        if left-13<=x<left-4 or x>=self.GetWidth()-9:
            self.drag_bar(msg,y,'side' if x<left else 'grid')
            return True
        if 0<=x<left:
            idx=self.top+int(y//23)
            if 0<=idx<len(p.cats):p.cat=idx;p.filter()
            return True
        for i,n in enumerate(p.page):
            a,b,w,h=self.rect(i)
            if a<=x<a+w and b<=y<b+h:
                _,j=self.hit(x,y)
                q=msg[c4d.BFM_INPUT_QUALIFIER]
                if n==self.hover and j>=0:
                    if not msg[c4d.BFM_INPUT_DOUBLECLICK]:
                        if n not in p.marked:p.marked={n};p.anchor=n
                        p.selected=n
                        p.Command(TOOLS[j][0],msg)
                elif q & c4d.QSHIFT and p.anchor in p.matches:
                    lo,hi=sorted((p.matches.index(p.anchor),p.matches.index(n)))
                    if not q & c4d.QCTRL:p.marked.clear()
                    p.marked.update(p.matches[lo:hi+1])
                    p.selected=n
                elif q & c4d.QCTRL:
                    p.marked.symmetric_difference_update([n])
                    p.anchor=n
                    p.selected=n if n in p.marked else next(iter(p.marked),None)
                else:
                    if n not in p.marked:p.marked={n}
                    p.anchor=p.selected=n
                    self.Redraw()
                    if msg[c4d.BFM_INPUT_DOUBLECLICK]:p.open_view()
                    elif self.on_title(i,y):self.drag_objects(msg,n)
                    else:
                        self.last_drag=None
                        self.drag_asset(msg,n,x,y)
                        if self.last_drag and self.last_drag[0] and math.hypot(*self.last_drag[1:3])<6:p.marked={n}
                self.Redraw()
                p.labels()
                return True
        return False

TOOLS=[
(109,'Favorite',[(8,0,10,5,16,6,12,10,13,16,8,13,3,16,4,10,0,6,6,5,8,0)]),
(113,'Download',[(8,0,8,11),(3,6,8,11,13,6),(1,11,1,16,15,16,15,11)]),
(114,'Import into scene',[(0,8,11,8),(6,3,11,8,6,13),(10,0,16,0,16,16,10,16)])]
class Tabs(Area):
    def __init__(self,items,callback,active=0):
        super().__init__()
        self.items=items
        self.callback=callback
        self.active=active
        self.enabled=True
        self.hover=-1
    def track(self,x,y):
        idx=-1
        for i,(_,width) in enumerate(self.items):
            if 0<=x<width and 0<=y<self.GetHeight():idx=i;break
            x-=width
        if idx!=self.hover:self.hover=idx;self.Redraw()
    def GetMinSize(self):return (sum(w for _,w in self.items),26)
    def paint(self,w,h):
        x=0
        for i,(title,width) in enumerate(self.items):
            selected=self.enabled and i==self.active
            fill=V(.22,.26,.34) if selected else BG
            if not selected and i==self.hover:
                fill=V(.20)
                self.box(x,0,width,h,fill)
            if selected:
                self.box(x,0,width,h,fill)
                self.box(x,h-2,width,2,BLUE)
            self.text(title,x+3,(h-self.DrawGetFontHeight())//2,width-6,
                      BLUE if selected else TXT if self.enabled else V(.43),fill,True)
            x+=width
    def InputEvent(self,msg):
        if not self.enabled or msg[c4d.BFM_INPUT_DEVICE]!=c4d.BFM_INPUT_MOUSE or msg[c4d.BFM_INPUT_CHANNEL]!=c4d.BFM_INPUT_MOUSELEFT or not msg[c4d.BFM_INPUT_VALUE]:return False
        x,y=coords(self,msg)
        if x<0 or y<0 or y>=self.GetHeight():return False
        for i,(_,width) in enumerate(self.items):
            if x<width:
                if i!=self.active:self.callback(i)
                return True
            x-=width
        return False

# Windows offscreen OpenGL 1.1. The context lives only on a dedicated thread.
from array import array
def software_clay(mesh,w,h,zoom,yaw,pitch):
    # Bottom-up RGB, same projection as the Windows renderer.
    from math import sin, cos, ceil
    cy,sy,cp,sp=cos(yaw),sin(yaw),cos(pitch),sin(pitch)
    scale=min(w,h)*.715*zoom
    pixels=bytearray((41,42,44))*(w*h)
    depth=[-math.inf]*(w*h)
    shades=[bytes((c,c,c)) for c in range(256)]
    def vertex(nx,ny,nz,x,y,z):
        x,z=cy*x+sy*z,cy*z-sy*x
        y,z=cp*y-sp*z,sp*y+cp*z
        nx,nz=cy*nx+sy*nz,cy*nz-sy*nx
        ny,nz=cp*ny-sp*nz,sp*ny+cp*nz
        if nz<0:nx,ny,nz=-nx,-ny,-nz
        value=57+118*max(0,-.49*nx+.69*ny+.53*nz)+66*max(0,.94*nx+.28*ny+.17*nz)
        return x*scale+w*.5-.5,y*scale+h*.5-.5,z,value
    for data in mesh:
        for i in range(0,len(data),18):
            ax,ay,az,ac=vertex(*data[i:i+6])
            bx,by,bz,bc=vertex(*data[i+6:i+12])
            cx,cyy,cz,cc=vertex(*data[i+12:i+18])
            dx,dy,ex,ey=bx-ax,by-ay,cx-ax,cyy-ay
            det=dx*ey-dy*ex
            if abs(det)<1e-10:continue
            du,dv=ey/det,-dy/det
            left=max(0,ceil(min(ax,bx,cx)))
            right=min(w,math.floor(max(ax,bx,cx))+1)
            if left>=right:continue
            for row in range(max(0,ceil(min(ay,by,cyy))),min(h,math.floor(max(ay,by,cyy))+1)):
                u=((left-ax)*ey-(row-ay)*ex)/det
                v=((row-ay)*dx-(left-ax)*dy)/det
                index=row*w+left
                for j in range(index,index+right-left):
                    if u>=-1e-8 and v>=-1e-8 and u+v<=1.00000001:
                        z=az+u*(bz-az)+v*(cz-az)
                        if z>depth[j]:
                            depth[j]=z
                            pixels[3*j:3*j+3]=shades[min(255,max(0,int(ac+u*(bc-ac)+v*(cc-ac))))]
                    u+=du
                    v+=dv
    return pixels

def clay_frame(mesh,w,h,zoom,yaw,pitch):
    if sys.platform == 'darwin':
        return software_clay(mesh,w,h,zoom,yaw,pitch)
    import ctypes as ct
    import struct
    P,I,U,F,D=ct.c_void_p,ct.c_int,ct.c_uint,ct.c_float,ct.c_double
    gd=ct.WinDLL('gdi32')
    gl=ct.WinDLL('opengl32')
    def api(lib,name,ret,*types):
        fn=getattr(lib,name)
        fn.restype=ret
        fn.argtypes=list(types)
        return fn
    dc=api(gd,'CreateCompatibleDC',P,P)(None)
    if not dc:raise RuntimeError('No bitmap context')
    bmp=rc=prev=None
    select=api(gd,'SelectObject',P,P,P)
    bind=api(gl,'wglMakeCurrent',I,P,P)
    try:
        header=ct.create_string_buffer(struct.pack('<IiiHHIIiiII',40,w,h,1,32,0,0,0,0,0,0))
        ptr=P()
        bmp=api(gd,'CreateDIBSection',P,P,P,U,P,P,U)(dc,header,0,ct.byref(ptr),None,0)
        if not bmp:raise RuntimeError('Bitmap allocation failed')
        prev=select(dc,bmp)
        desc=(ct.c_ubyte*40)()
        struct.pack_into('<HHI',desc,0,40,1,0x28)
        desc[9]=32
        desc[23]=24
        fmt=api(gd,'ChoosePixelFormat',I,P,P)(dc,desc)
        if not fmt or not api(gd,'SetPixelFormat',I,P,I,P)(dc,fmt,desc):raise RuntimeError('No OpenGL bitmap format')
        rc=api(gl,'wglCreateContext',P,P)(dc)
        if not rc or not bind(dc,rc):raise RuntimeError('No OpenGL context')
        def call(name,types,*args):api(gl,'gl'+name,None,*types)(*args)
        def vec(*v):return (F*4)(*v)
        call('Viewport',[I]*4,0,0,w,h)
        call('ClearColor',[F]*4,.16,.165,.173,1)
        call('Clear',[U],0x4100)
        call('Enable',[U],0xB71)
        call('MatrixMode',[U],0x1701)
        r=min(w,h)*.715*zoom
        call('Ortho',[D]*6,-w/(2*r),w/(2*r),-h/(2*r),h/(2*r),-4.,4.)
        call('MatrixMode',[U],0x1700)
        call('Enable',[U],0xB50)
        call('LightModeli',[U,I],0xB52,1)
        call('LightModelfv',[U,P],0xB53,vec(.33,.33,.33,1))
        for i,(x,y,z,k) in enumerate([(-.55,.78,.6,.68),(.85,.25,.15,.32),(.2,.6,-.8,.52)]):
            call('Enable',[U],0x4000+i)
            for key,value in [(0x1203,vec(x,y,z,0)),(0x1201,vec(k,k,k,1)),(0x1202,vec(k,k,k,1))]:
                call('Lightfv',[U,U,P],0x4000+i,key,value)
        for key,value in [(0x1200,.68),(0x1201,.76),(0x1202,.14)]:
            call('Materialfv',[U,U,P],0x408,key,vec(value,value,value,1))
        call('Materialf',[U,U,F],0x408,0x1601,34)
        call('Rotatef',[F]*4,math.degrees(pitch),1,0,0)
        call('Rotatef',[F]*4,math.degrees(yaw),0,1,0)
        for data in mesh:
            if not data:continue
            if data.itemsize!=4 or len(data)%18:raise ValueError('Invalid vertices')
            call('InterleavedArrays',[U,I,P],0x2A25,0,data.buffer_info()[0])
            call('DrawArrays',[U,I,I],4,0,len(data)//6)
        call('PixelStorei',[U,I],0xD05,1)
        pixels=bytearray(w*h*3)
        call('ReadPixels',[I,I,I,I,U,U,P],0,0,w,h,0x1907,0x1401,(ct.c_ubyte*len(pixels)).from_buffer(pixels))
        if api(gl,'glGetError',U)():raise RuntimeError('OpenGL draw failed')
        return pixels
    finally:
        if rc:
            bind(None,None)
            api(gl,'wglDeleteContext',I,P)(rc)
        if prev:select(dc,prev)
        if bmp:api(gd,'DeleteObject',I,P)(bmp)
        api(gd,'DeleteDC',I,P)(dc)

def make_buffers(g):
    parts=g.GetChildren()
    total=sum(o.GetPolygonCount() for o in parts)
    if not total:raise ValueError('No surfaces found')
    corners=[]
    for o in parts:
        m=o.GetMl()
        r,c=o.GetRad(),o.GetMp()
        for i in range(8):
            v=m*(c+V(r.x if i&1 else -r.x,r.y if i&2 else -r.y,r.z if i&4 else -r.z))
            corners.append((v.x,v.y,v.z))
    bounds=[(min(ax),max(ax)) for ax in zip(*corners)]
    size=max(b-a for a,b in bounds) or 1
    origin=V(*[(a+b)*.5 for a,b in bounds])
    buffers=[]
    for obj in parts:
        m=obj.GetMl()
        points=[(m*v-origin)/size for v in obj.GetAllPoints()]
        if not points:continue
        normal_matrix=~m
        normals=obj.CreatePhongNormals() if obj.GetTag(c4d.Tphong) else None
        data=array('f')
        for idx,face in enumerate(obj.GetAllPolygons()):
            a,b,c,d=face.a,face.b,face.c,face.d
            v=points[a]
            normal=(points[b]-v).Cross(points[c]-v).GetNormalized()
            vertices=[]
            for i,j in enumerate((a,b,c,d) if c!=d else (a,b,c)):
                pt=points[j]
                n=normal
                if normals:
                    local=normals[idx*4+i]
                    n=V(local.Dot(normal_matrix.v1),local.Dot(normal_matrix.v2),local.Dot(normal_matrix.v3)).GetNormalized()
                    if n.Dot(normal)<0:n=-n
                    if n.GetLengthSquared()<.01:n=normal
                vertices.append((n.x,n.y,n.z,pt.x,pt.y,pt.z))
            for j in ((0,1,2,0,2,3) if c!=d else (0,1,2)):
                data.extend(vertices[j])
        if data:buffers.append(data)
    if not buffers:raise ValueError('Empty model')
    return buffers,[],total

def render_mesh(g):
    if sum(o.GetPolygonCount() for o in g.GetChildren())<=250000:
        return make_buffers(g)
    parts=g.GetChildren()
    total=sum(o.GetPolygonCount() for o in parts)
    if not total:raise ValueError('No surfaces found')
    # Cluster close vertices on an isolated copy. No edits to source polygons.
    corners=[]
    for o in parts:
        m=o.GetMl()
        r,c=o.GetRad(),o.GetMp()
        for i in range(8):
            v=m*(c+V(r.x if i&1 else -r.x,r.y if i&2 else -r.y,r.z if i&4 else -r.z))
            corners.append((v.x,v.y,v.z))
    bounds=[(min(ax),max(ax)) for ax in zip(*corners)]
    size=max(b-a for a,b in bounds) or 1
    ox,oy,oz=[(a+b)*.5 for a,b in bounds]
    detail=112 if total<800000 else 82
    pts,faces=[],[]
    for part in parts:
        m=part.GetMl()
        remap=[]
        cells={}
        for pt in part.GetAllPoints():
            v=m*pt
            x,y,z=(v.x-ox)/size,(v.y-oy)/size,(v.z-oz)/size
            if detail:
                slot=(int((x+1)*detail),int((y+1)*detail),int((z+1)*detail))
                idx=cells.get(slot)
                if idx is not None:
                    remap.append(idx)
                    continue
                cells[slot]=len(pts)
            remap.append(len(pts))
            pts.append((x,y,z))
        seen=set()
        for f in part.GetAllPolygons():
            a,b,c,d=remap[f.a],remap[f.b],remap[f.c],remap[f.d]
            if a==b or b==c or a==c:
                if d==a or d==c or a==c and b==d:continue
                if a==c:a,b,c=b,a,d
                else:b,c=c,d
                d=c
            if d in (a,b):d=c
            if detail:
                key=tuple(sorted((a,b,c,d)))
                if key in seen:continue
                seen.add(key)
            faces.append((a,b,c,d))
    if not faces:raise ValueError('No visible surfaces in preview')
    data=array('f')
    for i,j,k,l in faces:
        a,b,c=V(*pts[i]),V(*pts[j]),V(*pts[k])
        normal=(b-a).Cross(c-a).GetNormalized()
        direction=(normal.x,normal.y,normal.z)
        for index in ((i,j,k,i,k,l) if l!=k else (i,j,k)):
            data.extend(direction+pts[index])
    return [data],[],total


class View(Area):
    def __init__(self):
        super().__init__()
        self.bmp=None
        self.pts=[]
        self.render_pool=ThreadPoolExecutor(max_workers=1)
        self.frame=None
        self.job=None
        self.key=None
        self.moving=0
        self.fault=''
        self.reset()
    def GetMinSize(self):return (270,260)
    def reset(self):
        self.zoom=1.
        self.panx=self.pany=0
        self.yaw=-.59
        self.pitch=.32
    def paint(self,w,h):
        if not self.pts:
            if self.bmp:
                size=int(min(w,h)*self.zoom)
                # BMP_ALLOWALPHA composites against the current pen.
                self.DrawSetPen(BG)
                self.DrawBitmap(self.bmp,int((w-size)/2+self.panx),int((h-size)/2+self.pany),size,size,0,0,self.bmp.GetBw(),self.bmp.GetBh(),c4d.BMP_NORMALSCALED|c4d.BMP_ALLOWALPHA)
            else:self.text('Preview unavailable',10,h//2,w-20,TXT,BG,True)
            return
        if self.frame:
            bmp=self.frame
            self.DrawBitmap(bmp,0,0,w,h,0,0,bmp.GetBw(),bmp.GetBh(),c4d.BMP_NORMALSCALED)
        else:self.text(self.fault or 'Rendering clay…',10,h//2,w-20,TXT,BG,True)

    def tick(self):
        if not self.pts or self.fault:return
        if self.job:
            if not self.job.done():return
            try:
                pixels=memoryview(self.job.result())
                w,h=self.key[:2]
                bmp=c4d.bitmaps.BaseBitmap()
                if bmp.Init(w,h,24)!=c4d.IMAGERESULT_OK:raise RuntimeError('Bitmap allocation failed')
                stride=w*3
                for y in range(h):
                    bmp.SetPixelCnt(0,h-1-y,w,pixels[y*stride:(y+1)*stride],3,c4d.COLORMODE_RGB,c4d.PIXELCNT_0)
                self.frame=bmp
            except Exception as ex:
                self.fault=str(ex)
                self.frame=None
            self.job=None
            self.Redraw()
            if self.fault:return
        w,h=self.GetWidth(),self.GetHeight()
        if min(w,h)<2:return
        moving=time.monotonic()<self.moving
        factor=min(1 if moving else 2,(540 if moving else 1560)/max(w,h))
        if sys.platform == 'darwin':
            factor=min(factor,(240 if moving else 640)/max(w,h))
        key=(max(2,int(w*factor)),max(2,int(h*factor)),self.zoom,self.yaw,self.pitch)
        if self.key!=key:
            self.key=key
            self.job=self.render_pool.submit(clay_frame,self.pts,*key)
    def move(self,dx,dy):
        if self.pts:
            self.yaw+=dx*.012
            self.pitch=max(-1.55,min(1.55,self.pitch+dy*.012))
            self.moving=time.monotonic()+.14
            self.tick()
            return
        else:
            self.panx+=dx
            self.pany+=dy
        self.Redraw()
    def InputEvent(self,msg):
        if msg[c4d.BFM_INPUT_DEVICE]!=c4d.BFM_INPUT_MOUSE:return False
        ch=msg[c4d.BFM_INPUT_CHANNEL]
        if ch==c4d.BFM_INPUT_MOUSEWHEEL:
            self.zoom=max(.2,min(6,self.zoom*(1.14 if msg[c4d.BFM_INPUT_VALUE]>0 else 1/1.14)))
            self.moving=time.monotonic()+.14
            self.Redraw()
            return True
        if ch==c4d.BFM_INPUT_MOUSELEFT and msg[c4d.BFM_INPUT_VALUE]:
            if msg[c4d.BFM_INPUT_DOUBLECLICK]:self.reset();self.Redraw()
            else:self.drag(msg,self.move)
            return True
        return False

class Popup(gui.GeDialog):
    def __init__(self,owner):
        super().__init__()
        self.owner=owner
        self.n=''
        self.view=View()
    def build(self,g):
        panel=self.owner
        panel.intent=112
        panel.cancel.clear()
        panel.busy=True
        self.SetString(302,'Building clay preview…')
        self.SetString(303,'Cancel')
        panel.pool.submit(panel.prepare_mesh,self.n,g)
    def apply_mesh(self,data):
        self.view.pts,self.view.faces,self.view.full_count=data
        self.SetTimer(24)
        self.view.tick()
        self.SetString(302,'')
        self.SetString(303,'Image')
        self.SetTitle(label(self.n)+'  ·  Clay Preview')
        self.view.Redraw()
    def Timer(self,msg):
        self.view.tick()
    def release(self):
        if self.IsOpen():self.SetTimer(0)
        if self.view.job:self.view.job.cancel()
        self.view.job=self.view.key=self.view.frame=None
        self.view.fault=''
        self.view.moving=0
        self.view.pts=[]
        self.view.faces=[]
    def CreateLayout(self):
        self.AddUserArea(301,c4d.BFH_SCALEFIT|c4d.BFV_SCALEFIT)
        self.AttachUserArea(self.view,301)
        self.GroupBegin(304,c4d.BFH_SCALEFIT,2,1)
        self.AddStaticText(302,c4d.BFH_SCALEFIT,name='Preview')
        self.AddButton(303,c4d.BFH_RIGHT,name='3D')
        self.GroupEnd()
        return True
    def present(self,n,bmp):
        self.release()
        self.n=n
        self.view.bmp=bmp
        self.view.pts=[]
        self.view.reset()

        if not self.IsOpen():self.Open(c4d.DLG_TYPE_ASYNC,defaultw=570,defaulth=595)
        self.SetTitle(label(n)+'  ·  Preview')
        self.SetString(302,'')
        self.SetString(303,('Open 3D' if self.owner.local(n,True) else 'Load 3D'))
        self.view.Redraw()
    def Command(self,id,msg):
        if id==303:
            if self.owner.busy and self.owner.intent==112:self.owner.cancel.set()
            elif self.view.pts:self.present(self.n,self.view.bmp)
            elif not self.owner.busy:self.owner.action(112,self.n)
        return True
    def DestroyWindow(self):
        self.release()
        if self.owner.busy and self.owner.intent==112:self.owner.cancel.set()
    def Message(self,msg,result):
        if msg.GetId()==c4d.BFM_INPUT and msg[c4d.BFM_INPUT_DEVICE]==c4d.BFM_INPUT_KEYBOARD and msg[c4d.BFM_INPUT_CHANNEL]==c4d.KEY_ESC:
            self.Close()
            return True
        return super().Message(msg,result)


class Transfer:
    def __init__(self,n,target,mode='Saved'):
        self.n,self.target,self.state=n,target,mode
        self.folder=target/n
        self.stop=threading.Event()
        self.detail=''
        self.fraction=0.
        self.importing=False
        self.source=None
        self.path=None
    def active(self):return self.state in ('Queued','Downloading','Canceling','Waiting for import')
    def progress(self,done,total):self.fraction=done/max(1,total)
    def run(self):
        def report(msg):self.detail=msg
        if self.stop.is_set():raise InterruptedError('Canceled')
        if self.path:return self.path
        if not self.source:return fetch(self.n,self.target,report,self.stop,False,self.progress)
        self.target.mkdir(parents=True,exist_ok=True)
        stage=Path(tempfile.mkdtemp(dir=self.target,prefix='.copy-'))
        try:
            source=self.source
            files=[f for f in source.rglob('*') if f.is_file()]
            total=sum(f.stat().st_size for f in files)
            done=0
            for f in files:
                if not f.resolve().is_relative_to(source.resolve()):raise ValueError('External file in package')
                dst=stage/f.relative_to(source)
                dst.parent.mkdir(exist_ok=True,parents=True)
                with f.open('rb') as src,dst.open('xb') as out:
                    while True:
                        if self.stop.is_set():raise InterruptedError('Canceled')
                        block=src.read(1048576)
                        if not block:break
                        out.write(block)
                        done+=len(block)
                        self.progress(done,total)
                        report('Copying · %.1f / %.1f MB'%(done/1e6,total/1e6))
            if self.stop.is_set():raise InterruptedError('Canceled')
            stage.rename(self.folder)
            original=receipt_path(source)
            if original.exists():
                keys=json.loads(original.read_text('utf8'))
                remember_package(self.folder,{f.relative_to(self.folder).as_posix():signature(f) for f in self.folder.rglob('*') if f.is_file() and f.relative_to(self.folder).as_posix() in keys})
            return str(self.folder/self.relative)
        finally:
            if stage.exists():shutil.rmtree(stage,ignore_errors=True)

MIN_TILE, DEFAULT_TILE, MAX_TILE = 88, 122, 280

def grid_layout(width,height,tile,count,first,focus=None):
    cols=max(1,width//tile)
    rows=max(1,height//(tile+16))
    last=max(0,(count+cols-1)//cols-rows)
    top=min(last,max(0,first//cols))
    if focus is not None and 0<=focus<count:
        row=focus//cols
        top=max(row-rows+1,min(top,row))
    return cols,rows,top*cols

class Panel(gui.GeDialog):
    def __init__(self):
        super().__init__()
        self.cols,self.rows,self.start=6,3,0
        self.cat=0
        self.cats=CATS
        self.sources=Tabs([('All Models',82),('NVIDIA',68),('SimReady Central',127),('Partners',75),('Favorites',78),('Local Models',98),('Downloads',93)],self.select_source)
        self.grid=Grid(self)
        self.slider=ThumbSlider(self)
        self.sidebar=196
        self.tile=DEFAULT_TILE
        self.save_tile_at=None
        self.startup=STARTUP_ON.exists()
        self.split=True
        self.materials=True
        self.searchlabel=SearchLabel(self)
        self.popup=Popup(self)
        self.resize=True
        self.page=[]
        self.matches=NAMES
        self.selected=NAMES[0]
        self.bitmaps={}
        self.failed=set()
        self.cache=cache_dir(documents.GetActiveDocument())
        self.marked=set()
        self.anchor=None
        self.jobs={}
        self.download_pool=ThreadPoolExecutor(max_workers=3)
        self.deleting=None
        self.offset=0
        self.pending=set()
        self.events=queue.Queue()
        self.pool=ThreadPoolExecutor(max_workers=3)
        self.busy=False
        self.cancel=threading.Event()
        self.ready={}
        self.stars=set()
        self.folder=''
        self.cm=True
        self.project=True
        self.target=None
        try:
            prefs=json.loads((DATA/'prefs.json').read_text('utf8'))
            self.sidebar=max(116,min(330,int(prefs.get('sidebar',196))))
            self.split=bool(prefs.get('split',True))
            self.materials=bool(prefs.get('materials',True))
            self.stars=set(prefs['stars'])
            self.folder=prefs['folder']
            self.ready=prefs['ready']
            self.cm=bool(prefs.get('cm',True))
            self.project=bool(prefs.get('project',True))
            self.tile=max(MIN_TILE,min(MAX_TILE,int(prefs.get('tile',DEFAULT_TILE))))
        except Exception: pass
    def persist(self):
        DATA.mkdir(exist_ok=True,parents=True)
        (DATA/'prefs.json').write_text(json.dumps(dict(stars=list(self.stars),folder=self.folder,ready=self.ready,cm=self.cm,project=self.project,sidebar=self.sidebar,tile=self.tile,split=self.split,materials=self.materials)),encoding='utf8')
    def CreateLayout(self):
        self.SetTitle('SimReady · Models · 0.15')
        w=c4d.BFH_SCALEFIT
        self.AddUserArea(102,w,inith=26)
        self.AttachUserArea(self.sources,102)
        self.MenuFlushAll()
        for title,items in [('☰',[(114,'Import selected'),(113,'Download / Cancel'),(115,'Local ZIP / USD'),(109,'Toggle favorite')]),('Previews',[(122,'Image'),(112,'Load 3D'),(104,'Retry thumbnails')]),('Settings',[(116,'Project / model'),(111,'Choose library folder…'),(110,'Convert m to cm'),(117,'Redshift materials'),(118,'Split by Material'),(119,'Open on startup'),(140,'Cache size…'),(141,'Open cache folder'),(142,'Clear preview cache…')])]:
            self.MenuSubBegin(title)
            for key,name in items:self.MenuAddString(key,name)
            self.MenuSubEnd()
        self.MenuFinished()
        self.GroupBegin(210,w,2,1)
        self.AddUserArea(201,c4d.BFH_LEFT,inith=21)
        self.AttachUserArea(self.searchlabel,201)
        self.AddEditText(101,w,initw=100)
        self.GroupEnd()
        self.AddUserArea(105,w|c4d.BFV_SCALEFIT)
        self.AttachUserArea(self.grid,105)
        self.GroupBegin(211,w,3,1)
        self.AddStaticText(107,c4d.BFH_LEFT,initw=128,name='Models')
        self.AddStaticText(121,w,name='')
        self.AddUserArea(212,c4d.BFH_RIGHT,inith=24)
        self.AttachUserArea(self.slider,212)
        self.GroupEnd()
        return True
    def active_job(self,n):
        return next((j for j in self.jobs.values() if j.n==n and j.active()),None)
    def scan_downloads(self):
        doc=documents.GetActiveDocument()
        roots=[Path(doc.GetDocumentPath())/'model'] if doc.GetDocumentPath() else []
        if self.folder:roots.append(Path(self.folder))
        for folder,j in list(self.jobs.items()):
            if j.state in ('Saved','Imported') and not folder.exists():del self.jobs[folder]
        for base in roots:
            if not base.is_dir():continue
            try:
                for f in base.iterdir():
                    if f.name in NAMESET and f not in self.jobs and (f/'CREDIT.txt').is_file():
                        self.jobs[f]=Transfer(f.name,base)
            except OSError:continue
    def rows_list(self):
        query=self.GetString(101).casefold().split()
        return sorted((j for j in self.jobs.values() if all(t in (j.n+' '+label(j.n)).casefold() for t in query)),key=lambda j:not j.active())
    def enqueue(self,mode,names,target=None,slot=None):
        if not names:return
        doc=documents.GetActiveDocument()
        if target is None:
            if self.busy:return
            self.original=doc
            target=self.destination()
        if not target:return
        for n in names:
            if n not in NAMESET:continue
            j=self.jobs.get(target/n)
            if j and j.active():
                if mode==114 and j.state!='Canceling' and j.doc==doc:
                    j.importing=True
                    if slot is not None:j.slot=slot
                continue
            if self.deleting and self.deleting[0].n==n:continue
            j=Transfer(n,target,'Queued')
            j.slot=slot
            j.split=self.split
            j.doc,j.start_dir,j.scale,j.materials=doc,doc.GetDocumentPath(),100 if self.cm else 1,self.materials
            j.importing=mode==114
            j.path=self.local(n,False,target)
            if not j.path and self.folder:
                src=Path(self.folder)/n
                if (src/'CREDIT.txt').is_file() and not j.folder.exists() and not target.resolve().is_relative_to(src.resolve()):
                    original=self.local(n,False,src.parent)
                    if original:
                        j.source=src
                        j.relative=Path(original).relative_to(src)
            self.jobs[j.folder]=j
        self.grid.Redraw()
    def cancel_job(self,j):
        j.stop.set()
        if j.state=='Queued':j.state='Canceled'
        elif j.state=='Waiting for import':j.state='Saved'
        else:j.state='Canceling'
        j.detail=''
        self.grid.Redraw()
    def disk_action(self,j):
        if j.active():self.cancel_job(j);return
        if j.state in ('Failed','Canceled'):
            self.enqueue(114 if j.importing else 113,[j.n],j.target)
            return
        if self.deleting or self.busy or self.active_job(j.n):
            self.SetString(121,'Wait for the current operation to finish.');return
        self.deleting=(j,self.pool.submit(package_plan,j.folder))
        self.SetString(121,'Checking package files…')
    def confirm_removal(self,j,files):
        if self.busy or self.active_job(j.n):raise ValueError('Package in use.')
        scene=in_use(j.folder,files)
        if scene:raise ValueError('Used by '+scene+'. Close the scene or relink its textures first.')
        size=sum(st[0] for st in files.values())/1e6
        prompt='Permanently delete %d files (%.2f MB)?\n\n%s\n\nThis skips the Recycle Bin. Closed scenes may lose texture links.'%(len(files),size,j.folder)
        if not gui.QuestionDialog(prompt):self.SetString(121,'Deletion canceled');return
        if in_use(j.folder,files) or self.active_job(j.n):raise ValueError('Package in use.')
        remove_verified(j.folder,files)
        self.jobs.pop(j.folder,None)
        if self.ready.get(j.n) and Path(self.ready[j.n]).is_relative_to(j.folder):
            self.ready.pop(j.n,None)
            self.persist()
        if self.sources.active==5:self.filter()
        self.SetString(121,'Deleted · '+label(j.n))
    def tick_downloads(self):
        if self.deleting and self.deleting[1].done():
            j,check=self.deleting
            self.deleting=None
            try:self.confirm_removal(j,check.result())
            except Exception as ex:self.SetString(121,str(ex));gui.MessageDialog(str(ex))
            self.grid.Redraw()
        active=[j for j in self.jobs.values() if j.active()]
        if not active:return
        available=3-sum(j.state in ('Downloading','Canceling') for j in active)
        imported=False
        for j in active:
            if j.state=='Queued' and available:
                j.state='Downloading'
                j.future=self.download_pool.submit(j.run)
                available-=1
            if j.state in ('Downloading','Canceling') and j.future.done():
                try:
                    j.path=j.future.result()
                    j.fraction=1.
                    j.detail=''
                    j.state='Waiting for import' if j.importing and not j.stop.is_set() else 'Saved'
                    if self.folder and j.target==Path(self.folder):
                        self.ready[j.n]=j.path
                        self.persist()
                    if self.sources.active==5:self.filter()
                except Exception as ex:
                    j.state='Canceled' if j.stop.is_set() else 'Failed'
                    j.detail=str(ex)
                del j.future
            if j.state=='Waiting for import' and not imported and not self.busy:
                imported=True
                doc=documents.GetActiveDocument()
                j.state='Saved'
                try:
                    if doc!=j.doc or doc.GetDocumentPath()!=j.start_dir:j.detail='Scene changed · import skipped'
                    else:
                        _,count=insert(doc,j.path,j.scale,j.materials,j.split,getattr(j,'slot',None))
                        j.state='Imported'
                        j.detail='%d RS materials'%count if count else 'Geometry only'
                except Exception as ex:j.detail='Import failed · '+str(ex)
        left=sum(j.active() for j in active)
        if not self.busy and not self.deleting:
            if left:self.SetString(121,'Downloads · %d active · %d queued'%(sum(j.state=='Downloading' for j in active),sum(j.state=='Queued' for j in active)))
            else:
                j=active[-1]
                self.SetString(121,' · '.join(filter(None,[j.state,label(j.n),j.detail])))
        self.grid.Redraw()
    def open_view(self):
        if self.selected and not self.busy:
            self.popup.present(self.selected,self.bitmaps.get(self.selected))


    def InitValues(self):
        self.cat=0
        self.sources.active=0
        self.HideElement(212,False)
        self.LayoutChanged(211)
        self.units()
        self.SetTimer(100)
        self.filter()
        return True
    def select_source(self,i):
        self.slider.finish_drag()
        self.sources.active=i
        self.HideElement(212,i==6)
        self.LayoutChanged(211)
        self.offset=0
        if i==6:
            self.SetString(101,'')
            self.scan_downloads()
        self.units()
        self.sources.Redraw()
        self.searchlabel.Redraw()
        self.cat=self.grid.top=0
        self.filter()
    def filter(self):
        self.marked.clear()
        self.anchor=None
        if self.sources.active==6:
            self.offset=0
            self.matches=[]
            self.start=0
            self.showpage()
            return
        words=[RU.get(t,t) for t in self.GetString(101).lower().split()]
        k=self.cat
        source=self.sources.active
        local=set()
        if source==5:
            for base in (self.project_dir(documents.GetActiveDocument()),Path(self.folder) if self.folder else None):
                if not base or not base.is_dir():continue
                try:
                    for entry in base.iterdir():
                        if entry.name in NAMESET and entry.is_dir() and self.local(entry.name,False,base):local.add(entry.name)
                except OSError:continue
        items=[n for n in NAMES if source==0 or source==1 and info(n)[0]==MAIN or source==2 and n in META or source==3 and info(n)[0]!=MAIN or source==4 and n in self.stars or source==5 and n in local]
        cats=set(map(category,items))
        old=self.cats[k] if k<len(self.cats) else None
        self.cats=[CATS[0]]+[c for c in CATS[1:] if c in cats]
        self.cat=self.cats.index(old) if old in self.cats else 0
        self.grid.top=min(self.grid.top,max(0,len(self.cats)-1))
        self.matches=[n for n in items if (not self.cat or category(n)==self.cats[self.cat]) and all(t in n.lower() for t in words)]
        self.start=0
        self.showpage()
    def flip(self,d):
        i=max(0,min(self.start+d*self.cols,max(0,math.ceil(len(self.matches)/self.cols)-self.rows)*self.cols))
        if 0<=i<len(self.matches):
            self.start=i
            self.showpage()
    def labels(self):
        n=self.selected
        if self.sources.active==6:
            self.SetString(107,'Downloads')
            return
        self.SetString(107,'%d–%d / %d'%(self.start+int(bool(self.page)),self.start+len(self.page),len(self.matches)))

        if not self.busy:self.SetString(121,('%d selected'%len(self.marked)) if len(self.marked)>1 else '')
    def units(self):
        for k,on in [(116,self.project),(110,self.cm),(117,self.materials),(118,self.split),(119,self.startup)]:
            self.MenuInitString(k,True,on)
    def project_dir(self,doc):
        base=doc.GetDocumentPath()
        return Path(base)/'model' if self.project and base and Path(base).is_absolute() else None
    def destination(self):
        target=self.project_dir(self.original)
        if target:return target
        if not os.path.isdir(self.folder) and not self.choose():return None
        return Path(self.folder)
    def local(self,n,preview,target=None):
        if target is None:target=self.project_dir(documents.GetActiveDocument())
        roots=[target/n] if target else []
        if self.folder and (preview or not target or target==Path(self.folder)):
            library=Path(self.folder)/n
            saved=self.ready.get(n)
            if saved and Path(saved).is_relative_to(library) and Path(saved).is_file() and not roots:return saved
            if library not in roots:roots.append(library)
        if preview:roots.append(cache_dir(documents.GetActiveDocument())/'geometry'/n)
        for folder in roots:
            candidates=[{'path':f.relative_to(folder).as_posix()}
                        for d in (folder,folder/'simready_usd',folder/'usd')
                        for f in d.glob('*.usd*') if f.is_file() and
                        f.suffix.lower() in ('.usd','.usda','.usdc','.usdz')]
            if candidates:return str(folder/rootfile(candidates))
    def bitmap(self,n,path):
        bmp=c4d.bitmaps.BaseBitmap()
        if bmp.InitWith(str(path))[0]==c4d.IMAGERESULT_OK:self.bitmaps[n]=bmp
        else:self.failed.add(n)
    def cache_command(self,i):
        root=cache_dir(documents.GetActiveDocument())
        try:
            if i==141:
                safe_dir(root,root)
                show_folder(root)
                return
            if i==142 and (self.busy or self.pending):
                gui.MessageDialog('Wait for active downloads and previews to finish.')
                return
            items=list(cached_items(root))
            sizes={k:sum(st[0] for _,kind,files in items if k==kind for _,st in files)/1e6 for k in ('geometry','thumbs')}
            note='%s\n\n3D previews   %.1f MB\nThumbnails   %.1f MB\nTotal   %.1f MB'%(root,sizes['geometry'],sizes['thumbs'],sum(sizes.values()))
            if i==140 or not items:
                gui.MessageDialog(note)
            elif gui.QuestionDialog(note+'\n\nClear these preview files? Downloaded models stay in place.'):
                clear_items(root,items)
                self.SetString(121,'Preview cache cleared')
                if self.popup.IsOpen() and not self.popup.view.pts:self.popup.SetString(303,'Load 3D')
        except (ValueError,OSError,RuntimeError) as e:gui.MessageDialog(str(e))
    def preview(self,n,root):
        try:
            path=thumb(n,root) if root==self.cache and n in self.page else None
            self.events.put(('thumb',(root,n),path))
        except Exception as e:self.events.put(('failed',(root,n),str(e)))
    def showpage(self):
        self.page=self.matches[self.start:self.start+self.cols*self.rows]
        if self.selected not in self.page and not self.marked:self.selected=next(iter(self.page),None)
        self.bitmaps={n:b for n,b in self.bitmaps.items() if n in self.page}
        for n in self.page:
            if n in self.bitmaps or (self.cache,n) in self.pending or n in self.failed:continue
            f=BASE/'thumbs'/(n+'.png')
            if f.exists():self.bitmap(n,f)
            else:
                self.pending.add((self.cache,n))
                self.pool.submit(self.preview,n,self.cache)
        self.labels()
        self.grid.Redraw()
    def Timer(self,msg):
        self.slider.poll()
        self.tick_downloads()
        root=cache_dir(documents.GetActiveDocument())
        if root!=self.cache:
            if self.sources.active==6:self.scan_downloads()
            self.cache=root
            self.failed.clear()
            self.bitmaps.clear()
            if self.sources.active==5:self.filter()
            else:self.showpage()
        for area in (self.grid,self.sources):
            state=c4d.BaseContainer()
            if area.GetInputState(c4d.BFM_INPUT_MOUSE,c4d.BFM_INPUT_MOUSELEFT,state):
                area.track(*coords(area,state))
        if self.resize:
            self.resize=False
            focus=None
            if self.selected in self.page:
                focus=self.start+self.page.index(self.selected)
            layout=grid_layout(self.grid.GetWidth()-self.grid.left()-15,
                               self.grid.GetHeight(),self.tile,len(self.matches),self.start,focus)
            if layout!=(self.cols,self.rows,self.start):
                self.cols,self.rows,self.start=layout
                self.grid.hover,self.grid.hot=None,-1
                self.showpage()
            else:self.grid.Redraw()
        if not self.slider.dragging and self.save_tile_at is not None and time.monotonic()>=self.save_tile_at:
            self.save_size()
        while not self.events.empty():
            kind,n,v=self.events.get_nowait()
            if kind in ('thumb','failed'):
                self.pending.discard(n)
                root,n=n
                if root!=self.cache:continue
                if kind=='failed':
                    self.failed.add(n)
                    if not self.busy and n in self.page:self.SetString(121,'Preview: '+v[:95])
                elif v and n in self.page:
                    self.bitmap(n,v)
                    if self.popup.IsOpen() and self.popup.n==n and not self.popup.view.pts and not self.busy:
                        self.popup.view.bmp=self.bitmaps.get(n)
                        self.popup.view.Redraw()
                elif n in self.page:self.showpage()
                self.grid.Redraw()
            elif kind=='mesh':
                self.busy=False
                self.labels()
                if self.cancel.is_set():self.problem('Canceled')
                elif self.popup.IsOpen() and self.popup.n==n:
                    self.popup.apply_mesh(v)
                    self.SetString(121,'')
            elif kind=='progress':
                self.SetString(121,('Busy · ' if self.busy else '')+v)
                if self.intent==112 and self.popup.IsOpen() and self.popup.n==n:self.popup.SetString(302,v)
            else:
                self.busy=False
                self.labels()
                if kind=='error':self.problem(v)
                else:
                    if self.intent==114 or self.intent==113:
                        if self.folder and self.target==Path(self.folder):
                            self.ready[n]=v
                            self.persist()
                    self.finish(n,v)
    def choose(self):
        path=c4d.storage.LoadDialog(title='Library folder',flags=c4d.FILESELECT_DIRECTORY)
        if path:
            self.ready={}
            self.folder=path
            self.persist()
            self.labels()
        return path
    def worker(self,n,folder,archive,preview,source):
        try:
            def report(msg):self.events.put(('progress',n,msg))
            folder=Path(folder)
            if preview:safe_dir(folder.parent,folder)
            folder.mkdir(parents=True,exist_ok=True)
            if archive:path=unpack(archive,folder)
            elif source:
                report('Copying from library…')
                stage=Path(tempfile.mkdtemp(dir=folder,prefix='.copy-'))
                try:
                    def copy_file(src,dst):
                        with open(src,'rb') as a,open(dst,'xb') as b:
                            while True:
                                if self.cancel.is_set():raise InterruptedError('Canceled')
                                block=a.read(1048576)
                                if not block:break
                                b.write(block)
                        return dst
                    if preview:
                        for f in source.rglob('*'):
                            if f.suffix.lower() not in ('.usd','.usda','.usdc','.usdz') and f.name!='CREDIT.txt':continue
                            if not f.is_file() or not f.resolve().is_relative_to(source.resolve()):continue
                            dst=stage/f.relative_to(source)
                            dst.parent.mkdir(parents=True,exist_ok=True)
                            copy_file(f,dst)
                    else:shutil.copytree(source,stage,dirs_exist_ok=True,copy_function=copy_file)
                    if self.cancel.is_set():raise InterruptedError('Canceled')
                    dest=folder/n
                    if dest.exists():raise FileExistsError('Asset folder already exists')
                    stage.rename(dest)
                except Exception:
                    shutil.rmtree(stage,ignore_errors=True)
                    raise
                path=self.local(n,False,dest.parent)
                if not path:raise ValueError('No USD in copied package')
            else:path=fetch(n,folder,report,self.cancel,preview)
            if preview:record(folder.parent,'geometry',n,(folder/n).rglob('*'))
            self.events.put(('done',n,path))
        except Exception as e:self.events.put(('error',n,str(e)))
    def prepare_mesh(self,n,g):
        try:self.events.put(('mesh',n,render_mesh(g)))
        except Exception as e:self.events.put(('error',n,str(e)))
    def problem(self,v):
        self.SetString(121,v[:110])
        if self.intent==112 and self.popup.IsOpen():
            self.popup.SetString(302,v[:75])
            self.popup.SetString(303,'Image' if self.popup.view.pts else 'Retry 3D')
    def finish(self,n,path):
        try:
            if self.cancel.is_set(): self.problem('Canceled');return
            if self.sources.active==5 and self.intent!=112:self.filter()
            if self.intent==113:self.SetString(121,'Saved · '+label(n));return
            doc=documents.GetActiveDocument()
            if self.intent!=112 and (doc!=self.original or (self.target is not None and self.project and doc.GetDocumentPath()!=self.start_dir)):
                self.SetString(121,'Active document changed. Asset saved.');return
            if self.intent==112:
                if not self.popup.IsOpen() or self.popup.n!=n:return
                self.popup.build(assemble(path,1))
                self.SetString(121,'')
                return
            g,count=insert(doc,path,self.scale,self.materials,self.split)
            self.SetString(121,'Imported · '+label(n)+(' · %d RS materials'%count if count else ' · Geometry only'))
        except Exception as e:self.problem(str(e))
    def action(self,i,choice=None):
        if i in (113,114):
            n=choice or self.selected
            if not n:return
            if i==113 and self.active_job(n):
                self.cancel_job(self.active_job(n));return
            names=[x for x in self.matches if x in self.marked] if n in self.marked else [n]
            self.enqueue(i,names)
            return
        if self.busy:
            if i==113:self.cancel.set()
            return
        if i==112:
            item=choice or self.selected
            if not item:return
            if self.popup.IsOpen() and self.popup.n==item and self.popup.view.pts:return
            self.popup.present(item,self.bitmaps.get(item))
            self.popup.SetString(302,'Loading 3D geometry…')
            self.popup.SetString(303,'Cancel')
        self.original=documents.GetActiveDocument()
        self.start_dir=self.original.GetDocumentPath()
        self.target=None
        self.scale=100 if self.cm else 1
        self.intent=i
        self.cancel.clear()
        archive=None
        n=choice or self.selected
        if i==115:
            archive=c4d.storage.LoadDialog(title='Select SimReady ZIP or USD')
            if not archive:return
            n='local: '+Path(archive).stem
            if archive.lower().endswith(('.usd','.usda','.usdc')):
                self.finish(n,archive);return
            if not archive.lower().endswith('.zip'):return
        elif not n:return
        self.target=cache_dir(self.original)/'geometry' if i==112 else self.destination()
        if not self.target:return
        source=None
        if not archive:
            path=self.local(n,True) if i==112 else self.local(n,False,self.target)
            if path:self.finish(n,path);return
            if i==112:
                old=DATA/'geometry'/n
                if (old/'CREDIT.txt').is_file() and self.local(n,False,old.parent) and not (self.target/n).exists():
                    source=old
            if i!=112 and self.folder:
                candidate=Path(self.folder)/n
                if ((candidate/'CREDIT.txt').is_file() and not (self.target/n).exists()
                    and not self.target.resolve().is_relative_to(candidate.resolve())
                    and self.local(n,False,Path(self.folder))):
                    source=candidate
        self.busy=True
        self.labels()
        self.SetString(121,'Preparing '+n)
        self.pool.submit(self.worker,n,self.target,archive,i==112,source)
    def Command(self,id,msg):
        if id in (140,141,142):self.cache_command(id)
        elif id==101:self.filter()
        elif id==122:self.open_view()
        elif id==119:
            try:
                DATA.mkdir(exist_ok=True,parents=True)
                if not self.startup:STARTUP_ON.touch()
                else:STARTUP_ON.unlink(missing_ok=True)
                self.startup=STARTUP_ON.exists()
                self.units()
            except OSError as exc:gui.MessageDialog(str(exc))
        elif id==118:
            self.split=not self.split
            self.units()
            self.persist()
        elif id==117 and not self.busy:
            self.materials=not self.materials
            self.units()
            self.persist()
        elif id==104:self.failed.clear();self.showpage()
        elif id==109 and self.selected:
            self.stars.symmetric_difference_update([self.selected])
            self.persist()
            if self.sources.active==4:self.filter()
            else:self.showpage()
        elif id==110:
            self.cm=not self.cm
            self.units()
            self.persist()
        elif id==116:
            if not self.busy:
                self.project=not self.project
                self.persist()
            self.units()
        elif id==111:
            if not self.busy and self.choose():
                self.project=False
                self.units()
                self.persist()
        elif id in (112,113,114,115):self.action(id)
        return True
    def save_size(self):
        self.save_tile_at=None
        try:self.persist()
        except OSError as exc:self.SetString(121,'Cannot save size: '+str(exc))
    def DestroyWindow(self):
        self.slider.finish_drag()
        if self.save_tile_at is not None:self.save_size()
        if self.popup.IsOpen():self.popup.Close()
        self.SetTimer(0)
        for j in self.jobs.values():
            if j.active():self.cancel_job(j)
        self.deleting=None
        self.cancel.set()
        self.page=[]

class Command(plugins.CommandData):
    dialog=None
    def Execute(self,doc):
        if self.dialog is None:self.dialog=Panel()
        return self.dialog.Open(c4d.DLG_TYPE_ASYNC,pluginid=PLUGIN_ID,defaultw=920,defaulth=650)
    def RestoreLayout(self,secret):
        if self.dialog is None:self.dialog=Panel()
        return self.dialog.Restore(pluginid=PLUGIN_ID,secret=secret)

STARTUP_ON=DATA/'enable_autostart.flag'
_command=Command()
_registered=False

def PluginMessage(id,data):
    if id==c4d.C4DPL_PROGRAM_STARTED and _registered:
        try:
            if c4d.GeGetVersionType()==c4d.VERSIONTYPE_CINEMA4D and STARTUP_ON.exists():
                if _command.dialog is None or not _command.dialog.IsOpen():
                    _command.Execute(documents.GetActiveDocument())
        except Exception as exc:
            print('SimReady startup:',repr(exc))
    return False

if __name__=='__main__':
    _registered=plugins.RegisterCommandPlugin(PLUGIN_ID,'SimReady Models',0,None,'Browse NVIDIA SimReady models',_command)
