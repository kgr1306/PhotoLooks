"""寫回結果的判定（PLAN.md 13.4）。正常寫入與當機恢復用同一套。"""

from photolooks import params


def changed_keys(before, now):
    return sorted(k for k in before.keys() | now.keys() if before.get(k) != now.get(k))


def classify(before, intent, now):
    """before：寫入前完整設定；intent：送出的值；now：現在的完整設定。

    回傳 before / target / system_partial / external_change / unknown。
    """
    changed = changed_keys(before, now)
    if not changed:
        # 本來就等於目標時，也算已達成
        return "target" if all(params.within(k, v, now.get(k)) for k, v in intent.items()) else "before"
    outside = [k for k in changed if k not in intent]
    inside = [k for k in changed if k in intent]
    if outside:
        return "unknown" if inside else "external_change"
    if all(params.within(k, v, now.get(k)) for k, v in intent.items()):
        return "target"
    if all(params.within(k, intent[k], now.get(k)) for k in inside):
        return "system_partial"
    return "unknown"


def differences(expected, now, limit=12):
    """給使用者看的差異清單。"""
    return [{"key": k, "expected": expected.get(k), "actual": now.get(k)}
            for k in changed_keys(expected, now)
            if not isinstance(expected.get(k, now.get(k)), (dict, list))][:limit] or \
           [{"key": k, "expected": None, "actual": None} for k in changed_keys(expected, now)[:limit]]
