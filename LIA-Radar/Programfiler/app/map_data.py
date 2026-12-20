"""Shared company map data for the full map and dashboard mini-map."""
from app.db import get_connection


def get_map_points() -> list[dict]:
    """Return coordinate-bearing company profiles and their shared summary data."""
    query = """
        SELECT c.id, c.name, c.website, c.street_address, c.location, c.county, c.latitude, c.longitude,
               c.coordinate_precision,
               COALESCE(d.signal_count, 0) AS signal_count,
               COALESCE(d.active_count, 0) AS active_count,
               COALESCE(o.opportunity_count, 0) AS opportunity_count,
               COALESCE(tags.categories, '') AS categories,
               COALESCE(tags.statuses, '') AS statuses
        FROM companies c
        LEFT JOIN (
            SELECT company_id, COUNT(*) AS signal_count,
                   SUM(CASE WHEN status = 'active_opportunity' THEN 1 ELSE 0 END) AS active_count
            FROM company_discoveries WHERE company_id IS NOT NULL GROUP BY company_id
        ) d ON d.company_id = c.id
        LEFT JOIN (
            SELECT company_id, COUNT(*) AS opportunity_count
            FROM opportunities WHERE company_id IS NOT NULL GROUP BY company_id
        ) o ON o.company_id = c.id
        LEFT JOIN (
            SELECT company_id, GROUP_CONCAT(DISTINCT category) AS categories,
                   GROUP_CONCAT(DISTINCT status) AS statuses
            FROM (
                SELECT cd.company_id, cdc.category, cd.status
                FROM company_discoveries cd
                LEFT JOIN company_discovery_categories cdc ON cdc.discovery_id = cd.id
                WHERE cd.company_id IS NOT NULL
                UNION ALL
                SELECT company_id, category, NULL AS status
                FROM opportunities WHERE company_id IS NOT NULL
            ) tag_rows
            GROUP BY company_id
        ) tags ON tags.company_id = c.id
        WHERE c.latitude IS NOT NULL AND c.longitude IS NOT NULL
        ORDER BY c.name COLLATE NOCASE, c.id
    """
    with get_connection() as conn:
        rows = conn.execute(query).fetchall()
    points = []
    for row in rows:
        point = dict(row)
        point["categories"] = [x for x in (point["categories"] or "").split(",") if x]
        point["statuses"] = [x for x in (point["statuses"] or "").split(",") if x]
        point["profile_path"] = f"/foretag/{point['id']}"
        points.append(point)
    return points


def get_unmapped_companies(limit: int = 100) -> list[dict]:
    with get_connection() as conn:
        return [dict(row) for row in conn.execute(
            """SELECT id, name, street_address, location, county FROM companies
               WHERE latitude IS NULL OR longitude IS NULL
               ORDER BY name COLLATE NOCASE, id LIMIT ?""",
            (limit,),
        ).fetchall()]


def get_company_counts() -> tuple[int, int]:
    with get_connection() as conn:
        row = conn.execute(
            """SELECT COUNT(*),
                      SUM(CASE WHEN latitude IS NOT NULL AND longitude IS NOT NULL THEN 1 ELSE 0 END)
               FROM companies"""
        ).fetchone()
    return row[0] or 0, row[1] or 0
