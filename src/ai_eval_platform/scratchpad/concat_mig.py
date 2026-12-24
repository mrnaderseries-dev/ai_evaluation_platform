parts=['src/ai_eval_platform/scratchpad/mig1.txt','src/ai_eval_platform/scratchpad/mig2.txt','src/ai_eval_platform/scratchpad/mig3.txt']
out=open('MIGRATION_DIAGNOSIS.md','w',encoding='utf-8')
for p in parts:
    out.write(open(p,encoding='utf-8').read())
    out.write('\n')
out.close()
print('done')