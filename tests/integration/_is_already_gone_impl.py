# This file is temporary only. We use it to compute a robust replacement
# string for _is_already_gone in kafka_support.py.
from pathlib import Path
import re
src = Path("tests/integration/kafka_support.py").read_text(encoding="utf-8")
m = re.search(r"def _is_already_gone\([^)]*\):[^\n]*\n(?: {4}.*\n)+", src)
print("FOUND:", bool(m))
if m:
    print(repr(m.group(0)))
else:
    print("NOT FOUND - printing last 60 lines as fallback")
    print("\n".join(src.splitlines()[-60:]))
