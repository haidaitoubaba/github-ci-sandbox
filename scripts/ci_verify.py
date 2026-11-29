import argparse, json, pathlib, stat, tarfile, zipfile
p=argparse.ArgumentParser(); p.add_argument('--label',required=True); p.add_argument('--commit',required=True); p.add_argument('--directory',required=True); a=p.parse_args()
root=pathlib.Path(a.directory)
mac=f'demo-{a.label}-mac.tar.gz'; win=f'demo-{a.label}-windows.zip'
assert {p.name for p in root.iterdir()}=={mac,win}, 'unexpected or missing packages'
expected={'label':a.label,'commit':a.commit}
with tarfile.open(root/mac,'r:gz') as t:
    items=t.getmembers(); assert len(items)==3 and {i.name for i in items}=={'demo.py','BUILD_INFO.json','run.command'}
    assert all(i.isfile() and 0<i.size<1000000 for i in items)
    assert t.getmember('run.command').mode & 0o111
    assert json.load(t.extractfile('BUILD_INFO.json'))==expected
with zipfile.ZipFile(root/win) as z:
    items=z.infolist(); assert len(items)==3 and {i.filename for i in items}=={'demo.py','BUILD_INFO.json','run.bat'}
    assert all(0<i.file_size<1000000 and not stat.S_ISLNK(i.external_attr>>16) for i in items)
    assert z.testzip() is None
    assert json.loads(z.read('BUILD_INFO.json'))==expected
print('Fixture archive integrity verified')
