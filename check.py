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

