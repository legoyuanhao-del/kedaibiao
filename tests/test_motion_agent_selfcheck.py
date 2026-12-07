from pathlib import Path
import sys,json,threading,urllib.request,urllib.error
import pytest
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'scripts'),str(ROOT/'tests')]
import motion_agent_selfcheck as check
from motion_v2_fixture import create


def test_preflight_refuses_overlap_and_old_form(tmp_path):
    create(tmp_path/'fixture');b=tmp_path/'fixture/2d';source=b/'request/source.json'
    with pytest.raises(ValueError,match='互相包含'):check.preflight(source,b/'maker',b/'maker/qa')
    with pytest.raises(ValueError,match='全新'):check.preflight(source,b/'maker',b)
    link=tmp_path/'alias';link.symlink_to(b/'maker',target_is_directory=True)
    with pytest.raises(ValueError,match='软链接'):check.preflight(source,link,tmp_path/'out')
    (b/'maker/preview.mjs').write_text('')
    with pytest.raises(ValueError,match='maker 只能'):check.preflight(source,b/'maker',tmp_path/'out')
    assert not (tmp_path/'out').exists()


def test_real_server_is_scoped_readonly_and_instrumentation_is_not_packaged(tmp_path):
    create(tmp_path/'fixture');assembled=tmp_path/'fixture/2d/state/accepted/assembled'
    before={p.relative_to(assembled):p.read_bytes() for p in assembled.rglob('*') if p.is_file()}
    steps=json.loads((assembled/'presentation.json').read_text())['steps']
    server=check.ThreadingHTTPServer(('127.0.0.1',0),check.BaseHTTPRequestHandler)
    origin=f'http://127.0.0.1:{server.server_port}'
    server.RequestHandlerClass=check.make_handler(assembled,origin,steps,'a'*32)
    thread=threading.Thread(target=server.serve_forever);thread.start()
    try:
        def get(path):return urllib.request.urlopen(origin+path)
        p='/api/motion-assets/'+check.ARTIFACT+'/'
        res=get(p+'index.html');assert b'__selfcheck_observer.js' in res.read()
        assert "connect-src 'none'" in res.headers['Content-Security-Policy']
        assert 'sandbox allow-scripts' in res.headers['Content-Security-Policy']
        assert get(p+'assets/maker/scene.js').read()==before[Path('assets/maker/scene.js')]
        assert b'unhandledrejection' in get(p+'__selfcheck_observer.js').read()
        for path in ['/data/app.db',p+'../state.json','/api/admin/motion/tasks',p+'not-in-manifest.js']:
            with pytest.raises(urllib.error.HTTPError) as e:get(path)
            assert e.value.code==404
        for method in ['POST','PUT','DELETE','PATCH']:
            with pytest.raises(urllib.error.HTTPError) as e:urllib.request.urlopen(urllib.request.Request(origin+'/',method=method))
            assert e.value.code==405
        with pytest.raises(urllib.error.HTTPError) as e:urllib.request.urlopen(urllib.request.Request(origin+'/',headers={'Host':'attacker.invalid'}))
        assert e.value.code==403
    finally:server.shutdown();server.server_close();thread.join()
    assert before=={p.relative_to(assembled):p.read_bytes() for p in assembled.rglob('*') if p.is_file()}


def test_lightweight_contract_and_exported_usage(tmp_path):
    import export_motion_migration_kit as kit
    docs=kit.agent_documents('BV1MKbY6JECF_p1','B',False)
    readme=docs['README.md'].decode();assert 'motion_agent_selfcheck.py' in readme and '--shot-step' in readme
    rules=docs['02-scene-and-runtime-rules.md'].decode();assert '只动 3 样 / 绝不碰 7 样' in rules
    assert "严禁走 `'graphic'`" in rules and "'fill'" in rules
    runner=(ROOT/'scripts/motion_selfcheck/check.mjs').read_text()
    assert "'desktop-light'" in runner and "'desktop-dark'" in runner and "'plugin-dark'" in runner
    assert "holdReason==='natural'" in runner and 'finishStep' not in runner
    assert 'page.cdp' not in runner and 'playwright' not in runner


def test_host_does_not_interpret_form_as_html():
    html=check.host_html('a'*32,[{'name':'</script><script>bad()</script>'}])
    assert '</script><script>bad()' not in html
    assert r'\u003c/script>' in html


def test_error_observer_only_ignores_exact_empty_runtime_placeholders():
    import subprocess
    program = """
const vm=require('node:vm'),assert=require('node:assert/strict');
const handlers={},received=[];
const context={URLSearchParams,location:{hash:'#cmNonce='+ 'a'.repeat(32)},
 top:{postMessage:x=>received.push(x)},parent:{postMessage:()=>{}},
 addEventListener:(k,f)=>handlers[k]=f,console:{error:()=>{}}};
vm.runInNewContext(SOURCE,context);
const node=(tag,cls,src)=>({localName:tag,className:cls,getAttribute:()=>src,outerHTML:'<'+tag+'>'});
handlers.error({target:node('img','from','')});
handlers.error({target:node('audio','audio-for-speech','')});
assert.equal(received.length,0);
handlers.error({target:node('img','from','missing.png')});
handlers.error({target:node('img','maker-image','')});
handlers.error({message:'uncaught script'});
handlers.unhandledrejection({reason:'rejected'});
context.console.error('render failed');
assert.equal(received.length,5);
""".replace('SOURCE', json.dumps(check.OBSERVER.decode()))
    subprocess.run(['node','-e',program],check=True,capture_output=True,text=True)


def test_static_gates_use_all_images_and_only_viewer_fields(tmp_path):
    from motion_selfcheck import static_checks as gates
    assets = tmp_path/'assets'
    (assets/'nested').mkdir(parents=True)
    for name, size in [('one.JPG',250_000),('nested/two.webp',250_000),('three.svg',100_000),('credits.txt',700_000)]:
        (assets/name).write_bytes(bytes(size))
    step = {'name':'正常', 'speaker':'身份锚点', 'quote':'视觉规范', 'sourceSection':'坐标系'}
    clean = gates.inspect(tmp_path, [step])
    assert clean['totalImageBytes'] == 600_000 and not clean['findings']
    (assets/'one.JPG').write_bytes(bytes(250_001))
    bad = gates.inspect(tmp_path, [step, {field:'身份锚点和标签引线避让' for field in gates.VIEWER_FIELDS}])
    assert len(bad['imageFiles']) == 3
    single, total, *words = bad['findings']
    assert (single['path'], single['bytes'], total['code'],total['bytes']) == ('assets/one.JPG',250_001,'image-total',600_001)
    assert {w['field'] for w in words} == set(gates.VIEWER_FIELDS)
    assert all(w['step']==2 and w['severity']=='FAIL' and '身份锚点' in w['terms'] for w in words)


def test_static_failure_stops_before_compile_and_browser(tmp_path):
    create(tmp_path/'fixture')
    base = tmp_path/'fixture/2d'
    content = check.form.read(base/'maker/content-form.json')
    content['steps'][0]['summary'] = '按施工单操作'
    check.form.save(base/'maker/content-form.json', content)
    with pytest.raises(ValueError,match='静态预检'):
        check.run(base/'request/source.json',base/'maker',tmp_path/'out',ego='not-installed')
    result = check.form.read(tmp_path/'out/selfcheck-result.json')
    assert not result['passed'] and 'compile' not in result and 'browser' not in result
    assert result['static']['findings'][0]['field']=='summary'


def test_contrast_warn_fail_alpha_and_device_scale():
    from PIL import Image
    from motion_selfcheck.frames import check_colors, contrast
    assert contrast([0,0,0], 1, [255,255,255]) == pytest.approx(21)
    image = Image.new('RGB', (60,20), 'white')
    image.paste('#646464', (30,0,60,20))
    runs=[{'text':str(i),'rgb':rgb,'alpha':alpha,'points':[[x,4]]}
          for i,(rgb,alpha,x) in enumerate([([0,0,0],1,5),([120]*3,1,5),([255]*3,.2,25)])]
    findings=check_colors(image, [30,10], runs)
    assert [(f['text'],f['severity']) for f in findings]==[('1','WARN'),('2','FAIL')]
    assert findings[-1]['background']==(100,100,100)


def test_geometry_on_real_held_frames(tmp_path):
    """Exercise SVG, opaque sandbox, clipping, viewport scaling, gates and images together."""
    from PIL import Image
    create(tmp_path/'fixture')
    base = tmp_path/'fixture/2d'
    (base/'maker/scene.js').write_text("""
export function createScene(ctx) {
  const el=(tag,attrs,parent)=>{
    const n=document.createElementNS('http://www.w3.org/2000/svg',tag);
    for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);
    parent.append(n);return n;
  };
  const svg=el('svg',{viewBox:'0 0 500 500'},ctx.host);
  const addText=(parent,x,y,label,fill='black')=>{
    const t=el('text',{x,y,fill,'font-size':22},parent);
    t.textContent=label;return t;
  };
  const good=el('g',{},svg);
  el('path',{id:'edge',d:'M40 165H175',stroke:'green',fill:'none'},good);
  el('path',{id:'behind',d:'M160 165H310',stroke:'red',fill:'none'},good);
  el('rect',{x:175,y:140,width:150,height:45,rx:8,fill:'white'},good);
  addText(good,185,172,'safe label');
  const bad=el('g',{transform:'translate(15 10)'},svg);
  el('rect',{x:90,y:100,width:300,height:230,fill:'white'},bad);
  addText(bad,150,170,'红色时间带');addText(bad,155,170,'绿色时间带');
  addText(bad,150,235,'24万 kVA');
  el('path',{id:'cut',d:'M120 227H280',stroke:'green',fill:'none'},bad);
  el('path',{id:'implicit',d:'M120 232C160 232 210 233 280 233',stroke:'red','stroke-width':4},bad);
  addText(bad,150,300,'low contrast','#aaaaaa');
  const gradient=el('linearGradient',{id:'gradient'},el('defs',{},svg));
  el('stop',{offset:'0%','stop-color':'#aaaaaa'},gradient);
  el('stop',{offset:'100%','stop-color':'#bbbbbb'},gradient);
  addText(bad,150,270,'gradient','url(#gradient)');
  addText(bad,-30,320,'outside');
  const hud=addText(bad,0,0,'HUD');
  const hidden=el('g',{opacity:.04},bad);
  addText(hidden,150,170,'invisible');
  return {
    prepareFrame(t,i){
      good.setAttribute('display',i?'none':'inline');
      bad.setAttribute('display',i?'inline':'none');
      const outer=document.querySelector('[data-content-slot=step]').getBoundingClientRect();
      const p=new DOMPoint(outer.x+6,outer.y+15).matrixTransform(bad.getScreenCTM().inverse());
      hud.setAttribute('x',p.x);hud.setAttribute('y',p.y);
    },
    resize(){},setTheme(){}
  };
}
""")
    out=tmp_path/'out'
    with pytest.raises(ValueError, match='硬拦截'):
        check.run(base/'request/source.json',base/'maker',out,shot_step=2,grid_mode='plugin-dark')
    result=check.form.read(out/'selfcheck-result.json')
    rows=result['browser']['rows']
    assert len(rows)==6 and len(result['screenshots'])==3
    assert result['grid']['mode']=='plugin-dark' and result['grid']['steps']==2
    with Image.open(out/result['grid']['path']) as grid:
        assert grid.size==(700,684)
        assert grid.crop((0,24,350,684)).tobytes()!=grid.crop((350,24,700,684)).tobytes()
    for row in rows:
        findings=row['findings']
        if row['step']==1:
            assert row['texts']==['safe label'] and not findings
            continue
        assert 'invisible' not in row['texts']
        assert {f['code'] for f in findings} >= {'text-overlap','path-through-text','contrast','stage-overflow','hud-overlap'}
        assert any(f.get('textA')=='红色时间带' and f['textB']=='绿色时间带' and f['overlapRatio']>.5 for f in findings)
        assert any(f.get('text')=='24万 kVA' and 'cut path' in f.get('pathDesc','') for f in findings)
        assert any(f.get('text')=='24万 kVA' and f.get('implicitConnector') for f in findings)
        assert any(f.get('text')=='gradient' and f['code']=='contrast' and f['severity']=='FAIL' for f in findings)
        assert any(f.get('text')=='low contrast' and 2.2<f.get('ratio',0)<2.5 for f in findings)
        assert all(f['mode']==row['view'] and f['step']==2 for f in findings)
