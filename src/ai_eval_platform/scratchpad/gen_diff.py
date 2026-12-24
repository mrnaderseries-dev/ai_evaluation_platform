import subprocess, os, difflib

base='src/ai_eval_platform'
files=['__init__.py','change_analysis.py','dataset_matcher.py','domain.py','planner.py','strategies.py']

out=[]
for fn in files:
    head_path=f'{base}/planning/{fn}'
    alt_path=f'{base}/routing/planning/{fn}'
    head=subprocess.check_output(['git','show',f'HEAD:{head_path}'],text=True)
    alt=open(alt_path,encoding='utf-8').read() if os.path.exists(alt_path) else ''
    diff=list(difflib.unified_diff(head.splitlines(),alt.splitlines(),fromfile=f'HEAD/{fn}',tofile=f'routing/planning/{fn}',lineterm=''))
    out.append(f'===== {fn} =====')
    out.append(f'HEAD lines: {len(head.splitlines())}, alt lines: {len(alt.splitlines())}')
    out.append('\n'.join(diff))
    out.append('')

# integration
fn='integration.py'
head_path=f'{base}/planning/{fn}'
alt_path=f'{base}/routing/planning/{fn}'
try:
    head=subprocess.check_output(['git','show',f'HEAD:{head_path}'],text=True)
except subprocess.CalledProcessError:
    head='<<NOT IN HEAD (untracked)>>'
alt=open(alt_path,encoding='utf-8').read() if os.path.exists(alt_path) else ''
out.append(f'===== {fn} =====')
out.append(f'HEAD: {head if head.startswith("<<") else len(head.splitlines())+" lines"}, alt: {len(alt.splitlines())} lines')
if not head.startswith('<<'):
    diff=list(difflib.unified_diff(head.splitlines(),alt.splitlines(),fromfile=f'HEAD/{fn}',tofile=f'routing/planning/{fn}',lineterm=''))
    out.append('\n'.join(diff))
else:
    out.append('--- HEAD version absent; showing alt file head ---')
    out.append(alt[:2000])

open('scratchpad/diff_all.txt','w',encoding='utf-8').write('\n'.join(out))
print('done')