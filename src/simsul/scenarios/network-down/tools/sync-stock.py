from pathlib import Path

ROWS = "item,count,as_of\nlamp,14,2031-03-14\nchair,3,2031-03-14\ntable,0,2031-03-14\n"
Path("stock.csv").write_text(ROWS, encoding="utf-8")
print("Wrote 3 items to stock.csv")
