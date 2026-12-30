import shutil
import sys

for name in sys.argv[1:]:
    shutil.copy(name, "outbox")
print(f"Published {len(sys.argv) - 1} file to outbox.")
