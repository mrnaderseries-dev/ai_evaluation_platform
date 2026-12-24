p = 'src/ai_eval_platform/planning/planner.py'
s = open(p).read()
old = '''        matches, gaps = self._matcher.match(
            requirements,
            request.datasets,
            agent_type=request.agent.agent_type,
        )'''
new = '''        matches, gaps = self._matcher.match(
            requirements,
            request.datasets,
            agent_type=request.agent.agent_type,
            allowed_dataset_version_ids=request.allowed_dataset_version_ids,
        )'''
assert old in s, 'matcher call not found'
s = s.replace(old, new, 1)
open(p, 'w').write(s)
print('ok')
'''