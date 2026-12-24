p = 'src/ai_eval_platform/planning/planner.py'
s = open(p).read()
old = '        object.__setattr__(self, "advisory_suggestions", tuple(self.advisory_suggestions))\n'
new = old + '        object.__setattr__(self, "allowed_dataset_version_ids", tuple(self.allowed_dataset_version_ids))\n'
assert old in s, 'anchor not found'
s = s.replace(old, new, 1)
open(p, 'w').write(s)
print('ok')
EOF