"""Join routes calculated from the foreign keys, so that the model does not have to guess them."""
from collections import deque

from models.schemas import RelationalSchema

MAX_STEPS = 4


def _condition(table, fk) -> str:
    return f"{table}.{fk.column} = {fk.ref_table}.{fk.ref_column}"


def indirect_routes(schema: RelationalSchema) -> list[str]:
    """Tables that are linked only through others, following many-to-one keys (no row is duplicated)."""
    tables, routes = schema.by_key(), []
    for start in tables:
        queue, seen = deque([(start, [])]), {start}
        while queue:
            current, path = queue.popleft()
            if len(path) == MAX_STEPS:
                continue
            for fk in tables[current].foreign_keys:
                if fk.ref_table in seen:
                    continue
                seen.add(fk.ref_table)
                longer = path + [_condition(current, fk)]
                queue.append((fk.ref_table, longer))
                if len(longer) > 1:
                    routes.append(f"{start} to {fk.ref_table}: " + " AND ".join(longer))
    return routes


def route_between(schema: RelationalSchema, start: str, end: str) -> list[str] | None:
    """Shortest list of join conditions between two tables, in any direction."""
    neighbours: dict[str, list] = {}
    for key, table in schema.by_key().items():
        for fk in table.foreign_keys:
            neighbours.setdefault(key, []).append((fk.ref_table, _condition(key, fk)))
            neighbours.setdefault(fk.ref_table, []).append((key, _condition(key, fk)))
    queue, seen = deque([(start, [])]), {start}
    while queue:
        current, path = queue.popleft()
        if current == end:
            return path
        for other, condition in neighbours.get(current, []):
            if other not in seen:
                seen.add(other)
                queue.append((other, path + [condition]))
    return None
