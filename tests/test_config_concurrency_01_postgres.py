import asyncio
from unittest import skipUnless

from sqlalchemy import select

from app.models.config_model import Config
from app.services.config_service import set_config_value
from tests.postgres_support import POSTGRES_TEST_DATABASE_URL, PostgresSchemaTestCase


@skipUnless(
    POSTGRES_TEST_DATABASE_URL,
    "set MUSICROOM_POSTGRES_TEST_DATABASE_URL to run Postgres concurrency tests",
)
class ConfigConcurrencyPostgresTests(PostgresSchemaTestCase):
    async def test_concurrent_first_insert_for_new_key_succeeds(self) -> None:
        start = asyncio.Event()
        sessions = [self.sessionmaker(), self.sessionmaker()]
        for session in sessions:
            await session.__aenter__()

        async def attempt(session, value: str) -> Config:
            await start.wait()
            return await asyncio.wait_for(
                set_config_value(session, "brand_new_key", value),
                timeout=10,
            )

        try:
            tasks = [
                asyncio.create_task(attempt(sessions[0], "one")),
                asyncio.create_task(attempt(sessions[1], "two")),
            ]
            await asyncio.sleep(0)
            start.set()
            results = await asyncio.wait_for(
                asyncio.gather(*tasks),
                timeout=15,
            )
        finally:
            for session in sessions:
                await session.__aexit__(None, None, None)

        self.assertEqual(2, len(results))
        self.assertEqual({"brand_new_key"}, {row.key for row in results})
        self.assertEqual({"one", "two"}, {row.value for row in results})

        async with self.sessionmaker() as db:
            rows = (
                (await db.execute(select(Config).where(Config.key == "brand_new_key")))
                .scalars()
                .all()
            )

        self.assertEqual(1, len(rows))
        self.assertIn(rows[0].value, {"one", "two"})
