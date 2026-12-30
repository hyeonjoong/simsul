import sys
import tomllib
from pathlib import Path

d = tomllib.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
if not isinstance(d["server"]["port"], int):
    sys.exit("port must be a whole number")
Path("config.checked").write_text("valid\n", encoding="utf-8")
print("config.toml is valid")
