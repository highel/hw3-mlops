async def seed_domain(pool, state: dict, drop_created: bool = False) -> dict:
    """Загружает исходное состояние. Созданные обращения сохраняются, если drop_created=False."""
    async with pool.connection() as conn, conn.transaction():
        for o in state["organizations"]:
            await conn.execute(
                """INSERT INTO domain.organizations
                       (org_id,name,plan,region,seats,seats_used,storage_used_gib,billing_status,renewal_date,storage_limit_gib)
                       VALUES (%(org_id)s,%(name)s,%(plan)s,%(region)s,%(seats)s,
                       %(seats_used)s,%(storage_used_gib)s,%(billing_status)s,%(renewal_date)s,%(storage_limit_gib)s)
                   ON CONFLICT (org_id) DO UPDATE SET name=EXCLUDED.name, plan=EXCLUDED.plan,
                       region=EXCLUDED.region, seats=EXCLUDED.seats, seats_used=EXCLUDED.seats_used,
                       storage_used_gib=EXCLUDED.storage_used_gib, billing_status=EXCLUDED.billing_status,
                       renewal_date=EXCLUDED.renewal_date, storage_limit_gib=EXCLUDED.storage_limit_gib""",
                {
                    "seats": None,
                    "seats_used": None,
                    "billing_status": None,
                    "renewal_date": None,
                    "storage_limit_gib": None,
                    **o,
                },
            )
        for u in state["users"]:
            await conn.execute(
                """INSERT INTO domain.users VALUES (%(user_id)s,%(login)s,%(display_name)s,%(org_id)s,%(role)s)
                   ON CONFLICT (user_id) DO UPDATE SET login=EXCLUDED.login,
                       display_name=EXCLUDED.display_name, org_id=EXCLUDED.org_id, role=EXCLUDED.role""",
                u,
            )
        for s in state["services"]:
            await conn.execute(
                "INSERT INTO domain.services VALUES (%(service_id)s,%(name)s) "
                "ON CONFLICT (service_id) DO UPDATE SET name=EXCLUDED.name",
                s,
            )
        for s in state["service_status"]:
            await conn.execute(
                """INSERT INTO domain.service_status VALUES (%(region)s,%(service_id)s,%(status)s,
                       %(incident_id)s,%(message)s,%(updated_at)s)
                   ON CONFLICT (region, service_id) DO UPDATE SET status=EXCLUDED.status,
                       incident_id=EXCLUDED.incident_id, message=EXCLUDED.message, updated_at=EXCLUDED.updated_at""",
                {"updated_at": None, **s},
            )
        if drop_created:
            await conn.execute("DELETE FROM domain.tickets WHERE NOT seeded")
            await conn.execute("DELETE FROM domain.faults")
        # Удаляем записи старого набора данных курса, сохраняя все обращения пользователей.
        await conn.execute(
            "DELETE FROM domain.tickets WHERE seeded AND ticket_id <> ALL(%s)",
            ([ticket["ticket_id"] for ticket in state["tickets"]],),
        )
        for t in state["tickets"]:
            await conn.execute(
                """INSERT INTO domain.tickets (ticket_id, org_id, user_id, subject, description, status, priority,
                       created_at, updated_at, resolution, seeded, service_id)
                   VALUES (%(ticket_id)s,%(org_id)s,%(user_id)s,%(subject)s,%(description)s,%(status)s,
                       %(priority)s,%(created_at)s,%(updated_at)s,%(resolution)s, true,%(service_id)s)
                   ON CONFLICT (ticket_id) DO UPDATE SET status=EXCLUDED.status, subject=EXCLUDED.subject,
                       org_id=EXCLUDED.org_id, user_id=EXCLUDED.user_id, priority=EXCLUDED.priority, service_id=EXCLUDED.service_id,
                       description=EXCLUDED.description, created_at=EXCLUDED.created_at, updated_at=EXCLUDED.updated_at,
                       resolution=EXCLUDED.resolution""",
                {
                    "created_at": None,
                    "updated_at": None,
                    "resolution": None,
                    "service_id": None,
                    **t,
                },
            )
        created = (
            await (await conn.execute("SELECT count(*) AS n FROM domain.tickets WHERE NOT seeded")).fetchone()
        )["n"]
    return {
        "organizations": len(state["organizations"]),
        "tickets_seeded": len(state["tickets"]),
        "tickets_created_kept": created,
    }
