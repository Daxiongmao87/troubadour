"""Exercise actual sandbox-image CI shell against disposable Git inputs."""
from pathlib import Path
import os
import re
import subprocess
import tempfile
from textwrap import dedent
root = Path(__file__).resolve().parents[1]
workflow = (root / '.github/workflows/ci.yml').read_text().split('\njobs:\n', 1)[1]
parts = re.split(r'^  ([a-z-]+):\n', workflow, flags=re.M)
w = dict(zip(parts[1::2], parts[2::2]))
assert 'sandbox-image' in w, 'missing sandbox-image CI job'
run = dedent(w['sandbox-image'].split('        run: |\n', 1)[1].split('\n\n', 1)[0])
for gate in ('ok','gate'):
    assert re.search(r'needs: \[.*\bsandbox-image\b', w[gate])
    assert 'test "${{ needs.sandbox-image.result }}" = success' in w[gate]
cases=[('docs/ordinary.md','pull_request',False,0,False),
       ('scripts/speech/requirements.txt','pull_request',False,0,True),
       ('scripts/speech/install_model.py','pull_request',False,0,True),
       ('scripts/Dockerfile.sandbox','pull_request',False,0,True),
       ('scripts/troubadour','pull_request',False,0,True),
       ('requirements-dev.txt','pull_request',False,0,True),
       ('.github/workflows/ci.yml','pull_request',False,0,True),
       ('web/sandbox.js','pull_request',False,0,False),
       ('scripts/speech/transcribe.py','push',False,7,True),
       ('docs/ordinary.md','push',False,0,False),
       ('docs/ordinary.md','push',True,0,True),
       ('docs/ordinary.md','workflow_dispatch',False,0,True)]
for path,event,missing,rc,expected in cases:
    with tempfile.TemporaryDirectory() as tmp:
        env=dict(os.environ,EVENT=event,PATH=tmp+':'+os.environ['PATH'],BUILD_RC=str(rc))
        def git(*args):
            return subprocess.check_output(['git','-C',tmp,*args],text=True,stderr=subprocess.STDOUT).strip()
        git('init','-q')
        git('-c','user.name=Fixture','-c','user.email=fixture@example.test','commit','-qm','base','--allow-empty')
        base=git('rev-parse','HEAD')
        f=Path(tmp,path)
        f.parent.mkdir(parents=True,exist_ok=True)
        f.write_text('fixture')
        git('add',path)
        git('-c','user.name=Fixture','-c','user.email=fixture@example.test','commit','-qm','change')
        docker=Path(tmp,'docker')
        docker.write_text('#!/bin/bash\nprintf "%s\\n" "$*" > docker-called\nexit "$BUILD_RC"\n')
        docker.chmod(0o755)
        p=subprocess.run(['bash','-e','-o','pipefail','-c',run],cwd=tmp,env=env|{'PUSH_BEFORE':'0'*40 if missing else base},capture_output=True,text=True)
        actual=Path(tmp,'docker-called')
        assert actual.is_file()==expected,(path,event,p)
        assert p.returncode==rc,(path,event,p)
        if expected: assert actual.read_text().strip()=='build -t sandbox-ci -f scripts/Dockerfile.sandbox scripts/'
        print('PASS',event,path,'missing-base' if missing else '', 'build' if expected else 'skip',rc)
