"""
Точечный пересчёт экономики для уже сохранённых записей (без похода на сайт).
Использует уже сохранённые subject/unit/quantity/win_price/actual_paid_price/
amount/delivery_cost — пересчитывает total_volume_liters (liters_from_unit +
volume_per_unit_from_subject fallback) и экономику (is_liquid_record,
unit_price_win/margin_pct/net_profit/is_profitable) по той же формуле, что
теперь в parse_detail(). Обновляет в БД только записи, где пересчитанное
значение net_profit реально отличается от сохранённого.
"""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import importlib
P = importlib.import_module("ЕУТВУК")

AUDIT_LOG = os.path.join(P.CACHE_DIR, "backfill_liquid_economics_audit.jsonl")


def recompute(unit, subject, quantity, win_price, actual_paid_price, amount, delivery_cost):
    qty = float(quantity or 0)
    liters = P.liters_from_unit(unit, qty)
    if liters is None and qty > 0:
        vol = P.volume_per_unit_from_subject(subject or "")
        liters = round(vol * qty, 3) if vol is not None else 0.0
    total_liters = liters or 0

    wp = float(actual_paid_price or 0) or float(win_price or 0) or float(amount or 0)
    dc = float(delivery_cost or 0)

    out = {"total_volume_liters": liters, "unit_price_win": 0.0, "margin_pct": 0,
           "net_profit": 0, "our_rec_bid": 0.0, "is_profitable": ""}

    if qty > 0 and wp > 0:
        is_liquid = P.is_liquid_record(unit, total_liters, subject)
        our_bid = wp * 0.95
        computed_price_per_liter = (wp / total_liters) if (is_liquid and total_liters > 0) else None

        # Та же защита от абсурдных цен, что уже есть в passes_filter() для
        # обычного пайплайна (50-10000 тг/л) — иначе опечатки в тексте вида
        # "0,100мл" вместо "100мл" или упоминание объёма другого компонента
        # комплекта в описании дают цену в десятки/сотни миллионов тг/л.
        if computed_price_per_liter is not None and not (P.UNIT_PRICE_MIN <= computed_price_per_liter <= P.UNIT_PRICE_MAX):
            is_liquid = False

        if is_liquid and total_liters > 0:
            unit_price_win = wp / total_liters
            our_bid_per_liter = our_bid / total_liters
            fcp = P.BASE_COST_PER_LITER + dc
            margin_per_liter = our_bid_per_liter - fcp
            net_profit = margin_per_liter * total_liters
            if our_bid_per_liter > 0 and (margin_per_liter / our_bid_per_liter) >= 0.10:
                is_profitable = "Да"
            elif margin_per_liter >= 0:
                is_profitable = "Риск"
            else:
                is_profitable = "Убыток"
            margin_pct = round(margin_per_liter / our_bid_per_liter * 100, 1) if our_bid_per_liter else 0
            net_profit = round(net_profit, 0)
        else:
            unit_price_win = wp / qty
            margin_pct, net_profit, is_profitable = 0, 0, "Н/Д"

        out.update({
            "unit_price_win": round(unit_price_win, 2),
            "margin_pct": margin_pct,
            "net_profit": net_profit,
            "our_rec_bid": round(our_bid, 0),
            "is_profitable": is_profitable,
        })

    return out


def main():
    conn = P.get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT id, unit, subject, quantity, win_price, actual_paid_price, amount,
               delivery_cost, keyword, logistics_zone, total_volume_liters,
               unit_price_win, margin_pct, net_profit, is_profitable
        FROM tenders
    """)
    rows = cur.fetchall()
    cols = ["id","unit","subject","quantity","win_price","actual_paid_price","amount",
            "delivery_cost","keyword","logistics_zone","total_volume_liters",
            "unit_price_win","margin_pct","net_profit","is_profitable"]
    print(f"Всего записей в БД: {len(rows)}")

    changed = []
    for r in rows:
        d = dict(zip(cols, r))
        new = recompute(d["unit"], d["subject"], d["quantity"], d["win_price"],
                         d["actual_paid_price"], d["amount"], d["delivery_cost"])

        old_net = float(d["net_profit"] or 0)
        new_net = float(new["net_profit"] or 0)
        old_liters = float(d["total_volume_liters"] or 0)
        new_liters = float(new["total_volume_liters"] or 0)

        if abs(old_net - new_net) > 0.5 or abs(old_liters - new_liters) > 0.001:
            changed.append((d, new))

    print(f"Записей, где пересчёт реально что-то меняет: {len(changed)}")

    with open(AUDIT_LOG, "w", encoding="utf-8") as f:
        for d, new in changed:
            cur.execute("""
                UPDATE tenders SET
                    total_volume_liters=%(total_volume_liters)s,
                    unit_price_win=%(unit_price_win)s,
                    margin_pct=%(margin_pct)s,
                    net_profit=%(net_profit)s,
                    our_rec_bid=%(our_rec_bid)s,
                    is_profitable=%(is_profitable)s
                WHERE id=%(id)s
            """, {**new, "id": d["id"]})
            f.write(json.dumps({
                "id": d["id"], "unit": d["unit"], "keyword": d["keyword"],
                "old_net_profit": float(d["net_profit"] or 0), "new_net_profit": float(new["net_profit"] or 0),
                "old_liters": float(d["total_volume_liters"] or 0), "new_liters": float(new["total_volume_liters"] or 0),
                "old_is_profitable": d["is_profitable"], "new_is_profitable": new["is_profitable"],
            }, ensure_ascii=False) + "\n")

    conn.commit()
    cur.close(); conn.close()
    print(f"Обновлено записей: {len(changed)}")
    print(f"Аудит-лог: {AUDIT_LOG}")


if __name__ == "__main__":
    main()
