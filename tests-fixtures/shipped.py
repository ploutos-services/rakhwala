"""The drivers and device types this build ships, as rows a test reads. Nothing in the application imports this."""
import json


def shipped_rows(*names):
    """The drivers and device types this build ships, each as a whole-row entry (table, match,
    columns) in the form the corrections have, so a check reads either kind the same way; only the named
    ones where names are given."""
    import register_publish as rp
    import register_store as rs
    out = []
    for name, (_file, key, _flatten) in rs.SHIPPED.items():
        for r in rs.shipped()[name]:
            if names and r[key] not in names:
                continue
            cols = {k: (json.loads(v) if k in ("state", "actions") else v) for k, v in r.items()
                    if k != key}
            out.append({"table": rp.SETS_TO_TABLE[name], "door": "row", "match": {key: r[key]},
                        "columns": cols})
    return out
