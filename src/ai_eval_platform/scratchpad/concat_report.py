parts = [
    'src/ai_eval_platform/scratchpad/rp1.txt',
    'src/ai_eval_platform/scratchpad/rp2.txt',
    'src/ai_eval_platform/scratchpad/rp3.txt',
]
out = open('MMMD.md', 'w', encoding='utf-8')
for p in parts:
    out.write(open(p, encoding='utf-8').read())
    out.write('\n')
out.close()
print('written')
EOF