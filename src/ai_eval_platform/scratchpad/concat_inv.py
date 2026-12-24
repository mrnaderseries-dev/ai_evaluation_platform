parts = [
    'src/ai_eval_platform/scratchpad/inv1.txt',
    'src/ai_eval_platform/scratchpad/inv2a.txt',
    'src/ai_eval_platform/scratchpad/inv2b.txt',
]
out = open('INVESTIGATION.md', 'w', encoding='utf-8')
for p in parts:
    out.write(open(p, encoding='utf-8').read())
    out.write('\n')
out.close()
print('written')
EOF