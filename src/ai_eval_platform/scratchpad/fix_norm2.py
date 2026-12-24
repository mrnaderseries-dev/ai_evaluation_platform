p = 'src/ai_eval_platform/planning/planner.py'
s = open(p).read()
old = '        object.__setattr__(\n            self, "advisory_suggestions", tuple(self.advisory_suggestions)\n        )\n'
new = old + '        object.__setattr__(\n            self, "allowed_dataset_version_ids", tuple(self.allowed_dataset_version_ids)\n        )\n'
assert old in s, 'anchor not found'
s = s.replace(old, new, 1)
open(p, 'w').write(s)
print('ok')
EOF