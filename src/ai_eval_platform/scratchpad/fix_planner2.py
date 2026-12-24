p = 'src/ai_eval_platform/planning/planner.py'
s = open(p).read()
old = '''        metadata: dict[str, Any] = {
            "change_id": request.changes.change_id,'''
new = '''        metadata: dict[str, Any] = {
            "allowed_dataset_version_ids": list(
                request.allowed_dataset_version_ids
            ),
            "change_id": request.changes.change_id,'''
assert old in s, 'metadata anchor not found'
s = s.replace(old, new, 1)
open(p, 'w').write(s)
print('ok')