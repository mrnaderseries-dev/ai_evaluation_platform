p = 'src/ai_eval_platform/planning/integration.py'
s = open(p).read()
old = '''        # Step 1: route the agent (validates descriptor and resolves strategy)
        self._dispatcher.dispatch(routing_descriptor)

        # Step 2: translate to planning descriptor
        planning_agent = self._adapter.adapt(routing_descriptor)'''
new = '''        # Step 1: route the agent (validates descriptor and resolves strategy)
        routing_result = self._dispatcher.dispatch(routing_descriptor)

        # Step 2: translate to planning descriptor
        planning_agent = self._adapter.adapt(routing_descriptor)'''
assert old in s, 'step1 anchor not found'
s = s.replace(old, new, 1)
open(p, 'w').write(s)
print('ok')