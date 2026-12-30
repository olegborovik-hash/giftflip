from giftflip.portals import PortalsPublic

c = PortalsPublic()
cols = c.collections(limit=100)
cols.sort(key=lambda x: int(x.get("sales_24h_count") or 0), reverse=True)
vol = c.market_volume()
print("MARKET VOLUME 24h:", vol)
print(f"{'collection':24} {'floor':>8} {'sales24':>7} {'listed':>7} {'turnover':>8} {'day_vol':>12} {'avg_sale1h':>10}")
tot_sales = tot_listed = 0
tot_vol = 0.0
for col in cols[:20]:
    listed = int(col.get("listed_count") or 0)
    sales = int(col.get("sales_24h_count") or 0)
    tot_sales += sales
    tot_listed += listed
    tot_vol += float(col.get("day_volume") or 0)
    avg = ""
    try:
        m = c.metrics(col["id"], group_by="hour")
        hist = m.get("history") or []
        if hist:
            avg = f"{float(hist[-1].get('avg_price') or 0):.2f}"
    except Exception as exc:
        avg = "err"
    print(f"{col['name'][:24]:24} {float(col['floor_price']):8.2f} {sales:7d} {listed:7d} "
          f"{(sales/listed if listed else 0):8.2f} {float(col['day_volume']):12.2f} {avg:>10}")
print(f"top20 totals: sales24={tot_sales} listed={tot_listed} turnover={tot_sales/tot_listed:.2f} day_volume={tot_vol:.2f}")
