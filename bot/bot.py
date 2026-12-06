# ==========================================
# bot.py — ГЛАВНЫЙ ЗАПУСКНОЙ СКРИПТ (v1.4)
# ==========================================

import sys
import os
import logging
import asyncio
import shutil
import configparser
import argparse
import time
from pathlib import Path
from logging.handlers import RotatingFileHandler

from aiogram import Bot, Dispatcher, types
from aiogram.types import InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
import aiohttp

from .telegram_transport import create_telegram_session, read_telegram_proxy_url
from .user_manager import UserManager
from .handlers import router, task_lock_manager
from .folder_setup import folder_setup_loop

# ✅ Yandex-подсистема: конфиг и состояние
from . import yandex_state
from pptx2png_core.yandex_disk import YandexDiskClient
from .yandex_state import yd_active_tasks, yd_active_uploads, yd_session_lock


# ==========================================
# 1. НАСТРОЙКА ОКРУЖЕНИЯ
# ==========================================

def setup_environment():
    app_dir = Path(__file__).resolve().parent
    script_dir = str(app_dir.parent)
    env_name = os.path.basename(script_dir)

    parser = argparse.ArgumentParser(description="PPTX2PNG Telegram Bot")
    parser.add_argument("--log-dir", type=str, help="Путь к папке логов")
    parser.add_argument("--shm-dir", type=str, help="Путь к временной папке в RAM-диске")
    args, unknown = parser.parse_known_args()

    config_path = app_dir / "config.ini"
    if not config_path.exists():
        config_path = Path(script_dir) / "config.ini"
    settings_path = app_dir / "settings.ini"

    config = configparser.ConfigParser()
    settings_config = configparser.ConfigParser()

    if not config_path.exists():
        # ✅ v4.0.1: код возврата 1 — чтобы systemd/supervisor отличили
        # ошибку bootstrap'а от штатного завершения.
        print(
            f"❌ Ошибка: Файл секретов config.ini не найден по пути: {config_path}",
            file=sys.stderr,
        )
        sys.exit(1)
    config.read(config_path, encoding='utf-8')

    try:
        bot_token = config.get("Telegram", "BOT_TOKEN").strip()
        admin_id = int(config.get("Telegram", "ADMIN_ID").strip())
        telegram_proxy_url = read_telegram_proxy_url(config)
    except Exception as e:
        print(f"❌ Ошибка в config.ini: {e}", file=sys.stderr)
        sys.exit(1)

    if settings_path.exists():
        settings_config.read(settings_path, encoding='utf-8')

    if args.shm_dir:
        shm_dir = Path(args.shm_dir)
    else:
        try:
            base_shm = settings_config.get("Paths", "shm_dir").strip()
            if not base_shm:
                raise configparser.NoOptionError("shm_dir", "Paths")
            shm_dir = Path(base_shm) / env_name
        except (configparser.NoSectionError, configparser.NoOptionError):
            shm_dir = Path("/dev/shm/pptx2png_tasks") / env_name

    shm_dir.mkdir(parents=True, exist_ok=True)

    if args.log_dir:
        log_dir = args.log_dir
    else:
        try:
            base_log = settings_config.get("Paths", "log_dir").strip()
            if not base_log:
                raise configparser.NoOptionError("log_dir", "Paths")
            log_dir = base_log
        except (configparser.NoSectionError, configparser.NoOptionError):
            log_dir = os.path.join(str(shm_dir), "logs")

    os.makedirs(log_dir, exist_ok=True)

    # ──── Параметры Яндекс.Диска ────
    yandex_token = ""
    try:
        yandex_token = config.get("YandexDisk", "token").strip()
    except (configparser.NoSectionError, configparser.NoOptionError):
        yandex_token = ""

    yandex_base_path = settings_config.get("YandexDisk", "base_path", fallback="").strip()
    yandex_source_folder = settings_config.get("YandexDisk", "source_folder", fallback="Служение").strip()
    yandex_target_folder = settings_config.get("YandexDisk", "target_folder", fallback="Трансляция").strip()
    yandex_pptx2png_folder = settings_config.get("YandexDisk", "pptx2png_folder", fallback="pptx2png").strip()
    yandex_sermon_folder = settings_config.get("YandexDisk", "sermon_folder", fallback="проповедь - png").strip()
    yandex_opening_folder = settings_config.get(
        "YandexDisk", "opening_folder",
        fallback="Место из Слова Божьего перед служением",
    ).strip()
    yandex_sermon_keyword = settings_config.get("YandexDisk", "sermon_keyword", fallback="проповед").strip()
    if not yandex_sermon_keyword:
        logging.warning(
            "⚠️ sermon_keyword пустой — использую значение по умолчанию 'проповед'"
        )
        yandex_sermon_keyword = "проповед"
    yandex_template_file = settings_config.get(
        "YandexDisk", "template_file", fallback="template.yaml"
    ).strip()
    yandex_template_path = Path(yandex_template_file).expanduser()
    if not yandex_template_path.is_absolute():
        yandex_template_path = app_dir / yandex_template_path

    folder_setup_enabled = settings_config.getboolean(
        "FolderSetup", "enabled", fallback=True
    )
    folder_setup_interval_sec = settings_config.getint(
        "FolderSetup", "retry_interval_sec", fallback=600
    )

    # ✅ Таймауты и cleanup (из settings.ini, секция [Timeouts])
    prompt_timeout_sec = settings_config.getint(
        "Timeouts", "prompt_timeout_sec", fallback=1800
    )
    cleanup_interval_sec = settings_config.getint(
        "Timeouts", "cleanup_interval_sec", fallback=300
    )
    cleanup_max_age_sec = settings_config.getint(
        "Timeouts", "cleanup_max_age_sec", fallback=7200
    )

    # ✅ Валидация: все три значения должны быть > 0
    # Иначе: sleep(0) → мгновенно, cleanup_loop крутится в busy-loop,
    # свежие папки удаляются сразу.
    _invalid = []
    if prompt_timeout_sec <= 0:
        _invalid.append(
            f"Timeouts.prompt_timeout_sec={prompt_timeout_sec} (нужно > 0)"
        )
    if cleanup_interval_sec <= 0:
        _invalid.append(
            f"Timeouts.cleanup_interval_sec={cleanup_interval_sec} (нужно > 0)"
        )
    if cleanup_max_age_sec <= 0:
        _invalid.append(
            f"Timeouts.cleanup_max_age_sec={cleanup_max_age_sec} (нужно > 0)"
        )
    if folder_setup_interval_sec <= 0:
        _invalid.append(
            "FolderSetup.retry_interval_sec="
            f"{folder_setup_interval_sec} (нужно > 0)"
        )
    if _invalid:
        msg = (
            "❌ Ошибка в settings.ini:\n  "
            + "\n  ".join(_invalid)
        )
        print(msg, file=sys.stderr)
        sys.exit(1)

    # ✅ Категории слайдов (settings.ini, секция [SlideCategories])
    def _parse_keywords(raw: str) -> list:
        if not raw:
            return []
        return [kw.strip().lower() for kw in raw.split(",") if kw.strip()]

    sermon_keywords_raw = settings_config.get(
        "SlideCategories", "sermon_keywords",
        fallback=yandex_sermon_keyword,  # fallback на [YandexDisk]
    )
    opening_keywords_raw = settings_config.get(
        "SlideCategories", "opening_keywords",
        fallback="начало,в начале",
    )
    prayer_keywords_raw = settings_config.get(
        "SlideCategories", "prayer_keywords",
        fallback="молитва,молиться",
    )

    sermon_keywords = _parse_keywords(sermon_keywords_raw)
    opening_keywords = _parse_keywords(opening_keywords_raw)
    prayer_keywords = _parse_keywords(prayer_keywords_raw)

    if not sermon_keywords:
        logging.warning(
            "⚠️ sermon_keywords пустой — использую ['проповед', 'проповедь']"
        )
        sermon_keywords = ["проповед", "проповедь"]

    return {
        "script_dir": script_dir,
        "env_name": env_name,
        "bot_token": bot_token,
        "telegram_proxy_url": telegram_proxy_url,
        "admin_id": admin_id,
        "shm_dir": shm_dir,
        "log_dir": log_dir,
        "yandex_token": yandex_token,
        "yandex_base_path": yandex_base_path,
        "yandex_source_folder": yandex_source_folder,
        "yandex_target_folder": yandex_target_folder,
        "yandex_pptx2png_folder": yandex_pptx2png_folder,
        "yandex_sermon_folder": yandex_sermon_folder,
        "yandex_opening_folder": yandex_opening_folder,  # ✅ НОВОЕ
        "yandex_sermon_keyword": yandex_sermon_keyword,
        "yandex_template_file": yandex_template_file,
        "yandex_template_path": yandex_template_path,
        "folder_setup_enabled": folder_setup_enabled,
        "folder_setup_interval_sec": folder_setup_interval_sec,
        # ✅ Таймауты
        "prompt_timeout_sec": prompt_timeout_sec,
        "cleanup_interval_sec": cleanup_interval_sec,
        "cleanup_max_age_sec": cleanup_max_age_sec,
        # ✅ Категории слайдов
        "sermon_keywords": sermon_keywords,
        "opening_keywords": opening_keywords,
        "prayer_keywords": prayer_keywords,
    }


# ==========================================
# 2. НАСТРОЙКА ЛОГИРОВАНИЯ
# ==========================================

def setup_logging(log_dir: str):
    log_formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)

    info_handler = RotatingFileHandler(
        os.path.join(log_dir, "bot.log"),
        maxBytes=10 * 1024 * 1024, backupCount=5, encoding='utf-8'
    )
    info_handler.setLevel(logging.INFO)
    info_handler.setFormatter(log_formatter)
    root_logger.addHandler(info_handler)

    debug_handler = RotatingFileHandler(
        os.path.join(log_dir, "debug.log"),
        maxBytes=10 * 1024 * 1024, backupCount=3, encoding='utf-8'
    )
    debug_handler.setLevel(logging.DEBUG)
    debug_handler.setFormatter(log_formatter)
    root_logger.addHandler(debug_handler)

    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setLevel(logging.INFO)
    stdout_handler.setFormatter(log_formatter)
    root_logger.addHandler(stdout_handler)


# ==========================================
# 3. ОЧИСТКА ЗАДАЧ
# ==========================================

async def cleanup_old_tasks_async(shm_dir: Path, max_age_seconds: int = 7200):
    """
    Удаляет старые НЕактивные папки задач.
    Активные задачи (task_lock_manager + yd_active_tasks) не удаляются.
    """
    if not shm_dir.exists():
        return

    current_time = time.time()
    deleted = 0

    # Снимок активных Yandex-задач и загруженных для /sunday файлов.
    async with yd_session_lock:
        active_yd = set(yd_active_tasks) | set(yd_active_uploads)

    for item in shm_dir.iterdir():
        if not item.is_dir() or not item.name.startswith(
            ("task_", "yd_task_", "yd_upload_")
        ):
            continue
        task_id = item.name

        # Проверка обычных задач
        if await task_lock_manager.is_active(task_id):
            continue

        # Проверка Yandex-задач
        if task_id in active_yd:
            continue

        try:
            mtime = item.stat().st_mtime
            age_seconds = current_time - mtime
            if age_seconds > max_age_seconds:
                await asyncio.to_thread(shutil.rmtree, item)
                deleted += 1
                logging.info(f"🧹 Удалена старая папка {item.name} ({age_seconds/60:.1f} мин)")
        except Exception as e:
            logging.error(f"Ошибка обработки {item}: {e}")

    if deleted:
        logging.info(f"🧹 Очищено {deleted} старых папок")


async def cleanup_loop(shm_dir: Path, interval: int = 300, max_age: int = 7200):
    while True:
        await asyncio.sleep(interval)
        try:
            await cleanup_old_tasks_async(shm_dir, max_age)
        except Exception as e:
            logging.error(f"❌ Ошибка в cleanup_loop: {e}", exc_info=True)


# ==========================================
# 4. СОЗДАНИЕ БОТА И ДИСПЕТЧЕРА
# ==========================================

def create_bot_and_dispatcher(cfg: dict):
    bot = Bot(
        token=cfg["bot_token"],
        session=create_telegram_session(cfg.get("telegram_proxy_url")),
    )
    dp = Dispatcher()

    user_mgr = UserManager(admin_id=cfg["admin_id"], base_dir=Path(cfg["script_dir"]))
    http_session = aiohttp.ClientSession()

    # ──── Инициализация Яндекс.Диска ────
    if cfg["yandex_token"] and cfg["yandex_base_path"]:
        yandex_state.config.client = YandexDiskClient(
            cfg["yandex_token"],
            http_session,
        )
        yandex_state.config.base_path = cfg["yandex_base_path"]
        yandex_state.config.source_folder = cfg["yandex_source_folder"]
        yandex_state.config.target_folder = cfg["yandex_target_folder"]
        yandex_state.config.pptx2png_folder = cfg["yandex_pptx2png_folder"]
        yandex_state.config.sermon_folder = cfg["yandex_sermon_folder"]
        yandex_state.config.opening_folder = cfg["yandex_opening_folder"]  # ✅ НОВОЕ
        yandex_state.config.sermon_keyword = cfg["yandex_sermon_keyword"]
        yandex_state.config.template_file = cfg["yandex_template_file"]
        logging.info(f"✅ Яндекс.Диск инициализирован: {cfg['yandex_base_path']}")
    else:
        logging.warning("⚠️ Яндекс.Диск не настроен — /sunday будет недоступна")

    # ✅ Пробрасываем таймауты в yandex_state.config
    yandex_state.config.prompt_timeout_sec = cfg["prompt_timeout_sec"]
    logging.info(
        f"⏱️ Таймаут промпта: {cfg['prompt_timeout_sec']}s, "
        f"cleanup interval: {cfg['cleanup_interval_sec']}s, "
        f"max_age: {cfg['cleanup_max_age_sec']}s"
    )

    # ✅ Пробрасываем категории слайдов
    yandex_state.config.sermon_keywords = cfg["sermon_keywords"]
    yandex_state.config.opening_keywords = cfg["opening_keywords"]
    yandex_state.config.prayer_keywords = cfg["prayer_keywords"]
    logging.info(
        f"📂 Категории слайдов: "
        f"sermon={cfg['sermon_keywords']}, "
        f"opening={cfg['opening_keywords']}, "
        f"prayer={cfg['prayer_keywords']}"
    )

    def get_settings_keyboard(user_id):
        c = user_mgr.get_user_config(user_id)
        q_std = "✅ Standard" if c["quality"] == "standard" else "Standard"
        q_2k = "✅ 2K" if c["quality"] == "2k" else "2K"
        q_4k = "✅ 4K" if c["quality"] == "4k" else "4K"
        pdf_status = "✅ Да (ZIP + PDF)" if c["keep_pdf"] else "❌ Нет (Только ZIP)"

        # ✅ Тогглы категорий (по аналогии с PDF)
        sermon_status = "✅" if c.get("process_sermon", True) else "❌"
        opening_status = "✅" if c.get("process_opening", True) else "❌"
        other_status = "✅" if c.get("process_other", False) else "❌"

        b = InlineKeyboardBuilder()
        b.row(
            InlineKeyboardButton(text=q_std, callback_data="set_q_standard"),
            InlineKeyboardButton(text=q_2k, callback_data="set_q_2k"),
            InlineKeyboardButton(text=q_4k, callback_data="set_q_4k")
        )
        b.row(InlineKeyboardButton(
            text=f"Возвращать PDF: {pdf_status}",
            callback_data="toggle_pdf",
        ))
        b.row(
            InlineKeyboardButton(
                text=f"🎯 Проповедь: {sermon_status}",
                callback_data="toggle_cat_sermon",
            ),
            InlineKeyboardButton(
                text=f"🎬 Начало: {opening_status}",
                callback_data="toggle_cat_opening",
            ),
            InlineKeyboardButton(
                text=f"📄 Остальные: {other_status}",
                callback_data="toggle_cat_other",
            ),
        )
        if user_id == cfg["admin_id"]:
            b.row(
                InlineKeyboardButton(
                    text="🛠 Доп. функции",
                    callback_data="admin_tools",
                )
            )
        return b.as_markup()

    async def check_access_by_user(user: types.User, bot: Bot) -> bool:
        user_id = user.id
        if user_id in user_mgr.load_allowed_users():
            return True
        admin_kb = InlineKeyboardBuilder()
        admin_kb.row(
            InlineKeyboardButton(text="✅ Разрешить", callback_data=f"adm_allow_{user_id}"),
            InlineKeyboardButton(text="❌ Отклонить", callback_data=f"adm_deny_{user_id}")
        )
        try:
            await bot.send_message(
                chat_id=cfg["admin_id"],
                text=(
                    f"🔔 <b>Запрос доступа!</b>\n\n"
                    f"• <b>Имя:</b> <code>{user.full_name or 'без имени'}</code>\n"
                    f"• <b>Юзернейм:</b> <code>@{user.username if user.username else 'нет'}</code>\n"
                    f"• <b>ID:</b> <code>{user_id}</code>"
                ),
                parse_mode="HTML",
                reply_markup=admin_kb.as_markup()
            )
            return False
        except Exception as e:
            logging.error(f"Ошибка отправки запроса доступа: {e}", exc_info=True)
            return False

    async def check_access(message: types.Message) -> bool:
        return await check_access_by_user(message.from_user, bot)

    dp.workflow_data.update({
        "SHM_DIR": str(cfg["shm_dir"]),
        "user_mgr": user_mgr,
        "check_access": check_access,
        "check_access_by_user": check_access_by_user,
        "get_settings_keyboard": get_settings_keyboard,
        "http_session": http_session,
        "bot": bot,
        "ADMIN_ID": cfg["admin_id"],
        "YANDEX_TEMPLATE_PATH": cfg["yandex_template_path"],
    })

    dp.include_router(router)
    return bot, dp, user_mgr, http_session


# ==========================================
# 5. ГЛАВНАЯ ФУНКЦИЯ
# ==========================================

async def main():
    logging.info("🚀 Запуск PPTX2PNG Telegram Bot...")

    cfg = setup_environment()
    setup_logging(cfg["log_dir"])

    logging.info(f"📁 Окружение: {cfg['env_name']}")
    logging.info(f"💾 RAM-диск: {cfg['shm_dir']}")
    logging.info(f"📄 Логи: {cfg['log_dir']}")
    logging.info("Telegram API: %s", "proxy" if cfg["telegram_proxy_url"] else "direct")

    bot, dp, user_mgr, http_session = create_bot_and_dispatcher(cfg)
    folder_setup_task = None
    if cfg["folder_setup_enabled"]:
        if yandex_state.config.client is None:
            logging.warning(
                "⚠️ Автосоздание папок отключено: Яндекс.Диск не настроен"
            )
        else:
            folder_setup_task = asyncio.create_task(
                folder_setup_loop(
                    yandex_state.config.client,
                    yandex_state.config.base_path,
                    cfg["yandex_template_path"],
                    interval_sec=cfg["folder_setup_interval_sec"],
                ),
                name="yandex-sunday-folder-setup",
            )

    # ✅ Cleaner с параметрами из settings.ini
    asyncio.create_task(cleanup_loop(
        cfg["shm_dir"],
        interval=cfg["cleanup_interval_sec"],
        max_age=cfg["cleanup_max_age_sec"],
    ))

    logging.info("✅ Бот успешно инициализирован и готов к работе")

    try:
        await dp.start_polling(bot)
    except asyncio.CancelledError:
        logging.info("⏹️ Поллинг остановлен по запросу")
        raise
    except KeyboardInterrupt:
        logging.info("⏹️ Бот остановлен пользователем")
        raise
    except Exception as e:
        logging.error(f"❌ Критическая ошибка в поллинге: {e}", exc_info=True)
        raise
    finally:
        if folder_setup_task is not None:
            folder_setup_task.cancel()
            try:
                await folder_setup_task
            except asyncio.CancelledError:
                pass

        # ✅ Дожидаемся отложенных cleanup из yandex_flow, чтобы
        # папки задач на /dev/shm были удалены, а не брошены.
        # Делаем это ДО закрытия session.
        try:
            from .yandex_flow import drain_deferred_cleanups_async
            await drain_deferred_cleanups_async(timeout=30.0)
        except Exception as e:
            logging.warning(f"Ошибка drain отложенных cleanup: {e}")

        await http_session.close()
        await bot.session.close()
        logging.info("✅ Бот завершил работу")


# ==========================================
# 6. ТОЧКА ВХОДА
# ==========================================

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("👋 Завершение работы по запросу пользователя")
        sys.exit(0)
    except Exception as e:
        logging.error(f"❌ Необработанная ошибка: {e}", exc_info=True)
        sys.exit(1)