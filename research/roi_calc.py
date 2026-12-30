F = 8.75
fee = 0.02
offer_fee = 0.01
target = 0.3
offer = round(F * (1 - fee) - offer_fee - target, 2)
resale = F - 0.01
profit = round(resale * (1 - fee) - offer - offer_fee, 4)
disc = (1 - offer / F) * 100
print(f"floor={F} offer={offer} discount={disc:.2f}% resale={resale} profit={profit}")

n = 100
capital = n * offer
fees = n * offer_fee
print(f"\n{n} offers: capital locked={capital:.2f} GRAM, placement fees={fees:.2f} GRAM")
print(f"fills needed to cover fees: {fees / profit:.1f}")
print("\naccepts/day -> profit/day (after fees), %/day on capital, %/month (simple):")
for p in (0.005, 0.01, 0.02, 0.05, 0.10, 0.20):
    fills = n * p
    net = fills * profit
    roi_d = net / capital * 100
    print(f"  p={p*100:4.1f}%/day -> {fills:4.1f} fills -> {net:5.2f} GRAM/day -> {roi_d:5.3f}%/day -> {roi_d*30:5.1f}%/mo")

print("\nfixed target=0.3 discount by floor:")
for f in (8.75, 10, 12, 16, 30, 50, 100, 300):
    o = round(f * (1 - fee) - offer_fee - target, 2)
    print(f"  floor={f:6.2f}: offer={o:7.2f} discount={(1 - o / f) * 100:5.2f}%")
