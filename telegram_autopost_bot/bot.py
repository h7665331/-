from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from config import settings
from database import Database
from handlers import admin, extras, user
from monitor import BotMonitor
from webapp import MiniAppServer
from worker import AccountWorkerManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("bot")


async def main() -> None:
    db = Database(settings.db_path)
    await db.connect()

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())
    worker = AccountWorkerManager(db=db, bot=bot)
    monitor = BotMonitor(db=db, bot=bot, worker=worker)
    webapp = MiniAppServer(db=db, worker=worker)

    dp.include_router(admin.router)
    dp.include_router(extras.router)
    dp.include_router(user.router)

    await worker.restore_running_accounts()
    monitor.start()
    if settings.webapp_url:
        await webapp.start()

    logger.info("Bot started successfully.")
    try:
        await dp.start_polling(bot, db=db, worker=worker)
    finally:
        await webapp.stop()
        await monitor.stop()
        await worker.shutdown()
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot stopped.")
