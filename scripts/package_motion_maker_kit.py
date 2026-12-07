#!/usr/bin/env python3
"""Package the current existing runtime, form compiler and local handoff tools."""
import argparse,json
from pathlib import Path
import zipfile
import motion_scene_interface as interface
import motion_content_form as form
ROOT=Path(__file__).resolve().parents[1]
def export(output,source_file,form_file,assembled):
    output=Path(output);source=form.read(source_file)
    interface.need(not output.exists(),'MAKER_KIT_OUTPUT_EXISTS')
    interface.verify_assembled(assembled,form.read(Path(assembled)/'presentation.json')['binding'])
    files={}
    for name in ('motion_scene_interface.py','motion_content_form.py','motion_deliver.py','motion_local_delivery.py','motion_color_audit.py','motion_color_audit.mjs'):
        files['scripts/'+name]=interface.regular(ROOT/'scripts'/name)
    files['server/app/core/video_key.py']=interface.regular(ROOT/'server/app/core/video_key.py')
    for name,raw in interface.frozen_bytes().items():files['scripts/framework/'+name]=raw
    for name in ('motion_presentation.py','motion_content_form.py','motion_content_framework.json','motion_content_framework_v2.json','motion_content_framework_history.json'):
        files['server/app/services/'+name]=interface.regular(ROOT/'server/app/services'/name)
    files['scripts/framework/motion_content_form.py']=interface.regular(ROOT/'server/app/services/motion_content_form.py')
    files['scripts/framework/motion_content_framework.json']=interface.regular(ROOT/'server/app/services/motion_content_framework.json')
    files['scripts/framework/motion_content_framework_v2.json']=interface.regular(ROOT/'server/app/services/motion_content_framework_v2.json')
    files['scripts/framework/motion_content_framework_history.json']=interface.regular(ROOT/'server/app/services/motion_content_framework_history.json')
    for path in (form.LAYER,form.V1_LAYER,form.V2_WRAPPER,form.PALETTE,form.PANZOOM,form.V2_RUNTIME):files['scripts/framework/'+path.name]=interface.regular(path)
    files['docs/motion-maker-interface.md']=interface.regular(ROOT/'docs/motion-maker-interface.md')
    # The operator guide links the same two maker authorities as migration kits.
    for name in ('kimi-v2-migration-brief.md','motion-agent/01-form-and-admission-rules.md','motion-agent/02-scene-and-runtime-rules.md'):
        files['docs/'+name]=interface.regular(ROOT/'docs'/name)
    files['README.md']='唯一操作入口：docs/motion-maker-interface.md。固定画内填表接口，当前环境能力以receipt.contentFormSupport为准。EXAMPLE是接口示例，无正式任务身份；BLANK供字段参考。实际制作先从合法STATE request获取冻结来源、job与空表。\n'.encode()
    files['EXAMPLE/source.json']=interface.regular(source_file)
    files['EXAMPLE/content-form.json']=interface.regular(form_file)
    files['BLANK/README.md']='本空表仅展示同版字段及示例步数。实际制作请用合法任务request生成的新空表；来源SHA/时间/字段路径不得从示例冒用到正式作品。EXAMPLE可用于离线compile/assemble，不能冒正式任务或回执。\n'.encode()
    files['BLANK/content-form.json']=(json.dumps(form.blank(source_file,Path(assembled)/'presentation.json',framework=form.read(form_file).get('framework',form.V1)),ensure_ascii=False,indent=2)+'\n').encode()
    root=Path(assembled)/'assets/maker'
    for p in sorted(root.rglob('*')):
        if p.is_file():files['EXAMPLE/'+p.relative_to(root).as_posix()]=interface.regular(p)
    version=form.read(Path(assembled)/'assets/form-declaration.json')['framework']
    record={'schema':'motion-maker-kit/v1','framework':version,
            'frameworkSha256':form.contract_api()['declaration'](b'',version)['frameworkSha256'],
            'files':interface.file_records(files),'productionDeployed':False}
    files['kit-manifest.json']=interface.encoded(record)+b'\n'
    output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as z:
        for name,raw in sorted(files.items()):
            item=zipfile.ZipInfo(name,(2026,1,1,0,0,0));item.compress_type=zipfile.ZIP_DEFLATED;item.external_attr=0o100444<<16;z.writestr(item,raw)
    return {'status':'candidate_packaged','sha256':interface.digest(output.read_bytes()),'bytes':output.stat().st_size,'files':len(files),'frameworkSha256':record['frameworkSha256']}
def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('output','source-file','form-file','assembled-dir'):p.add_argument('--'+name,type=Path,required=True)
    a=p.parse_args()
    try:print(json.dumps(export(a.output,a.source_file,a.form_file,a.assembled_dir),ensure_ascii=False))
    except (ValueError,OSError) as e:p.exit(1,'maker kit stopped: '+str(e)+'\n')
if __name__=='__main__':main()
