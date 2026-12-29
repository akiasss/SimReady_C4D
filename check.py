import runpy, sys, ssl, urllib.request, urllib.error
from unittest.mock import MagicMock, patch
from pathlib import Path
from array import array
base=Path(__file__).resolve().parent/'SimReady'
c4d=MagicMock()
c4d.gui.GeUserArea=c4d.gui.GeDialog=c4d.plugins.CommandData=object
with patch.dict(sys.modules,{'c4d':c4d}):
    plugin=runpy.run_path(str(base/'SimReady.pyp'))
panel=plugin['Panel'].__new__(plugin['Panel'])
panel.project=True
panel.original=MagicMock()
panel.original.GetDocumentPath.return_value=''
panel.folder=''
panel.persist=panel.labels=MagicMock()
c4d.storage.LoadDialog.side_effect=['',str(base)]
assert panel.destination() is None
assert panel.destination()==base and panel.destination()==base
assert c4d.storage.LoadDialog.call_count==2
c4d.gui.QuestionDialog.assert_not_called()
panel.original.GetDocumentPath.return_value=str(base.parent)
assert panel.destination()==base.parent/'model'
panel.project=False
assert panel.destination()==base
ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
initial=len(ctx.get_ca_certs())
bundle=(base/'cacert.pem').read_bytes().count(b'BEGIN CERTIFICATE')
with patch.object(sys,'platform','darwin'),patch.object(ssl,'create_default_context',return_value=ctx),patch.object(urllib.request,'urlopen') as fetch:
    url='https://huggingface.co/'
    plugin['request'](url)
    assert fetch.call_args.kwargs['context'] is ctx
    assert ctx.verify_mode==ssl.CERT_REQUIRED and ctx.check_hostname and len(ctx.get_ca_certs())>=bundle>100
    err=ssl.SSLCertVerificationError()
    err.verify_message='unknown CA'
    fetch.side_effect=urllib.error.URLError(err)
    try:plugin['request'](url)
    except plugin['LookupFailure'] as exc: assert 'unknown CA' in str(exc)
    else:raise AssertionError()
    assert fetch.call_count==2
    def triangle(z,n):
        return array('f',[v for x,y in [(-.5,-.5),(.5,-.5),(0,.5)] for v in (*n,x,y,z)])
    a,b=triangle(.1,(0,0,1)),triangle(-.1,(1,0,0))
    def render(mesh,yaw=0):return plugin['clay_frame'](mesh,80,80,1,yaw,0)
    buf=render([a,b])
    assert len(buf)==80*80*3 and buf==render([b,a])==render([a])
    assert buf!=render([b]) and buf!=render([a,b],.7)
print('OK',initial,'before,',len(ctx.get_ca_certs()),'CAs, destination, TLS failure, clay depth and rotation')


layout=plugin['grid_layout']
assert [item[0] for item in plugin['TOOLS']]==[109,113,114]
for width,height in [(255,260),(700,530),(1800,1000)]:
    for n in [0,1,7,5744]:
        prev=10**9
        for size in range(88,281):
            focus=n-1 if n else None
            cols,rows,first=layout(width,height,size,n,max(0,n-25),focus)
            assert 0<cols*rows<=prev
            prev=cols*rows
            assert first>=0 and first%cols==0
            if n:assert first<=focus<first+cols*rows
slider=plugin['ThumbSlider'](panel)
slider.Redraw=MagicMock()
slider.GetWidth=lambda:152
panel.tile=122
panel.marked={'one','two'}
for x,size in [(-1,88),(10,88),(76,184),(142,280),(180,280)]:
    slider.at(x)
    assert panel.tile==size and panel.resize
assert panel.marked=={'one','two'}
grid=plugin['Grid'](panel)
panel.sidebar=196
panel.cols,panel.rows,panel.page=2,2,['a','b']
grid.GetWidth=lambda: 411
grid.GetHeight=lambda: 260
for j in range(3):
    assert grid.hit(202+14+12+24*j,10)==('a',j)
assert grid.hit(252,68)==('a',-1)
print('OK grid sizes, focus, selection, icon hit testing')

assert grid.on_title(0,109) and not grid.on_title(0,50)
doc=MagicMock()
doc.SearchObject.return_value=None
assert plugin['take_drop'](doc,'missing') is None
parent=MagicMock()
parent.GetDocument.return_value=doc
parent.IsAlive.return_value=True
obj=MagicMock()
slot=[parent,None]
plugin['place_group'](doc,obj,slot)
doc.InsertObject.assert_called_once_with(obj,parent,None)
assert slot[1] is obj
parent.IsAlive.return_value=False
try:plugin['place_group'](doc,MagicMock(),slot)
except ValueError:pass
else:raise AssertionError('Deleted parent accepted')
print('OK Objects slot and slider limits')

panel.SetTimer=MagicMock()
slider.Global2Local=lambda:dict(x=-915,y=-608)
keys=['BFM_INPUT_DEVICE','BFM_INPUT_CHANNEL','BFM_INPUT_X','BFM_INPUT_Y','BFM_INPUT_VALUE','BFM_INPUT_DOUBLECLICK','BFM_INPUT_MOUSE','BFM_INPUT_MOUSELEFT']
for i,k in enumerate(keys):setattr(c4d,k,i)
def event(x,pressed=1,double=0):
    return {0:6,1:7,2:915+x,3:620,4:pressed,5:double}
assert slider.InputEvent(event(142)) and slider.dragging
slider.update_drag(76,True)
assert panel.tile==184
slider.InputEvent(event(10,0))
assert not slider.dragging and panel.tile==88
slider.InputEvent(event(76))
assert panel.tile==184
slider.update_drag(142,False)
assert panel.tile==280 and not slider.dragging
slider.InputEvent(event(100,1,1))
assert panel.tile==122
print('OK press, movement, release and reset with dialog offset')

for suffix,port in [('Albedo','alb'),('Base_Color','alb'),('Normal','nor'),('NormalMap','nor'),('Alb','alb'),('Nor','nor'),('ORM','orm'),('Bump','height'),('Roughness','roughmap'),('Metallic','metalmap')]:
    assert plugin['map_kind']('T_MetalFencing_A_'+suffix)==port
print('OK USD texture aliases')

import tempfile
with tempfile.TemporaryDirectory() as tmp:
    target=Path(tmp).resolve()/'fence'
    stage=target.parent/'stage'
    stage.mkdir()
    (stage/'main.usd').write_bytes(b'new')
    files=[{'path':'fence/simready_usd/Textures/metal.png'}]
    textures=target/'simready_usd'/'Textures'
    textures.mkdir(parents=True)
    (stage/'simready_usd'/'Textures').mkdir(parents=True)
    (stage/'simready_usd'/'Textures'/'metal.png').write_bytes(b'metal')
    plugin['empty_package_dirs'](target,files)
    keep=textures/'custom.png'
    keep.write_bytes(b'user')
    try:plugin['publish_package'](stage,target,files)
    except ValueError:pass
    else:raise AssertionError('Overwrote existing file')
    assert keep.read_bytes()==b'user' and stage.exists()
    keep.unlink()
    plugin['publish_package'](stage,target,files)
    assert (target/'main.usd').read_bytes()==b'new' and (textures/'metal.png').read_bytes()==b'metal'
print('OK empty package recovery and conflicting file protection')

with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    usd=root/'cardboard_box.usda'
    (root/'textures').mkdir()
    (root/'textures'/'Regular_Albedo.png').touch()
    assert not plugin['native_package'](usd)
    (root/'textures'/('a'*64+'.png')).touch()
    assert plugin['native_package'](usd)
    (root/'payloads').mkdir()
    (root/'payloads'/'materials.usda').touch()
    assert not plugin['native_package'](usd)
    (root/'payloads'/'materials.usda').unlink()
    (root/'textures'/('a'*64+'.png')).unlink()
    (root/'payloads'/'cardboard_box_meshes.usdc').touch()
    assert plugin['native_package'](usd)
print('OK binary and legacy package selection')

with tempfile.TemporaryDirectory() as tmp:
    package=Path(tmp)/'M-XR--marso-simready__cardboard_box'
    root=package/'usd'
    textures=root/'textures'
    textures.mkdir(parents=True)
    usd=root/'cardboard_box.usda'
    usd.touch()
    assert Path(panel.local(package.name,False,package.parent))==usd
    owner=MagicMock()
    graph=owner.GetNodeMaterialReference.return_value.GetGraph.return_value
    refs=[]
    for i in range(5):
        image=textures/(str(i)*64+'.png')
        image.touch()
        refs.append(dict(owner=owner,nodePath='texture'+str(i),filename='../textures/'+image.name))
    doc_api=plugin['relink_native'].__globals__['documents']
    doc_api.GetAllAssetsNew.side_effect=lambda *args:args[-1].extend(refs)
    mx=MagicMock()
    mx.Url.side_effect=lambda url:url
    with patch.dict(sys.modules,{'maxon':mx}):
        plugin['relink_native'](MagicMock(),usd)
    port=graph.GetNode.return_value.GetInputs.return_value.FindChild.return_value.FindChild.return_value
    assert port.SetDefaultValue.call_count==5
    assert all(Path(call.args[0]).is_file() for call in port.SetDefaultValue.call_args_list)
    assert graph.BeginTransaction.return_value.__enter__.return_value.Commit.called
print('OK local USD detection and five simulated texture links')
