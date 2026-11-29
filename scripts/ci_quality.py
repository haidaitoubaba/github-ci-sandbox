import compileall, subprocess, sys
from pathlib import Path
root=Path(__file__).resolve().parents[1]
for directory in ('src','scripts','tests'):
    if not compileall.compile_dir(root/directory,quiet=1): raise SystemExit(1)
subprocess.run([sys.executable,'-m','unittest','discover','-s','tests','-v'],cwd=root,check=True)
