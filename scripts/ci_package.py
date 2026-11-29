import argparse, gzip, io, pathlib, tarfile, zipfile, json, re
p=argparse.ArgumentParser(); p.add_argument('--label',required=True); p.add_argument('--commit',required=True); p.add_argument('--output-dir',required=True); a=p.parse_args()
assert re.fullmatch(r'v\d+\.\d+\.\d+(-rc[1-9]\d*)?',a.label)
assert re.fullmatch(r'[0-9a-f]{40}',a.commit)
out=pathlib.Path(a.output_dir); out.mkdir(parents=True,exist_ok=True)
root=pathlib.Path(__file__).resolve().parents[1]
meta=json.dumps({'label':a.label,'commit':a.commit},sort_keys=True).encode()
for platform in ('mac','windows'):
    files={'demo.py':(root/'src/demo.py').read_bytes(),'BUILD_INFO.json':meta}
    if platform=='mac':
        files['run.command']=b'#!/bin/sh\npython3 "$(dirname "$0")/demo.py"\n'
        with (out/f'demo-{a.label}-mac.tar.gz').open('wb') as raw:
            with gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0) as gz:
                with tarfile.open(fileobj=gz,mode='w') as tar:
                    for name,data in sorted(files.items()):
                        info=tarfile.TarInfo(name); info.size=len(data); info.mode=0o755 if name=='run.command' else 0o644; info.mtime=0
                        tar.addfile(info,io.BytesIO(data))
    else:
        files['run.bat']=b'@echo off\r\npython "%~dp0demo.py"\r\n'
        with zipfile.ZipFile(out/f'demo-{a.label}-windows.zip','w',compression=zipfile.ZIP_DEFLATED) as z:
            for name,data in sorted(files.items()):
                info=zipfile.ZipInfo(name,date_time=(1980,1,1,0,0,0)); info.compress_type=zipfile.ZIP_DEFLATED; z.writestr(info,data)
