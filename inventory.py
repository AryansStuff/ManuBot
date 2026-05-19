import math
import db


def allocate_for_request(material, length_per_part, needs_factory_edge, quantity):
    if length_per_part <= 0 or quantity <= 0:
        return [], quantity

    candidates = db.list_available_stock(material, needs_factory_edge)

    if needs_factory_edge:
        candidates.sort(key=lambda s: (s["length"], s["code"]))
    else:
        candidates.sort(key=lambda s: (s["factory_edge"], s["length"], s["code"]))

    allocation = []
    remaining = quantity

    for s in candidates:
        if remaining <= 0:
            break
        max_from_piece = math.floor(s["length"] / length_per_part)
        if max_from_piece <= 0:
            continue
        take = min(max_from_piece, remaining)
        allocation.append({
            "stock_code": s["code"],
            "stock_length": s["length"],
            "factory_edge": bool(s["factory_edge"]),
            "parts_from_this": take,
        })
        remaining -= take

    return allocation, remaining
