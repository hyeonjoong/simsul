import argparse

ap = argparse.ArgumentParser(prog="list-orders")
ap.add_argument("--from", dest="start", type=int, default=1, help="first order to print")
a = ap.parse_args()
orders = [(i, i) for i in range(a.start, 41)]
print(f"{len(orders)} orders")
for number, amount in orders:
    print(f"{number},{amount}")
