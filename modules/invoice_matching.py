"""Bounded, read-only invoice suggestions. Money is always integer cents."""
from math import gcd, isqrt


def suggest(rows, target, limit=100):
    """Prefer a single invoice or a pair, otherwise search subset sums.

    Checkpoints keep memory bounded. Large inputs retain the single/pair
    search and a greedy candidate instead of allocating by an arbitrary budget.
    """
    pool = sorted((row for row in rows if 0 < int(row['amount_cents']) <= target),
                  key=lambda row: -int(row['amount_cents']))
    best = []
    remaining = target
    seen = {}
    for row in pool:
        amount = int(row['amount_cents'])
        if amount == target:
            return [row]
        if limit >= 2 and target - amount in seen:
            return [seen[target - amount], row]
        seen[amount] = row
        if amount <= remaining and len(best) < limit:
            best.append(row)
            remaining -= amount
    if not remaining or len(pool) < 2 or limit < 2:
        return best

    unit = gcd(*(int(row['amount_cents']) for row in pool))
    cap = target // unit
    block = isqrt(len(pool)) + 1
    if cap > 4_000_000 or cap * len(pool) > 1_200_000_000 or cap * block > 100_000_000:
        return best
    mask = (1 << (cap + 1)) - 1
    sums = 1
    checkpoints = []
    for i, row in enumerate(pool):
        if i % block == 0:
            checkpoints.append(sums)
        sums |= (sums << (int(row['amount_cents']) // unit)) & mask
        if sums.bit_length() == cap + 1:
            break
    goal = sums.bit_length() - 1
    if goal * unit <= target - remaining:
        return best
    chosen = []
    for index in reversed(range(len(checkpoints))):
        start = index * block
        before = checkpoints[index]
        history = []
        for row in pool[start:min(start + block, i + 1)]:
            step = int(row['amount_cents']) // unit
            history.append((before, step, row))
            before |= (before << step) & mask
        for previous, step, row in reversed(history):
            if not (previous >> goal) & 1:
                chosen.append(row)
                goal -= step
                if len(chosen) > limit:
                    return best
            if goal == 0:
                return chosen[::-1]
    return best
