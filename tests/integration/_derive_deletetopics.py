import dis, marshal
from pathlib import Path
p = Path("tests/integration/__pycache__/kafka_support.cpython-312.pyc")
data = p.read_bytes()
code = marshal.loads(data[16:])
for c in code.co_consts:
    if hasattr(c,'co_name') and c.co_name=='delete_topics_quietly':
        print("dis for delete_topics_quietly:")
        dis.dis(c)
        print("\n--- constants used ---")
        for i,cc in enumerate(c.co_consts[:40]):
            print(i, type(cc).__name__, cc)
        break
