from pathlib import Path

Path("sales.csv").write_text("month,sum\n2031-02,900\n2031-03,1200\n", encoding="utf-8")
print("Wrote sales.csv")
