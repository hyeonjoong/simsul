import json
from pathlib import Path

index = {}
for page in sorted(Path("pages").glob("*.txt")):
    for word in page.read_text(encoding="utf-8").split():
        index.setdefault(word, []).append(page.name)
Path("index.json").write_text(json.dumps(index, sort_keys=True) + "\n", encoding="utf-8")
print(f"Indexed {len(index)} words")
