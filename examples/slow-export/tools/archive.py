import shutil
import sys
from pathlib import Path

Path("archive").mkdir(exist_ok=True)
shutil.copy(sys.argv[1], "archive")
print(f"Archived {sys.argv[1]}")
