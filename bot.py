import os
import re
import io
import json
import html
import ssl
import time
import random
import threading
import base64
import hashlib
import hmac
import logging
import asyncio
import urllib.request
import urllib.error
import mimetypes
import csv
import glob
import shutil
import subprocess
import tempfile
from urllib.parse import parse_qsl
from collections import defaultdict, deque
from pathlib import Path

import aiohttp
try:
    from curl_cffi import requests as _curl_requests
except Exception:
    _curl_requests = None
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatAction
from aiogram.filters import Command
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
    BufferedInputFile,
    MenuButtonWebApp,
    WebAppInfo,
    LabeledPrice,
    PreCheckoutQuery,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("vasilek")

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
GIGACHAT_API_KEY = os.getenv("GIGACHAT_API_KEY", "")
GIGACHAT_BASE_URL = os.getenv("GIGACHAT_BASE_URL", "https://api.aistudio.giga.chat")
GIGACHAT_MODEL = os.getenv("GIGACHAT_MODEL", "GigaChat-4-708B-A41B")
# Arena AI — OpenAI-совместимый API с передовыми моделями (Claude, GPT, Gemini и др.).
ARENA_API_KEY = os.getenv("ARENA_API_KEY", "")
ARENA_BASE_URL = os.getenv("ARENA_BASE_URL", "https://api.arena.ai/v1").rstrip("/")
ARENA_MODEL = os.getenv("ARENA_MODEL", "").strip()
ARENA_MODELS = []
ARENA_DEFAULT_MODEL = ""
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY", "")
DATA_FILE = Path(__file__).parent / "data.json"
PAGE_URL = "https://ajhfk2012.github.io/vasilek-ai-bot/"

# Релей для синхронизации чата мини-приложения с Telegram (ntfy, сообщения не содержат секретов;
# подлинность запросов проверяется по подписи Telegram WebApp initData с помощью BOT_TOKEN).
RELAY_BASES = ["https://ntfy.adminforge.de"]
RELAY_INBOX = "vasilek_in_7f3a9c2e1b6d4a80"
RELAY_OUTBOX = "vasilek_out_3c9e7b1d4f60a2c8"
PENDING_FILE_META = {}
PENDING_ATTACH = {}
# Сильные ссылки на фоновые задачи: event loop хранит только слабые ссылки,
# и задача без ссылки может быть собрана сборщиком мусора посреди работы.
_BG_TASKS = set()


def _spawn_bg(coro):
    task = asyncio.create_task(coro)
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)
    return task

# Публикация сгенерированных HTML-страниц на GitHub Pages аккаунта мини-приложения
PUBLISH_TOKEN = os.getenv("PUBLISH_TOKEN", "")
PUBLISH_REPO = os.getenv("PUBLISH_REPO", "ajhfk2012/vasilek-ai-bot")
PUBLISH_BRANCH = os.getenv("PUBLISH_BRANCH", "main")
PUBLISH_PAGES_BASE = os.getenv("PUBLISH_PAGES_BASE", "https://ajhfk2012.github.io/vasilek-ai-bot")

GIGA_MODELS = {
    "GigaChat-4-708B-A41B": "🧠 Умный (GigaChat-4 708B)",
    "GigaChat-4-37B-A4B": "⚡ Быстрый (GigaChat-4 37B)",
    "GigaChat-3.5-Omni-435B-A28B": "👁 Мультимодальный (Omni)",
}
GIGA_DEFAULT_MODEL = GIGACHAT_MODEL if GIGACHAT_MODEL in GIGA_MODELS else "GigaChat-4-708B-A41B"
# Список моделей для меню (/model). При старте заменяется на доступные модели Arena, если ключ работает.
MODELS = dict(GIGA_MODELS)
DEFAULT_MODEL = GIGA_DEFAULT_MODEL
ARENA_PREFERRED_MODELS = [
    "claude-opus-5-6", "claude-fable-5-2", "claude-opus-5-5", "claude-fable-5-1",
    "gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol",
    "gemini-4-neon", "gemini-helium", "gemini-4-hydrogen", "gemini-4-carbon",
]
MAX_HISTORY = 24
RATE_LIMIT = 10
MAX_FILE_BYTES = 18 * 1024 * 1024
INLINE_IMAGE_LIMIT = 6 * 1024 * 1024

TLS = ssl._create_unverified_context()
_last_sync_ts = 0.0
_sync_in_progress = False
# Запросы к Arena идут строго по одному: параллельные POST-запросы пачкой
# Cloudflare встречает проверкой «Just a moment…», а поодиночке пропускает.
_ARENA_LOCK = threading.Lock()
_ARENA_MIN_GAP = 1.2
_arena_last_ts = 0.0

SYSTEM_PROMPT = (
    "Ты — Васёк, дружелюбный и остроумный ИИ-помощник в Telegram. "
    "Отвечай по-русски, по делу, с лёгким юмором, но без лишней воды. "
    "Ты умеешь: отвечать на вопросы, писать и объяснять код, придумывать тексты, стихи и шутки, "
    "анализировать фотографии и документы, которые присылает пользователь. "
    "Если тебя просят показать код — оформляй его в блок ```язык ... ```. "
    "Если не знаешь ответа — честно скажи об этом, не выдумывай. "
    "Ты умеешь создавать файлы разных форматов (txt, md, csv, json, html, docx, xlsx, pdf, pptx и др.) и отправлять их документом — по команде /file или просьбе «сделай файл ...». "
    "Текущие дата и время (МСК): {now}."
)


FILE_SYSTEM_PROMPT = (
    "Ты — помощник по созданию файлов. Пользователь просит сделать файл. "
    "Верни СТРОГО один JSON-объект без markdown-обёртки и без пояснений.\n"
    "Схема JSON:\n"
    '{"filename":"имя.расширение","format":"txt|md|csv|json|html|xml|svg|py|js|css|docx|xlsx|pdf|pptx|другое","content":"...","rows":[...],"lines":[...],"slides":[...]}' "\n"
    "Правила:\n"
    "- filename — осмысленное имя файла с подходящим расширением.\n"
    "- Для txt, md, csv, json, html, xml, svg, py, js, css и других текстовых форматов заполни content — полное содержимое файла строкой. Для JSON-файла содержимое должно быть валидным JSON (кавычки внутри экранируй).\n"
    "- Для xlsx используй rows: массив листов вида [{\"name\":\"Лист1\",\"rows\":[[\"A1\",\"B1\"],[\"A2\",\"B2\"]]}] или простую таблицу [[...],[...]].\n"
    "- Для docx и pdf используй lines — массив абзацев/строк (в docx строки с '# ', '## ', '### ' станут заголовками). Если lines нет — возьмём content.\n"
    "- Для pptx используй slides: [{\"title\":\"Заголовок\",\"bullets\":[\"пункт 1\",\"пункт 2\"]}].\n"
    "- Если просят сайт, лендинг или веб-страницу — верни один HTML-файл (format html) с красивым дизайном, инлайн CSS и JS, filename с расширением .html.\n"
    "- Для любого другого текстового формата верни содержимое в content.\n"
    "- Содержимое должно быть полным, готовым к использованию, на русском языке (если не попросили другой).\n"
    "- Никакого текста до или после JSON."
)

# Cloudflare на стороне Arena AI режет запросы, в теле которых встречаются HTML-теги
# (в частности связка "script>"), даже если вместо "<" стоит другой символ.
# Поэтому в промпте избегаем угловых скобок, а в диалоге код шлём с заменой "<" на ⟪ и ">" на ⟫.
_HTML_SHIELD = "⟪"
_HTML_SHIELD_GT = "⟫"
_HTML_SHIELD_NOTE = (
    "Если в присланном ниже коде встретишь символ ⟪ — это открывающая угловая скобка (знак меньше), "
    "а символ ⟫ — закрывающая угловая скобка (знак больше). "
    "В своём ответе пиши обычный HTML с настоящими угловыми скобками."
)


def _shield_lt(text):
    """Заменяет '<' на ⟪ и '>' на ⟫, чтобы HTML-теги в теле запроса не ловил Cloudflare."""
    return str(text or "").replace("<", _HTML_SHIELD).replace(">", _HTML_SHIELD_GT)


HTML_AGENT_SYSTEM_PROMPT = (
    "Ты — опытный фронтенд-разработчик и геймдизайнер. Пользователь просит сделать сайт, лендинг или веб-игру. "
    "Ты создаёшь ОДИН полностью самодостаточный HTML-файл: весь CSS внутри тега style, весь JS внутри тега script, "
    "без внешних файлов, картинок, шрифтов, библиотек и CDN. "
    "Верни ТОЛЬКО HTML-код без markdown-обёртки, без пояснений и без текста до или после кода. "
    "Всегда начинай файл со стандартного доктайпа HTML в угловых скобках и заканчивай закрывающим тегом html. Код должен быть рабочим, без синтаксических ошибок и заглушек. "
    "Дизайн — современный, аккуратный, адаптивный под телефон и компьютер, с продуманной палитрой, типографикой и анимациями. "
    "Если просят ИГРУ — сделай полноценную, увлекательную и играбельную игру: стартовый экран с названием и правилами, "
    "управление с клавиатуры и с сенсорного экрана (кнопки или свайпы), счёт и рекорд, рост сложности или уровни, паузу, "
    "кнопку «Заново», экран победы/поражения, красивую графику (canvas или CSS: частицы, свечение, анимации). "
    "Не используй alert/confirm/prompt — все сообщения и меню делай внутри страницы. "
    "Если просят САЙТ — сделай красивую страницу со всеми секциями, рабочими кнопками, формой с проверкой и адаптивной вёрсткой. "
    "Не ограничивай размер игры или страницы искусственно: делай столько уровней, механик, врагов и экранов, сколько нужно для крутого результата. "
    "Обязательно проверь перед ответом, что каждый элемент, к которому обращается JS (getElementById, querySelector по id), реально есть в HTML с таким id, "
    "и что в скрипте нет синтаксических ошибок. "
    + _HTML_SHIELD_NOTE + " "
    "Если не хватает длины ответа — просто оборвись на коде, я попрошу продолжить; не пиши 'продолжение следует'."
)

# Готовые HTML-примеры (3D-игра, простая игра, сайт) лежат в папке examples рядом с bot.py.
# Модель получает подходящий пример и делает работу «по образцу».
_HTML_EXAMPLE_FILES = {
    "3d": "3d-game.html",
    "game": "simple-game.html",
    "site": "site.html",
}
_HTML_EXAMPLES_DIR = Path(__file__).resolve().parent / "examples"
_html_examples_cache = {}


def get_html_example(kind):
    """Возвращает текст примера из папки examples (или пустую строку, если файла нет)."""
    if kind in _html_examples_cache:
        return _html_examples_cache[kind]
    fn = _HTML_EXAMPLE_FILES.get(kind)
    text = ""
    if fn:
        try:
            text = (_HTML_EXAMPLES_DIR / fn).read_text(encoding="utf-8")
        except Exception as e:
            log.warning(f"html example {fn} not loaded: {e}")
            text = ""
    _html_examples_cache[kind] = text
    return text


def pick_html_example_kind(request):
    """Какой пример показать модели: '3d' (3D-игра), 'game' (простая игра) или 'site' (сайт)."""
    low = (request or "").lower().replace("ё", "е")
    is_3d = bool(re.search(r"(\b3\s*[-]?\s*[дd]\b|3d|3-х-?мер|трехмер|объемн|перспектив|шутер|гонк|рейс|полет|полет|полёт|от первого лица)", low))
    is_game = bool(re.search(GAME_WORDS_RE, low)) or bool(re.search(r"\bигр[ауыое]\w*", low))
    is_site = bool(re.search(r"(сайт|лендинг|визитк|одностраничник|веб-?страниц|страниц\w*)", low))
    if is_3d and (is_game or not is_site):
        return "3d"
    if is_game:
        return "game"
    if is_site:
        return "site"
    return ""


def build_html_user_prompt(request, with_example=True):
    """Запрос пользователя для Arena + образец HTML-файла (всё с заменой '<' на ⟪)."""
    req = _shield_lt((request or "").strip())
    if not with_example:
        return req
    kind = pick_html_example_kind(request)
    ex = get_html_example(kind) if kind else ""
    if not ex:
        return req
    titles = {"3d": "3D-игры", "game": "простой игры", "site": "сайта"}
    return (
        "Запрос пользователя: " + req + "\n\n"
        "Ниже приведён образец готового HTML-файла (" + titles.get(kind, "страницы") + "). "
        "Сделай собственную полноценную работу под запрос пользователя на том же уровне: такой же уровень дизайна, структуры кода и удобства. "
        "Для игры обязательно: стартовый экран с правилами и кнопкой, управление с клавиатуры и с сенсорного экрана, счёт и рекорд, пауза, экран поражения и кнопка «Заново». "
        "Для сайта обязательно: шапка с меню, главный экран, несколько секций, рабочая форма с проверкой, подвал, адаптивность под телефон. "
        "Не копируй образец дословно и не упоминай его — просто сделай так же хорошо или лучше. "
        "В образце символ ⟪ означает открывающую угловую скобку (знак меньше); в своём ответе пиши настоящий HTML с обычными угловыми скобками.\n\n"
        "ОБРАЗЕЦ:\n" + _shield_lt(ex)
    )


def build_site_user_prompt(request, with_example=True):
    """Запрос на сайт: тот же образец сайта + требование сделать сайт большим, подробным и красивым."""
    base = build_html_user_prompt(request, with_example=with_example)
    return base + (
        "\n\nСделай сайт БОЛЬШИМ, подробным и по-настоящему красивым: не меньше 7–9 смысловых секций "
        "(шапка с навигацией, эффектный главный экран, о компании/услугах, преимущества, галерея или портфолио, "
        "цены/тарифы, отзывы, FAQ, контакты с рабочей формой и подвалом), много осмысленного текста на русском, "
        "красивые карточки, эмодзи или SVG-иконки, плавные анимации, hover-эффекты и полная адаптивность под телефон. "
        "Не экономь на объёме: сайт должен выглядеть как работа профессиональной студии."
    )


def build_edit_user_prompt(old_html, request):
    """Промпт для правки уже готовой страницы (код с заменой '<' на ⟪, '>' на ⟫)."""
    req = _shield_lt((request or "").strip())
    return (
        "Пользователь уже получил готовую HTML-страницу по ссылке и теперь просит внести в неё изменения.\n"
        "Запрос на изменение: " + req + "\n\n"
        "Ниже — полный текущий HTML-файл страницы. Внеси только то, что просит пользователь, сохрани всё остальное содержимое, стиль, структуру и работоспособность (не теряй существующие секции, скрипты и id). "
        "Если просят «сделать красивее/больше/добавить секцию» — улучшай и добавляй, не ломая страницу. "
        "Верни ВЕСЬ обновлённый HTML-файл целиком — от доктайпа до закрывающего тега html, без markdown и пояснений. "
        + _HTML_SHIELD_NOTE + "\n\n"
        "ТЕКУЩИЙ ФАЙЛ:\n" + _shield_lt(old_html)
    )


def now_msk():
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone(timedelta(hours=3))).strftime("%d.%m.%Y %H:%M МСК")


def load_data():
    default = {"histories": {}, "prefs": {}, "last": {}, "stats": {"messages": 0, "photos": 0, "files": 0}}
    if DATA_FILE.exists():
        try:
            data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
            for k, v in default.items():
                data.setdefault(k, v)
            for k, v in default["stats"].items():
                data["stats"].setdefault(k, v)
            for _cid, _hist in (data.get("histories") or {}).items():
                if isinstance(_hist, list):
                    _base = time.time() - 60 * len(_hist)
                    for _i, _it in enumerate(_hist):
                        if isinstance(_it, dict) and "ts" not in _it:
                            _it["ts"] = _base + _i * 60
            return data
        except Exception:
            return default
    return default


def github_save_file(path, content_bytes, message, branch=None):
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        return False
    try:
        api = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/contents/{path}"
        headers = {
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "vasilek-bot",
        }
        sha = None
        try:
            get_url = api + (f"?ref={branch}" if branch else "")
            req = urllib.request.Request(get_url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as r:
                sha = json.loads(r.read().decode()).get("sha")
        except Exception:
            sha = None
        payload = {"message": message, "content": base64.b64encode(content_bytes).decode()}
        if branch:
            payload["branch"] = branch
        if sha:
            payload["sha"] = sha
        req = urllib.request.Request(
            api,
            data=json.dumps(payload).encode("utf-8"),
            headers={**headers, "Content-Type": "application/json"},
            method="PUT",
        )
        urllib.request.urlopen(req, timeout=15).read()
        return True
    except Exception as e:
        log.warning(f"Не удалось сохранить {path} в GitHub: {e}")
        return False


def save_data(sync=True):
    global _last_sync_ts
    DATA_FILE.write_text(json.dumps(DATA, ensure_ascii=False, indent=2), encoding="utf-8")
    if sync and github_save_file("data.json", DATA_FILE.read_bytes(), "Update Vasilek data"):
        _last_sync_ts = time.time()


def _github_sync_data_bg():
    global _sync_in_progress, _last_sync_ts
    try:
        if github_save_file("data.json", DATA_FILE.read_bytes(), "Update Vasilek data"):
            _last_sync_ts = time.time()
    except Exception as e:
        log.warning(f"data sync failed: {e}")
    finally:
        _sync_in_progress = False


def sync_data_if_due(interval=180):
    """Синхронизация data.json в GitHub идёт в фоне и не тормозит ответы и счета."""
    global _last_sync_ts
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        return
    if _sync_in_progress:
        return
    now = time.time()
    if now - _last_sync_ts < interval:
        return
    _last_sync_ts = now
    try:
        _spawn_bg(asyncio.to_thread(_github_sync_data_bg))
    except Exception:
        pass


DATA = load_data()
dp = Dispatcher()
_rl = defaultdict(deque)


def rate_ok(user_id):
    now = time.monotonic()
    dq = _rl[user_id]
    while dq and now - dq[0] > 60:
        dq.popleft()
    if len(dq) >= RATE_LIMIT:
        return False
    dq.append(now)
    return True


def api_error_text(code, body):
    if code == 401:
        return "⚠️ Ключ GigaChat не принят (401). Проверь секрет GIGACHAT_API_KEY."
    if code == 403:
        return "⚠️ Эта модель недоступна для ключа (403). Попробуй /model выбрать другую."
    if code == 429:
        return "⏳ Слишком много запросов к ИИ. Подожди минутку и повтори."
    if code == 413:
        return "📦 Файл слишком большой для обработки."
    return f"⚠️ Ошибка ИИ ({code}): {body[:200]}"


def gigachat_request(payload, timeout=120):
    if not GIGACHAT_API_KEY:
        return None, "⚠️ ИИ не настроен (нет GIGACHAT_API_KEY)."
    req = urllib.request.Request(
        GIGACHAT_BASE_URL.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {GIGACHAT_API_KEY}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "vasilek-bot",
        },
        method="POST",
    )
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=TLS) as r:
                data = json.loads(r.read().decode("utf-8"))
            msg = data["choices"][0]["message"]
            content = (msg.get("content") or "").strip()
            if not content:
                return None, "⚠️ Модель вернула пустой ответ. Попробуй ещё раз."
            return content, None
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:
                pass
            if e.code == 429 and attempt == 0:
                wait = 30
                try:
                    wait = int(e.headers.get("Retry-After", 30))
                except Exception:
                    pass
                time.sleep(min(wait, 65))
                continue
            return None, api_error_text(e.code, body)
        except Exception as e:
            log.warning(f"GigaChat error: {e}")
            return None, "⚠️ Не удалось связаться с GigaChat. Попробуй чуть позже."
    return None, "⚠️ ИИ временно перегружен. Попробуй чуть позже."


ARENA_CF_ERR = "⚠️ Arena AI сейчас временно ограничивает запросы (проверка Cloudflare). Попробуй ещё раз через минуту."


def _is_cf_challenge(body):
    """Cloudflare вернул HTML-заглушку вместо JSON (Just a moment / Attention Required)."""
    b = str(body or "")[:4000].lower()
    if "just a moment" in b:
        return True
    if "attention required" in b and "cloudflare" in b:
        return True
    if "challenges.cloudflare.com" in b or "cf-chl" in b:
        return True
    return False


def arena_error_text(code, body):
    if code == 401:
        return "⚠️ Ключ Arena API не принят. Проверь секрет ARENA_API_KEY."
    if code == 403:
        return "⚠️ Arena API отклонил запрос (403). Возможно, модель недоступна для ключа."
    if code == 429:
        return "⏳ Слишком много запросов к ИИ. Подожди минутку и повтори."
    return f"⚠️ Ошибка Arena AI ({code}): {str(body or '')[:200]}"


def _arena_label(mid):
    low = str(mid or "").lower()
    if "claude" in low:
        return f"🧠 Claude ({mid})"
    if "gpt" in low:
        return f"⚡ GPT ({mid})"
    if "gemini" in low:
        return f"👁 Gemini ({mid})"
    return f"🤖 {mid}"


def arena_fetch_models(timeout=20):
    if not ARENA_API_KEY:
        return []
    req = urllib.request.Request(
        ARENA_BASE_URL + "/models",
        headers={
            "Authorization": f"Bearer {ARENA_API_KEY}",
            "Accept": "application/json",
            "User-Agent": "vasilek-bot",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout, context=TLS) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    items = data.get("data") if isinstance(data, dict) else data
    ids = []
    if isinstance(items, list):
        for m in items:
            if isinstance(m, dict) and m.get("id"):
                ids.append(str(m["id"]))
            elif isinstance(m, str):
                ids.append(m)
    return ids


def setup_arena_models():
    """Забирает список моделей Arena для генерации игр и файлов. Возвращает True при успехе."""
    global ARENA_MODELS, ARENA_DEFAULT_MODEL
    ids = arena_fetch_models()
    if not ids:
        return False
    ARENA_MODELS = ids
    pick = None
    if ARENA_MODEL and ARENA_MODEL in ids:
        pick = ARENA_MODEL
    if not pick:
        for pref in ARENA_PREFERRED_MODELS:
            if pref in ids:
                pick = pref
                break
    if not pick:
        pick = ids[0]
    ARENA_DEFAULT_MODEL = pick
    log.info(f"Arena: моделей {len(ids)}, резервная {pick}")
    return True


def arena_ping_model(model):
    text, err = arena_request({
        "model": model,
        "messages": [{"role": "user", "content": "Ответь одним словом: работает"}],
        "max_tokens": 30,
        "temperature": 0,
    }, timeout=60)
    return text, err


def select_working_arena_model():
    """Проверяет, что резервная модель Arena реально отвечает; при ошибке пробует следующую приоритетную."""
    global ARENA_DEFAULT_MODEL
    candidates = []
    for m in [ARENA_DEFAULT_MODEL] + ARENA_PREFERRED_MODELS + ARENA_MODELS:
        if m and m in ARENA_MODELS and m not in candidates:
            candidates.append(m)
    last_err = None
    tried = 0
    for cand in candidates[:6]:
        tried += 1
        text, err = arena_ping_model(cand)
        if text and not err:
            ARENA_DEFAULT_MODEL = cand
            log.info(f"Arena ping ok: {cand}")
            return True, cand, None
        last_err = err
        log.warning(f"Arena ping failed ({cand}): {err}")
        if err == ARENA_CF_ERR:
            break
    return False, None, last_err or f"нет ответа (проверено моделей: {tried})"


def arena_request(payload, timeout=180):
    """Последовательный запрос к Arena: не чаще одного раза в _ARENA_MIN_GAP секунд."""
    global _arena_last_ts
    with _ARENA_LOCK:
        gap = _ARENA_MIN_GAP - (time.time() - _arena_last_ts)
        if gap > 0:
            time.sleep(min(gap, _ARENA_MIN_GAP))
        _arena_last_ts = time.time()
        return _arena_request_locked(payload, timeout)


def _arena_post_once(url, body, timeout, use_curl=False):
    """Один POST в Arena. Возвращает (status, headers, body_text). status=-1 при сетевой ошибке."""
    if use_curl and _curl_requests is not None:
        try:
            r = _curl_requests.post(
                url,
                data=body,
                headers={
                    "Authorization": f"Bearer {ARENA_API_KEY}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                impersonate="chrome",
                timeout=timeout,
                verify=False,
            )
            return int(r.status_code), dict(r.headers or {}), r.text or ""
        except Exception as e:
            return -1, {}, repr(e)
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {ARENA_API_KEY}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "vasilek-bot",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=TLS) as r:
            return r.status, dict(r.headers or {}), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            body_text = e.read().decode("utf-8", "replace")
        except Exception:
            body_text = ""
        return e.code, dict(e.headers or {}), body_text
    except Exception as e:
        return -1, {}, repr(e)


def _arena_request_locked(payload, timeout=180):
    if not ARENA_API_KEY:
        return None, "⚠️ Arena API не настроен (нет ARENA_API_KEY)."
    url = ARENA_BASE_URL + "/chat/completions"
    payload = dict(payload or {})
    cf_fails = 0
    tries_429 = 0
    switched = False
    curl_mode = False
    for attempt in range(10):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        status, headers, raw = _arena_post_once(url, body, timeout, use_curl=curl_mode)
        if 200 <= status < 300:
            try:
                data = json.loads(raw)
            except Exception:
                if not curl_mode and _curl_requests is not None:
                    # Странный ответ: пробуем тот же запрос с браузерными заголовками curl_cffi.
                    curl_mode = True
                    continue
                return None, "⚠️ Arena AI вернула неожиданный ответ. Попробуй ещё раз."
            choices = data.get("choices") or []
            msg = (choices[0].get("message") if choices else None) or {}
            content = msg.get("content")
            if isinstance(content, list):
                content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
            content = str(content or "").strip()
            if not content:
                fr = ""
                if choices:
                    fr = str(choices[0].get("finish_reason") or "")
                log.warning(f"Arena empty content: model={payload.get('model')} finish_reason={fr}")
                return None, f"⚠️ Модель {payload.get('model')} вернула пустой ответ" + (f" (finish_reason={fr})" if fr else "") + "."
            return content, None
        if status == -1:
            log.warning(f"Arena error: {raw[:200]}")
            return None, "⚠️ Не удалось связаться с Arena AI. Попробуй чуть позже."
        # Cloudflare-проверка на стороне Arena.
        if status == 403 and _is_cf_challenge(raw):
            cf_fails += 1
            if _curl_requests is not None and not curl_mode:
                # Браузерный TLS/HTTP-отпечаток curl_cffi обычно проходит проверку сразу.
                curl_mode = True
                log.warning("Arena Cloudflare challenge — повторяю запрос через curl_cffi (chrome)")
                continue
            if cf_fails <= 3:
                wait = 12 if cf_fails == 1 else (30 if cf_fails == 2 else 60)
                log.warning(f"Arena Cloudflare challenge (попытка {cf_fails}) — жду {wait} с и повторяю")
                time.sleep(wait)
                continue
            log.warning("Arena: Cloudflare не пропустил запрос после повторов")
            return None, ARENA_CF_ERR
        if status == 429 and tries_429 < 1:
            tries_429 += 1
            wait = 20
            try:
                wait = int(headers.get("Retry-After", 20))
            except Exception:
                pass
            time.sleep(min(wait, 45))
            continue
        if status == 400 and "max_tokens" in raw.lower():
            # Если модель не принимает увеличенный лимит — возвращаемся к 4096.
            if isinstance(payload.get("max_tokens"), int) and payload["max_tokens"] > 4096:
                payload = dict(payload)
                payload["max_tokens"] = 4096
                continue
            # Некоторые новые модели принимают только max_completion_tokens.
            if not switched and "max_tokens" in payload:
                switched = True
                payload = dict(payload)
                payload["max_completion_tokens"] = payload.pop("max_tokens")
                continue
        log.warning(f"Arena API error {status}: {raw[:300]}")
        return None, arena_error_text(status, raw)
    return None, "⚠️ ИИ временно перегружен. Попробуй чуть позже."


def _has_giga_file_part(messages):
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        content = m.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "file":
                    return True
    return False


def arena_pick_random_model():
    """Случайная модель Arena для создания игр и файлов (из сильных проверенных моделей)."""
    pool = [m for m in ARENA_PREFERRED_MODELS if m in ARENA_MODELS]
    if not pool:
        pool = [m for m in ARENA_MODELS if m]
    if pool:
        return random.choice(pool)
    return ARENA_MODEL or ARENA_DEFAULT_MODEL or None


def arena_chat(messages, model=None, max_tokens=4096, temperature=0.35):
    """Запрос к Arena AI для создания игр/файлов. Возвращает (text, err, model_used).
    Если модель не указана — каждый раз выбирается случайная модель Arena; при сбое — резервные."""
    if not ARENA_API_KEY:
        return None, "⚠️ Arena API не настроен (нет ARENA_API_KEY).", None
    candidates = []
    if model and (not ARENA_MODELS or model in ARENA_MODELS):
        candidates.append(model)
    elif ARENA_MODELS and not model:
        candidates.append(arena_pick_random_model())
    for cand in [ARENA_DEFAULT_MODEL, ARENA_MODEL] + ARENA_PREFERRED_MODELS + ARENA_MODELS:
        if cand and cand not in candidates:
            candidates.append(cand)
    errors = []
    cf_errors = []
    for am in candidates[:10]:
        payload = {
            "model": am,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        text, err = arena_request(payload)
        if text and not err:
            return text, None, am
        log.warning(f"Arena chat failed ({am}): {err}")
        if err == ARENA_CF_ERR:
            # Проверка Cloudflare общая для всего IP — менять модель бессмысленно.
            cf_errors.append(am)
            break
        if err:
            errors.append(err)
    if cf_errors:
        return None, "⚠️ Arena AI сейчас временно ограничивает запросы (проверка Cloudflare). Попробуй ещё раз через минуту.", None
    return None, (errors[0] if errors else "⚠️ Не удалось получить ответ от Arena AI."), None


def _arena_chat_resilient(messages, model=None, max_tokens=8192, temperature=0.35, recoveries=2, pause=70):
    """arena_chat + «догон» после проверки Cloudflare: ждём и повторяем тот же запрос."""
    text, err, used = arena_chat(messages, model, max_tokens, temperature)
    tries = 0
    while err == ARENA_CF_ERR and tries < recoveries:
        tries += 1
        _diag_sync({"stage": "cf_pause", "try": tries, "pause": pause})
        log.warning(f"Arena CF ошибка — пауза {pause} с и повтор (попытка {tries})")
        time.sleep(pause)
        text, err, used = arena_chat(messages, model, max_tokens, temperature)
    return text, err, used


def chat_completion(messages, model=None, max_tokens=1500, temperature=0.7):
    """Обычное общение — через GigaChat (модель, выбранная в /model).
    Если GigaChat недоступен, пробуем резервную модель Arena."""
    model = model if model in GIGA_MODELS else GIGA_DEFAULT_MODEL
    errors = []
    if GIGACHAT_API_KEY:
        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        text, err = gigachat_request(payload)
        if text and not err:
            return text, None
        if err:
            errors.append(err)
            log.warning(f"GigaChat chat failed: {err}")
    if ARENA_API_KEY and ARENA_DEFAULT_MODEL:
        payload = {
            "model": ARENA_DEFAULT_MODEL,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        text, err = arena_request(payload)
        if text and not err:
            return text, None
        if err:
            errors.append(err)
    if errors:
        return None, errors[0]
    return None, "⚠️ ИИ не настроен (нет GIGACHAT_API_KEY)."


async def upload_file(filename, content, purpose="general", timeout=120):
    if not GIGACHAT_API_KEY:
        return None, "⚠️ ИИ не настроен (нет GIGACHAT_API_KEY)."
    fname = filename or "file.bin"
    ctype = mimetypes.guess_type(fname)[0] or "text/plain"
    if ctype == "application/octet-stream":
        ctype = "text/plain"
    form = aiohttp.FormData()
    form.add_field("purpose", purpose)
    form.add_field("file", content, filename=fname, content_type=ctype)
    try:
        connector = aiohttp.TCPConnector(ssl=False)
        async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=timeout)) as s:
            async with s.post(
                GIGACHAT_BASE_URL.rstrip("/") + "/v1/files",
                data=form,
                headers={"Authorization": f"Bearer {GIGACHAT_API_KEY}", "Accept": "application/json"},
            ) as r:
                text = await r.text()
                if r.status == 200:
                    data = json.loads(text)
                    fid = data.get("id")
                    if fid:
                        return fid, None
                    return None, f"⚠️ Не удалось загрузить файл: {text[:200]}"
                return None, api_error_text(r.status, text)
    except Exception as e:
        log.warning(f"upload error: {e}")
        return None, "⚠️ Не удалось загрузить файл."


def get_pref_model(chat_id):
    """Модель для обычного общения — только из списка GigaChat."""
    m = DATA.get("prefs", {}).get(str(chat_id))
    if m and m in GIGA_MODELS:
        return m
    return DEFAULT_MODEL if DEFAULT_MODEL in GIGA_MODELS else GIGA_DEFAULT_MODEL


def _model_line(model_used):
    return f"\n🤖 Модель: {model_used} (Arena AI)" if model_used else ""


def _diag_sync(data):
    """Короткая диагностика (без секретов) в топик ntfy; безопасна из рабочих потоков."""
    try:
        payload = dict(data or {})
        payload.setdefault("ts", time.time())
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            "https://ntfy.adminforge.de/vasilek_diag_7c2e5a9f4b1d6e30",
            data=body,
            headers={"Content-Type": "text/plain; charset=utf-8", "User-Agent": "vasilek-bot"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=6, context=TLS) as r:
            r.read()
    except Exception:
        pass


def get_history(chat_id):
    return DATA.setdefault("histories", {}).setdefault(str(chat_id), [])


def push_history(chat_id, role, text):
    hist = get_history(chat_id)
    hist.append({"role": role, "content": (text or "")[:6000], "ts": time.time()})
    if len(hist) > MAX_HISTORY * 2:
        del hist[: len(hist) - MAX_HISTORY * 2]
    save_data(sync=False)
    sync_data_if_due()


def build_messages(chat_id, user_content, extra_system=None):
    sys_prompt = SYSTEM_PROMPT.format(now=now_msk())
    if extra_system:
        sys_prompt = sys_prompt + "\n" + extra_system
    msgs = [{"role": "system", "content": sys_prompt}]
    msgs.extend(get_history(chat_id))
    msgs.append({"role": "user", "content": user_content})
    return msgs


def format_html(text):
    t = html.escape(text or "")
    t = re.sub(r"```[a-zA-Z0-9_+.-]*\n?(.*?)```", lambda m: "<pre>" + m.group(1) + "</pre>", t, flags=re.S)
    t = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", t)
    t = re.sub(r"\*\*([^*\n]+)\*\*", r"<b>\1</b>", t)
    return t


menu_kb = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="🌼 Открыть приложение", web_app=WebAppInfo(url=PAGE_URL))],
        [KeyboardButton(text="🎭 Анекдот"), KeyboardButton(text="📜 Стих"), KeyboardButton(text="💡 Факт")],
        [KeyboardButton(text="🧠 Модель"), KeyboardButton(text="🧹 Сбросить память"), KeyboardButton(text="❓ Помощь")],
    ],
    resize_keyboard=True,
)


def model_kb():
    rows = []
    for mid, label in MODELS.items():
        rows.append([InlineKeyboardButton(text=label, callback_data=f"model:{mid}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def validate_webapp_user(init_data):
    if not init_data or not BOT_TOKEN:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        received = pairs.pop("hash", "")
        if not received:
            return None
        check = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, received):
            return None
        user = json.loads(pairs.get("user") or "{}")
        return user if user.get("id") else None
    except Exception:
        return None


def _split_by_bytes(text, limit=2600):
    chunks = []
    cur = ""
    cur_len = 0
    for ch in text:
        b = len(ch.encode("utf-8"))
        if cur_len + b > limit and cur:
            chunks.append(cur)
            cur = ""
            cur_len = 0
        cur += ch
        cur_len += b
    if cur or not chunks:
        chunks.append(cur)
    return chunks


async def _relay_post_many(topic, payloads):
    try:
        connector = aiohttp.TCPConnector(ssl=False)
        timeout = aiohttp.ClientTimeout(total=10, sock_connect=5)
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as s:
            for p in payloads:
                data = json.dumps(p, ensure_ascii=False).encode("utf-8")
                for base in RELAY_BASES:
                    for attempt in range(4):
                        try:
                            async with s.post(
                                f"{base}/{topic}",
                                data=data,
                                headers={"Content-Type": "text/plain; charset=utf-8"},
                            ) as r:
                                status = r.status
                                hdr = r.headers
                                await r.read()
                            if status < 400:
                                break
                            if status in (429, 500, 502, 503, 504) and attempt < 3:
                                wait = 2.0 * (attempt + 1)
                                try:
                                    wait = float(hdr.get("Retry-After") or wait)
                                except Exception:
                                    pass
                                await asyncio.sleep(min(max(wait, 1.0), 8.0))
                                continue
                            log.warning(f"relay post {base} status {status}")
                            break
                        except Exception as e:
                            log.warning(f"relay post {base}: {e}")
                            if attempt < 3:
                                await asyncio.sleep(1.5 * (attempt + 1))
                                continue
                            break
    except Exception as e:
        log.warning(f"relay post failed: {e}")


async def relay_publish_text(uid, role, text, cid=None, ts=None):
    text = (text or "").strip()
    if not text or not uid:
        return
    now_ts = float(ts) if ts else time.time()
    chunks = _split_by_bytes(text, 2000)
    mid = f"{int(time.time() * 1000)}-{os.urandom(4).hex()}"
    payloads = []
    for i, ch in enumerate(chunks):
        p = {
            "v": 1,
            "type": "msg",
            "mid": mid,
            "part": i,
            "total": len(chunks),
            "uid": int(uid),
            "role": role,
            "text": ch,
            "ts": now_ts,
        }
        if cid:
            p["cid"] = cid
        payloads.append(p)
    await _relay_post_many(RELAY_OUTBOX, payloads)


async def relay_publish_file(uid, filename, data, caption="", mime=None, url=None):
    if not uid or not data:
        return False
    filename = str(filename or "file.bin")
    mime = mime or (mimetypes.guess_type(filename)[0] or "application/octet-stream")
    mid = f"{int(time.time() * 1000)}-{os.urandom(4).hex()}"
    meta = {
        "v": 1,
        "type": "file",
        "mid": mid,
        "uid": int(uid),
        "filename": filename,
        "size": len(data),
        "mime": mime,
        "caption": (caption or "")[:300],
        "ts": time.time(),
    }
    if url:
        meta["url"] = url
    await _relay_post_many(RELAY_OUTBOX, [meta])
    ok = False
    try:
        connector = aiohttp.TCPConnector(ssl=False)
        timeout = aiohttp.ClientTimeout(total=60, sock_connect=10)
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as s:
            for base in RELAY_BASES:
                for attempt in range(3):
                    try:
                        async with s.put(
                            f"{base}/{RELAY_OUTBOX}",
                            data=data,
                            headers={"Filename": f"f_{mid}", "Content-Type": "application/octet-stream"},
                        ) as r:
                            st = r.status
                            await r.read()
                        if st < 400:
                            ok = True
                            break
                        log.warning(f"relay put file {base}: HTTP {st}")
                        if st in (429, 500, 502, 503, 504) and attempt < 2:
                            await asyncio.sleep(2.0 * (attempt + 1))
                            continue
                        break
                    except Exception as e:
                        log.warning(f"relay put file {base}: {e}")
                        if attempt < 2:
                            await asyncio.sleep(1.5 * (attempt + 1))
                            continue
                        break
    except Exception as e:
        log.warning(f"relay publish file failed: {e}")
    return ok


async def relay_send_history(uid, since_ts=0):
    hist = DATA.get("histories", {}).get(str(uid), [])
    try:
        since_ts = float(since_ts or 0)
    except Exception:
        since_ts = 0.0
    if since_ts <= 0:
        items = hist[-12:]
        if not items:
            await relay_publish_text(uid, "assistant", "👋 Привет! Я Васёк. Пиши сюда — сообщения придут в Telegram, а ответ я пришлю и туда, и сюда.")
            return
    else:
        items = [it for it in hist if float(it.get("ts") or 0) > since_ts][-30:]
        if not items:
            return
    for it in items:
        role = "user" if it.get("role") == "user" else "assistant"
        await relay_publish_text(uid, role, str(it.get("content") or "")[:4000], ts=it.get("ts"))


async def relay_publish_support_link(uid, url, amount):
    if not uid or not url:
        return
    payload = {
        "v": 1,
        "type": "support_link",
        "uid": int(uid),
        "url": str(url),
        "amount": int(amount or 0),
        "ts": time.time(),
    }
    await _relay_post_many(RELAY_OUTBOX, [payload])


async def relay_publish_support_error(uid, error):
    if not uid:
        return
    payload = {
        "v": 1,
        "type": "support_error",
        "uid": int(uid),
        "error": str(error or "Не удалось создать счёт на оплату.")[:200],
        "ts": time.time(),
    }
    await _relay_post_many(RELAY_OUTBOX, [payload])


SUPPORT_STARS_MIN = 1
SUPPORT_STARS_MAX = 10000
# Цена генерации через Arena AI (игры, сайты, файлы, правки): 3 ⭐ за запрос.
GEN_STARS_PRICE = int(os.getenv("GEN_STARS_PRICE", "3") or 3)
# Служебный список ID (через запятую) для тестов без оплаты; в обычной работе пуст.
GEN_FREE_IDS = {x.strip() for x in os.getenv("GEN_FREE_IDS", "").split(",") if x.strip()}
# Владелец бота @Fifnid: его собственные оплаты звёздами возвращаем автоматически.
OWNER_ID = int(os.getenv("OWNER_ID", "6650910399") or 0)
AUTO_REFUND_OWNER_STARS = os.getenv("AUTO_REFUND_OWNER_STARS", "1") != "0"
RELAY_DIAG_TOPIC = "vasilek_diag_7c2e5a9f4b1d6e30"


async def relay_diag(data):
    """Техническая диагностика (без секретов) в отдельный топик ntfy."""
    try:
        payload = dict(data or {})
        payload.setdefault("ts", time.time())
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        connector = aiohttp.TCPConnector(ssl=False)
        timeout = aiohttp.ClientTimeout(total=8, sock_connect=5)
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as s:
            for base in RELAY_BASES:
                try:
                    async with s.post(
                        f"{base}/{RELAY_DIAG_TOPIC}",
                        data=body,
                        headers={"Content-Type": "text/plain; charset=utf-8"},
                    ) as r:
                        await r.read()
                except Exception:
                    pass
    except Exception:
        pass


def _tx_ts(tx):
    """Дата транзакции звёзд: в aiogram это datetime, в Bot API — unix time."""
    d = getattr(tx, "date", None)
    try:
        if hasattr(d, "timestamp"):
            return int(d.timestamp())
        return int(d or 0)
    except Exception:
        return 0


async def _send_stars_reply(bot, uid, text):
    try:
        await bot.send_message(chat_id=int(uid), text=text)
    except Exception as e:
        log.warning(f"stars notify tg failed: {e}")
    await relay_publish_text(uid, "assistant", text)


async def refund_owner_stars(bot, uid, charge_id, amount, source="auto"):
    """Возвращает оплаченные звёзды владельцу через refundStarPayment."""
    if not uid or not charge_id:
        return False
    refunded = DATA.setdefault("stars_refunded", [])
    if any(isinstance(r, dict) and str(r.get("charge_id")) == str(charge_id) for r in refunded):
        return False
    try:
        ok = await bot.refund_star_payment(
            user_id=int(uid),
            telegram_payment_charge_id=str(charge_id),
            request_timeout=25,
        )
    except Exception as e:
        log.warning(f"refund_star_payment failed: uid={uid} charge={charge_id} err={e!r}", exc_info=True)
        await relay_diag({"stage": "refund_err", "uid": uid, "charge": charge_id, "err": repr(e)})
        return False
    if not ok:
        log.warning(f"refund_star_payment returned False: uid={uid} charge={charge_id}")
        await relay_diag({"stage": "refund_false", "uid": uid, "charge": charge_id})
        return False
    await relay_diag({"stage": "refund_ok", "uid": uid, "charge": charge_id, "amount": amount, "source": source})
    refunded.append({
        "uid": int(uid),
        "amount": int(amount or 0),
        "charge_id": str(charge_id),
        "ts": time.time(),
        "source": source,
    })
    if len(refunded) > 200:
        del refunded[: len(refunded) - 200]
    save_data(sync=False)
    sync_data_if_due()
    log.info(f"stars refunded: uid={uid} amount={amount} charge={charge_id} source={source}")
    if source == "instant":
        text = f"⭐ Получил {amount} ⭐ и сразу вернул обратно — звёзды снова на твоём балансе."
    else:
        text = f"↩️ Вернул тебе {amount} ⭐ — звёзды снова на твоём балансе."
    await _send_stars_reply(bot, uid, text)
    return True


async def refund_pending_owner_stars(bot):
    """Возвращает звёзды владельца: сохранённые платежи и тестовый донат 1 ⭐ из истории."""
    if not OWNER_ID or not AUTO_REFUND_OWNER_STARS:
        return
    refunded = {str(r.get("charge_id")) for r in DATA.get("stars_refunded", []) if isinstance(r, dict)}
    for p in list(DATA.get("stars_payments", []) or []):
        if not isinstance(p, dict):
            continue
        if int(p.get("uid") or 0) != OWNER_ID:
            continue
        cid = str(p.get("charge_id") or "")
        if not cid or cid in refunded:
            continue
        amount = int(p.get("amount") or 0)
        if await refund_owner_stars(bot, OWNER_ID, cid, amount, source="startup"):
            refunded.add(cid)
    await relay_diag({"stage": "scan_start", "owner": OWNER_ID})
    try:
        txs = await bot.get_star_transactions(limit=100, request_timeout=25)
    except Exception as e:
        log.warning(f"get_star_transactions failed: {e!r}")
        await relay_diag({"stage": "transactions_err", "err": repr(e)})
        return
    all_txs = list(getattr(txs, "transactions", None) or [])
    brief = []
    for tx in all_txs[:25]:
        try:
            src = getattr(tx, "source", None)
            user = getattr(src, "user", None) if src is not None else None
            rcv = getattr(tx, "receiver", None)
            brief.append({
                "id": str(getattr(tx, "id", "") or ""),
                "amount": int(getattr(tx, "amount", 0) or 0),
                "date": _tx_ts(tx),
                "src_type": getattr(src, "type", None),
                "src_tx_type": getattr(src, "transaction_type", None),
                "src_user": int(getattr(user, "id", 0) or 0) if user is not None else None,
                "src_username": getattr(user, "username", None) if user is not None else None,
                "rcv_type": getattr(rcv, "type", None),
            })
        except Exception as e:
            brief.append({"err": repr(e)})
    await relay_diag({"stage": "transactions", "count": len(all_txs), "txs": brief})
    candidates = []
    for tx in all_txs:
        try:
            amount = int(getattr(tx, "amount", 0) or 0)
            if amount != 1:
                continue
            src = getattr(tx, "source", None)
            user = getattr(src, "user", None) if src is not None else None
            if user is None or int(getattr(user, "id", 0) or 0) != OWNER_ID:
                continue
            cid = str(getattr(tx, "id", "") or "")
            if not cid or cid in refunded:
                continue
            candidates.append((_tx_ts(tx), cid, amount))
        except Exception:
            continue
    if not candidates:
        log.info("refund_pending_owner_stars: платежей для возврата нет")
        await relay_diag({"stage": "no_candidates", "refunded": list(refunded)})
        return
    candidates.sort(reverse=True)
    _date, cid, amount = candidates[0]
    log.info(f"refund_pending_owner_stars: найден платёж {cid} на {amount} ⭐, возвращаю")
    await relay_diag({"stage": "candidate", "charge": cid, "amount": amount})
    await refund_owner_stars(bot, OWNER_ID, cid, amount, source="startup")


async def relay_handle_support_invoice(bot, uid, payload):
    try:
        amount = int(payload.get("amount") or 0)
    except Exception:
        amount = 0
    log.info(f"support_invoice: uid={uid} amount={amount}")
    if amount < SUPPORT_STARS_MIN or amount > SUPPORT_STARS_MAX:
        await relay_publish_support_error(uid, "Некорректная сумма звёзд.")
        return
    title = "Поддержать разработку Васька"
    desc = f"Спасибо! {amount} ⭐ на развитие Васька (@Fifnid)."
    invoice_payload = f"support:{uid}:{amount}:{int(time.time())}"
    try:
        link = await bot.create_invoice_link(
            title=title[:32],
            description=desc[:255],
            payload=invoice_payload,
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice(label="Поддержка разработки", amount=amount)],
            request_timeout=25,
        )
    except Exception as e:
        log.warning(f"create_invoice_link failed: {e!r}", exc_info=True)
        await relay_publish_support_error(uid, "Telegram не смог создать счёт на звёзды. Попробуй ещё раз позже.")
        return
    log.info(f"support_invoice link created: uid={uid} amount={amount} url={str(link)[:60]}…")
    await relay_publish_support_link(uid, link, amount)


async def relay_publish_progress(uid, percent, stage, cid=None):
    if not uid:
        return
    try:
        pct = max(0, min(100, int(percent)))
    except Exception:
        pct = 0
    payload = {
        "v": 1,
        "type": "progress",
        "uid": int(uid),
        "percent": pct,
        "stage": str(stage or "")[:140],
        "ts": time.time(),
    }
    if cid:
        payload["cid"] = cid
    await _relay_post_many(RELAY_OUTBOX, [payload])


async def _progress_ticker(uid, start_pct, end_pct, stage, stop_event, step=10, interval=2.5):
    pct = start_pct
    while not stop_event.is_set() and pct < end_pct:
        try:
            await asyncio.sleep(interval)
        except Exception:
            break
        if stop_event.is_set():
            break
        pct = min(end_pct, pct + step)
        await relay_publish_progress(uid, pct, stage)


async def send_chat_text(bot, chat_id, text):
    text = (text or "").strip()
    if not text:
        text = "🤔 Васёк ничего не ответил. Попробуй перефразировать."
    if len(text) > 3800:
        try:
            await bot.send_message(chat_id, format_html(text[:1200] + "\n…"), parse_mode="HTML")
        except Exception:
            try:
                await bot.send_message(chat_id, text[:1200])
            except Exception:
                pass
        doc = BufferedInputFile(text.encode("utf-8"), filename="vasilek-answer.md")
        try:
            await bot.send_document(chat_id, doc, caption="📄 Полный ответ во вложении")
        except Exception:
            pass
        return
    try:
        await bot.send_message(chat_id, format_html(text), parse_mode="HTML")
    except Exception:
        try:
            await bot.send_message(chat_id, text)
        except Exception as e:
            log.warning(f"send_chat_text failed: {e}")


async def send_answer(msg: Message, text: str):
    await send_chat_text(msg.bot, msg.chat.id, text)
    await relay_publish_text(msg.chat.id, "assistant", text or "")


async def relay_handle_user_message(bot, chat_id, text):
    if not rate_ok(chat_id):
        note = "⏳ Слишком часто пишу. Подожди минутку!"
        await relay_publish_text(chat_id, "assistant", note)
        return
    await relay_publish_progress(chat_id, 6, "Принял сообщение…")
    try:
        await bot.send_message(chat_id, f"📱 <b>Из приложения:</b>\n{format_html(text[:3500])}", parse_mode="HTML")
    except Exception:
        try:
            await bot.send_message(chat_id, f"📱 Из приложения:\n{text[:3500]}")
        except Exception as e:
            log.warning(f"relay telegram echo failed: {e}")
    model = get_pref_model(chat_id)
    if looks_like_file_request(text):
        # Генерация через Arena AI стоит GEN_STARS_PRICE ⭐ (или сразу, если включён бесплатный тест).
        await start_generation_or_invoice(bot, chat_id, "relay", text)
        return
    try:
        await bot.send_chat_action(chat_id, ChatAction.TYPING)
    except Exception:
        pass
    await relay_publish_progress(chat_id, 18, "Думаю над ответом…")
    stop = asyncio.Event()
    ticker = _spawn_bg(_progress_ticker(chat_id, 18, 82, "Думаю над ответом…", stop))
    msgs = build_messages(chat_id, text)
    ans, err = await asyncio.to_thread(chat_completion, msgs, model, 1500, 0.7)
    stop.set()
    try:
        await ticker
    except Exception:
        pass
    if err:
        await send_chat_text(bot, chat_id, err)
        await relay_publish_text(chat_id, "assistant", err)
        return
    await relay_publish_progress(chat_id, 90, "Формулирую ответ…")
    push_history(chat_id, "user", text)
    push_history(chat_id, "assistant", ans)
    DATA["stats"]["messages"] = DATA["stats"].get("messages", 0) + 1
    DATA.setdefault("last", {})[str(chat_id)] = {"prompt": text, "answer": ans}
    save_data(sync=False)
    sync_data_if_due()
    await send_chat_text(bot, chat_id, ans)
    await relay_publish_text(chat_id, "assistant", ans)
    await relay_publish_progress(chat_id, 100, "Готово!")


async def relay_handle_payload(bot, payload):
    if not isinstance(payload, dict):
        return
    kind = payload.get("type") or "msg"
    cid = str(payload.get("cid") or "")
    if cid:
        seen = DATA.setdefault("relay_seen", [])
        if cid in seen:
            return
        seen.append(cid)
        if len(seen) > 400:
            del seen[: len(seen) - 400]
        # Сразу сохраняем отметку об обработанном сообщении, чтобы после перезапуска
        # бот не обрабатывал старые сообщения из релея повторно.
        save_data(sync=False)
        sync_data_if_due(0)
    user = validate_webapp_user(str(payload.get("initData") or ""))
    if not user:
        log.warning("relay: initData не прошёл проверку")
        return
    uid = int(user.get("id") or 0)
    if not uid:
        return
    log.info(f"relay event: type={kind} uid={uid}")
    if kind == "history":
        save_data(sync=False)
        sync_data_if_due()
        await relay_send_history(uid, payload.get("since_ts") or 0)
        return
    if kind == "support_invoice":
        try:
            req_ts = float(payload.get("ts") or 0)
        except Exception:
            req_ts = 0
        if req_ts and req_ts < 1e12:
            req_ts *= 1000.0
        if req_ts and (time.time() * 1000 - req_ts) > 180000:
            log.info(f"support_invoice: старый запрос проигнорирован uid={uid}")
            return
        await relay_handle_support_invoice(bot, uid, payload)
        return
    if kind == "file_meta":
        upload_id = str(payload.get("upload_id") or "")
        if upload_id:
            meta = {
                "uid": uid,
                "upload_id": upload_id,
                "filename": str(payload.get("filename") or "file.bin"),
                "caption": str(payload.get("caption") or "").strip()[:1000],
                "kind": str(payload.get("kind") or "file"),
                "mime": str(payload.get("mime") or ""),
            }
            save_data(sync=False)
            sync_data_if_due()
            att = PENDING_ATTACH.pop(upload_id, None)
            if att:
                _spawn_bg(relay_process_incoming_file(bot, uid, meta, att))
            else:
                PENDING_FILE_META[upload_id] = meta
        return
    text = str(payload.get("text") or "").strip()
    if not text:
        return
    if len(text) > 4000:
        text = text[:4000]
    save_data(sync=False)
    sync_data_if_due()
    await relay_handle_user_message(bot, uid, text)


def _http_download(url, max_bytes):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "vasilek-bot"})
        with urllib.request.urlopen(req, timeout=60, context=TLS) as r:
            data = r.read(max_bytes + 1)
        if len(data) > max_bytes:
            return None
        return data
    except Exception as e:
        log.warning(f"download attachment failed: {e}")
        return None


async def relay_handle_incoming_attachment(bot, ev):
    att = ev.get("attachment") or {}
    name = str(att.get("name") or "")
    url = str(att.get("url") or "")
    if not name or not url:
        return
    if name.startswith("f_"):
        return
    meta = PENDING_FILE_META.pop(name, None)
    info = {"url": url, "size": att.get("size"), "type": att.get("type")}
    if meta:
        await relay_process_incoming_file(bot, meta["uid"], meta, info)
    else:
        PENDING_ATTACH[name] = info


async def relay_process_incoming_file(bot, uid, meta, att):
    try:
        await relay_publish_progress(uid, 8, "Получил вложение…")
        data = await asyncio.to_thread(_http_download, att["url"], 20 * 1024 * 1024)
        if data is None:
            msg_text = "😔 Не удалось получить вложение из приложения."
            await send_chat_text(bot, uid, msg_text)
            await relay_publish_text(uid, "assistant", msg_text)
            return
        await relay_publish_progress(uid, 25, "Скачал файл, отправляю в Telegram…")
        filename = meta.get("filename") or "file.bin"
        caption = meta.get("caption") or ""
        kind = meta.get("kind") or "file"
        mime = meta.get("mime") or (mimetypes.guess_type(filename)[0] or "application/octet-stream")
        is_img = mime.startswith("image/") or kind == "photo"
        try:
            cap = f"📱 Из приложения: {caption[:900]}" if caption else "📱 Из приложения"
            await bot.send_document(uid, BufferedInputFile(data, filename=filename), caption=cap)
        except Exception as e:
            log.warning(f"relay send doc to tg failed: {e}")
        if not caption:
            caption = "Опиши, что на этой картинке, подробно и с юмором." if is_img else "Кратко опиши и разбери этот файл."
        try:
            await bot.send_chat_action(uid, ChatAction.TYPING)
        except Exception:
            pass
        if is_img and len(data) <= INLINE_IMAGE_LIMIT:
            b64 = base64.b64encode(data).decode()
            content = [
                {"type": "text", "text": caption},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
            ]
        else:
            file_id, err = await upload_file(filename, data)
            if err:
                await send_chat_text(bot, uid, err)
                await relay_publish_text(uid, "assistant", err)
                return
            content = [
                {"type": "text", "text": caption},
                {"type": "file", "file": {"file_id": file_id}},
            ]
        await relay_publish_progress(uid, 45, "Анализирую содержимое…")
        stop = asyncio.Event()
        ticker = _spawn_bg(_progress_ticker(uid, 45, 78, "Анализирую содержимое…", stop))
        ans, err = await asyncio.to_thread(chat_completion, build_messages(uid, content), get_pref_model(uid), 2000, 0.6)
        stop.set()
        try:
            await ticker
        except Exception:
            pass
        if err:
            await send_chat_text(bot, uid, err)
            await relay_publish_text(uid, "assistant", err)
            return
        await relay_publish_progress(uid, 90, "Формулирую ответ…")
        push_history(uid, "user", f"[{'фото' if is_img else 'файл'} из приложения: {filename}] {caption}")
        push_history(uid, "assistant", ans)
        if is_img:
            DATA["stats"]["photos"] = DATA["stats"].get("photos", 0) + 1
        else:
            DATA["stats"]["files"] = DATA["stats"].get("files", 0) + 1
        DATA.setdefault("last", {})[str(uid)] = {"prompt": caption, "answer": ans}
        save_data(sync=False)
        sync_data_if_due()
        await send_chat_text(bot, uid, ans)
        await relay_publish_text(uid, "assistant", ans)
        await relay_publish_progress(uid, 100, "Готово!")
    except Exception as e:
        log.warning(f"relay file processing error: {e}")


async def relay_poll_forever(bot, base):
    while True:
        try:
            await relay_poll_base(bot, base)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning(f"relay poller {base} остановился: {e!r}", exc_info=True)
        await asyncio.sleep(3)


async def _relay_handle_payload_safe(bot, payload):
    try:
        await relay_handle_payload(bot, payload)
    except Exception as e:
        log.warning(f"relay handle error: {e!r}", exc_info=True)


async def _relay_handle_event(bot, ev):
    if ev.get("attachment"):
        try:
            _spawn_bg(relay_handle_incoming_attachment(bot, ev))
        except Exception as e:
            log.warning(f"relay attachment error: {e}")
        return
    try:
        payload = json.loads(ev.get("message") or "")
    except Exception:
        return
    if not isinstance(payload, dict):
        return
    kind = payload.get("type") or "msg"
    # Счёт и историю обрабатываем сразу, а долгие ответы ИИ и файлы — в фоне,
    # чтобы генерация не задерживала счёт и синхронизацию остальных сообщений.
    if kind in ("history", "support_invoice"):
        await _relay_handle_payload_safe(bot, payload)
    else:
        _spawn_bg(_relay_handle_payload_safe(bot, payload))


async def relay_poll_base(bot, base):
    """Потоковое чтение входящих событий ntfy: доставка мгновенная, без опроса раз в 2 секунды."""
    cursor = None
    connector = aiohttp.TCPConnector(ssl=False)
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=90)
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
        while True:
            try:
                since = cursor or "12h"
                url = f"{base}/{RELAY_INBOX}/json?since={since}"
                async with session.get(url) as r:
                    if r.status >= 400:
                        raise RuntimeError(f"HTTP {r.status}")
                    while True:
                        raw = await r.content.readline()
                        if not raw:
                            break
                        line = raw.decode("utf-8", "replace").strip()
                        if not line:
                            continue
                        try:
                            ev = json.loads(line)
                        except Exception:
                            continue
                        if ev.get("event") != "message":
                            continue
                        if ev.get("id"):
                            cursor = ev.get("id")
                        await _relay_handle_event(bot, ev)
                        await asyncio.sleep(0)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning(f"relay stream {base}: {e!r}")
                await asyncio.sleep(2)


FILE_FORMAT_ALIASES = {
    "txt": "txt", "text": "txt", "текст": "txt", "plain": "txt",
    "md": "md", "markdown": "md", "маркдаун": "md",
    "csv": "csv", "json": "json", "html": "html", "htm": "html",
    "xml": "xml", "svg": "svg", "py": "py", "python": "py",
    "js": "js", "javascript": "js", "css": "css",
    "docx": "docx", "word": "docx", "doc": "docx", "ворд": "docx",
    "xlsx": "xlsx", "excel": "xlsx", "xls": "xlsx", "эксель": "xlsx",
    "pdf": "pdf", "пдф": "pdf",
    "pptx": "pptx", "powerpoint": "pptx", "презентация": "pptx",
}
FILE_EXT_BY_FORMAT = {
    "txt": "txt", "md": "md", "csv": "csv", "json": "json", "html": "html",
    "xml": "xml", "svg": "svg", "py": "py", "js": "js", "css": "css",
    "docx": "docx", "xlsx": "xlsx", "pdf": "pdf", "pptx": "pptx",
}


def _extract_json_object(text):
    t = (text or "").strip()
    if not t:
        return None
    t2 = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", t)
    t2 = re.sub(r"\s*```\s*$", "", t2)
    for cand in (t2, t):
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    start = t2.find("{")
    end = t2.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(t2[start:end + 1])
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


def _sanitize_filename(name, ext):
    ext = (ext or "txt").lower().lstrip(".")
    n = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(name or "").strip()).strip(" .")
    if not n:
        n = "vasilek-file"
    if "." in n:
        root, cur_ext = n.rsplit(".", 1)
        root = root.strip(" .") or "vasilek-file"
        n = f"{root}.{ext}"
    else:
        n = f"{n}.{ext}"
    if len(n) > 100:
        root, cur_ext = n.rsplit(".", 1)
        n = root[: max(1, 100 - len(cur_ext) - 1)] + "." + cur_ext
    return n


def _to_text_lines(value, fallback_content=""):
    if isinstance(value, list):
        out = []
        for item in value:
            if isinstance(item, (dict, list)):
                out.append(json.dumps(item, ensure_ascii=False))
            else:
                out.append(str(item))
        if out:
            return out
    s = str(fallback_content or "")
    return s.splitlines() if s else []


def _build_xlsx(spec):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    sheets = spec.get("sheets")
    if not sheets:
        rows = spec.get("rows")
        if isinstance(rows, list) and rows:
            if isinstance(rows[0], dict) and ("rows" in rows[0] or "name" in rows[0]):
                sheets = rows
            elif isinstance(rows[0], list):
                sheets = [{"name": "Лист1", "rows": rows}]
            else:
                sheets = [{"name": "Лист1", "rows": [[x] for x in rows]}]
    if not sheets:
        rows = [re.split(r"\s*[;\t]\s*|\s*,\s*", ln) for ln in str(spec.get("content") or "").splitlines() if ln.strip()]
        sheets = [{"name": "Лист1", "rows": rows}]
    first = True
    used = set()
    for i, sh in enumerate(sheets if isinstance(sheets, list) else []):
        if isinstance(sh, dict):
            base = re.sub(r"[\[\]:*?/\\]", " ", str(sh.get("name") or f"Лист{i + 1}")).strip()[:31] or f"Лист{i + 1}"
            rows = sh.get("rows") or []
        elif isinstance(sh, list):
            base = f"Лист{i + 1}"
            rows = sh
        else:
            continue
        name = base
        k = 2
        while name in used:
            suffix = f"_{k}"
            name = base[:31 - len(suffix)] + suffix
            k += 1
        used.add(name)
        ws = wb.active if first else wb.create_sheet()
        ws.title = name
        first = False
        for r_i, row in enumerate(rows if isinstance(rows, list) else [], 1):
            cells = row if isinstance(row, (list, tuple)) else [row]
            for c_i, val in enumerate(cells, 1):
                if isinstance(val, (dict, list)):
                    val = json.dumps(val, ensure_ascii=False)
                ws.cell(row=r_i, column=c_i, value=val)
        if ws.max_row >= 1:
            for cell in ws[1]:
                cell.font = Font(bold=True)
        for col in ws.columns:
            max_len = 0
            for cell in col:
                v = "" if cell.value is None else str(cell.value)
                max_len = max(max_len, min(len(v), 80))
            ws.column_dimensions[col[0].column_letter].width = min(max(10, max_len + 2), 60)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_docx(spec):
    from docx import Document
    lines = _to_text_lines(spec.get("lines"), spec.get("content"))
    doc = Document()
    for line in lines:
        s = str(line).rstrip()
        if not s.strip():
            continue
        if s.startswith("### "):
            doc.add_heading(s[4:].strip(), level=3)
        elif s.startswith("## "):
            doc.add_heading(s[3:].strip(), level=2)
        elif s.startswith("# "):
            doc.add_heading(s[2:].strip(), level=1)
        else:
            doc.add_paragraph(s)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _find_pdf_font():
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\DejaVuSans.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    for pat in ("/usr/share/fonts/**/*.ttf", r"C:\Windows\Fonts\*.ttf"):
        for p in glob.glob(pat, recursive=True):
            low = os.path.basename(p).lower()
            if any(k in low for k in ("dejavusans.", "liberationsans-regular", "arial.", "freesans.")):
                return p
    return None


def _build_pdf(spec):
    from reportlab.pdfgen import canvas
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    font_name = "Helvetica"
    font_path = _find_pdf_font()
    if font_path:
        try:
            pdfmetrics.registerFont(TTFont("VasilekFont", font_path))
            font_name = "VasilekFont"
        except Exception:
            font_name = "Helvetica"
    lines = _to_text_lines(spec.get("lines"), spec.get("content"))
    buf = io.BytesIO()
    page_w, page_h = A4
    left, right, top, bottom = 40, 40, 45, 40
    usable = page_w - left - right
    y = page_h - top
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(str(spec.get("filename") or "Васёк"))
    c.setFont(font_name, 11)
    for line in lines:
        s = str(line)
        if font_name == "Helvetica" and any(ord(ch) > 255 for ch in s):
            s = s.encode("ascii", "replace").decode("ascii")
        chunks = []
        cur = ""
        for w in s.split(" "):
            trial = (cur + " " + w).strip() if cur else w
            try:
                tw = pdfmetrics.stringWidth(trial, font_name, 11)
            except Exception:
                tw = len(trial) * 6
            if tw > usable and cur:
                chunks.append(cur)
                cur = w
            else:
                cur = trial
        chunks.append(cur)
        if not s.strip():
            chunks = [""]
        for chunk in chunks:
            if y < bottom:
                c.showPage()
                c.setFont(font_name, 11)
                y = page_h - top
            c.drawString(left, y, chunk)
            y -= 15
        y -= 4
    c.save()
    return buf.getvalue()


def _build_pptx(spec):
    from pptx import Presentation
    prs = Presentation()
    slides = spec.get("slides")
    if not isinstance(slides, list) or not slides:
        lines = _to_text_lines(spec.get("lines"), spec.get("content"))
        slides = [{"title": (lines[0] if lines else "Васёк"), "bullets": lines[1:20] if len(lines) > 1 else lines}]
    for sd in slides:
        if isinstance(sd, str):
            title, bullets = sd, []
        elif isinstance(sd, dict):
            title = str(sd.get("title") or "")
            bullets = sd.get("bullets") or sd.get("lines") or []
            if isinstance(bullets, str):
                bullets = bullets.splitlines()
        else:
            continue
        has_bullets = bool(bullets)
        layout = prs.slide_layouts[1] if has_bullets else prs.slide_layouts[0]
        slide = prs.slides.add_slide(layout)
        if slide.shapes.title is not None:
            slide.shapes.title.text = str(title)
        if has_bullets:
            try:
                tf = slide.placeholders[1].text_frame
                tf.text = str(bullets[0])
                for b in bullets[1:]:
                    p = tf.add_paragraph()
                    p.text = str(b)
            except Exception:
                pass
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _strip_code_fences(text):
    t = text or ""
    t = re.sub(r"^\s*```[a-zA-Z0-9_-]*\s*\n?", "", t)
    t = re.sub(r"\n?```\s*$", "", t)
    return t


def _extract_html_start(text):
    t = text or ""
    low = t.lower()
    for marker in ("<!doctype html", "<html"):
        idx = low.find(marker)
        if idx != -1 and idx <= 4000:
            return t[idx:]
    return t


def _html_complete(text):
    t = (text or "").strip()
    if not t:
        return False
    low = t.lower()
    if "</html>" not in low:
        return False
    for tag in ("html", "head", "body", "style", "script"):
        if low.count("<" + tag) > low.count("</" + tag):
            return False
    return t.rstrip().endswith(">")


def _merge_continuation(content, addition):
    a = (addition or "").strip("\n")
    if not a:
        return content
    if not content:
        return a
    max_k = min(len(content), len(a), 1500)
    for k in range(max_k, 3, -1):
        if content[-k:] == a[:k]:
            return content + a[k:]
    if a.lstrip().lower().startswith(("<!doctype html", "<html")) and "<!doctype" in content.lower():
        if _html_complete(a):
            return a
        idx = a.lower().find("<body")
        if idx != -1 and "<body" in content.lower():
            return content + "\n" + a[idx:]
    return content + a


GAME_WORDS_RE = r"(игру|игры|игрой|игрушк\w*|game|змейк\w*|тетрис\w*|2048|flappy|флэппи|аркад\w*|платформер\w*|лабиринт\w*|сапер\w*|крестики-?нолики|пазл\w*|квест\w*|викторин\w*)"


def is_html_request(text):
    low = (text or "").lower().replace("ё", "е")
    if re.search(r"(сайт|лендинг|веб-?страниц|html|хтмл|визитк|одностраничник)", low):
        return True
    if re.search(r"\b(сделай|создай|напиши|сверстай|разработай|собери|сделать|создать|написать|сделаем)\b[^\n]{0,60}\b" + GAME_WORDS_RE + r"\b", low):
        return True
    if re.search(r"\b(змейк\w*|тетрис\w*|2048|flappy|флэппи|аркад\w*|платформер\w*|лабиринт\w*|сапер\w*|крестики-?нолики)\b", low):
        return True
    return False


_HTML_SMOKE_JS = r'''
'use strict';
const fs = require('fs');
const file = process.argv[2];
let jsdom;
try { jsdom = require('jsdom'); } catch (e) { console.log(JSON.stringify({ unavailable: true })); process.exit(0); }
const { JSDOM, VirtualConsole } = jsdom;
const html = fs.readFileSync(file, 'utf8');
const errors = [];
let drawCalls = 0;

function makeStub() {
  const store = {};
  const target = function () {};
  return new Proxy(target, {
    get(t, p) {
      if (p === 'then' || p === Symbol.toPrimitive || p === Symbol.toStringTag) return undefined;
      if (p === 'toString') return () => '[stub]';
      if (p === 'valueOf') return () => 0;
      if (Object.prototype.hasOwnProperty.call(store, p)) return store[p];
      const child = makeStub();
      store[p] = child;
      return child;
    },
    set(t, p, v) { store[p] = v; return true; },
    apply() { return makeStub(); },
    construct() { return makeStub(); },
  });
}

function make2dCtx(canvas) {
  const ctx = {
    canvas,
    fillStyle: '#000', strokeStyle: '#000', lineWidth: 1, lineCap: 'butt', lineJoin: 'miter',
    globalAlpha: 1, globalCompositeOperation: 'source-over', font: '10px sans-serif',
    textAlign: 'start', textBaseline: 'alphabetic', shadowBlur: 0, shadowColor: 'rgba(0,0,0,0)',
    lineDashOffset: 0, filter: 'none', imageSmoothingEnabled: true, miterLimit: 10,
  };
  const methods = ['save', 'restore', 'beginPath', 'closePath', 'moveTo', 'lineTo', 'arc', 'arcTo', 'rect', 'roundRect',
    'fill', 'stroke', 'clip', 'fillRect', 'strokeRect', 'clearRect', 'fillText', 'strokeText', 'translate', 'rotate',
    'scale', 'transform', 'setTransform', 'resetTransform', 'drawImage', 'putImageData', 'setLineDash', 'quadraticCurveTo',
    'bezierCurveTo', 'ellipse'];
  for (const m of methods) ctx[m] = function () { drawCalls++; };
  ctx.measureText = (t) => ({ width: String(t == null ? '' : t).length * 8, actualBoundingBoxAscent: 8, actualBoundingBoxDescent: 2 });
  ctx.getImageData = (x, y, w, h) => ({ data: new Uint8ClampedArray(Math.max(1, (w || 1) * (h || 1) * 4)), width: w || 1, height: h || 1 });
  ctx.createImageData = (w, h) => ({ data: new Uint8ClampedArray(Math.max(1, (w || 1) * (h || 1) * 4)), width: w || 1, height: h || 1 });
  ctx.createLinearGradient = () => ({ addColorStop() {} });
  ctx.createRadialGradient = () => ({ addColorStop() {} });
  ctx.createConicGradient = () => ({ addColorStop() {} });
  ctx.createPattern = () => ({});
  ctx.isPointInPath = () => false;
  ctx.isPointInStroke = () => false;
  ctx.getTransform = () => ({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 });
  return ctx;
}

const vc = new VirtualConsole();
vc.on('jsdomError', (e) => {
  const msg = (e && (e.detail && e.detail.message ? e.detail.message : e.message)) || String(e);
  // jsdom не умеет современный CSS и ругается на него — это не ошибка страницы.
  if (/Could not parse CSS stylesheet/i.test(msg)) return;
  if (/^Not implemented:/i.test(msg)) return;
  errors.push(String(msg));
});

let dom;
try {
  dom = new JSDOM(html, {
    runScripts: 'dangerously',
    pretendToBeVisual: true,
    url: 'http://localhost/page.html',
    virtualConsole: vc,
    beforeParse(window) {
      const ctxCache = new WeakMap();
      window.HTMLCanvasElement.prototype.getContext = function (type) {
        if (!/2d/i.test(String(type || '2d'))) return makeStub();
        let c = ctxCache.get(this);
        if (!c) { c = make2dCtx(this); ctxCache.set(this, c); }
        return c;
      };
      window.HTMLCanvasElement.prototype.toDataURL = function () { return 'data:image/png;base64,'; };
      window.matchMedia = window.matchMedia || function () {
        return { matches: false, media: '', addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {}, dispatchEvent() { return false; } };
      };
      window.alert = function () {};
      window.confirm = function () { return true; };
      window.prompt = function () { return ''; };
      window.scrollTo = window.scrollTo || function () {};
      window.HTMLElement.prototype.requestFullscreen = function () { return Promise.resolve(); };
      if (window.document && window.document.documentElement) {
        window.document.documentElement.requestFullscreen = function () { return Promise.resolve(); };
      }
      window.document.exitFullscreen = function () { return Promise.resolve(); };
      try { window.navigator.vibrate = function () { return true; }; } catch (e) {}
      const StubCtor = function () { return makeStub(); };
      window.IntersectionObserver = StubCtor;
      window.ResizeObserver = StubCtor;
      window.AudioContext = StubCtor;
      window.webkitAudioContext = StubCtor;
      window.fetch = function () {
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}), text: () => Promise.resolve('') });
      };
      try {
        if (window.HTMLMediaElement) {
          window.HTMLMediaElement.prototype.play = () => Promise.resolve();
          window.HTMLMediaElement.prototype.pause = () => {};
        }
      } catch (e) {}
      window.addEventListener('error', (e) => {
        errors.push(String((e && (e.message || (e.error && e.error.message))) || e));
      });
      window.addEventListener('unhandledrejection', (e) => {
        errors.push('Promise rejection: ' + String((e && e.reason && (e.reason.message || e.reason)) || e));
      });
    },
  });
} catch (e) {
  console.log(JSON.stringify({ ok: false, errors: ['init: ' + ((e && e.message) || e)], drawCalls }));
  process.exit(0);
}

const window = dom.window;
const document = window.document;

function findStart() {
  const els = Array.from(document.querySelectorAll('button, a, [role="button"], [data-start], .btn'));
  const textRe = /(играть|начать|старт|поехали|вперёд|вперед|play|start|tap|тапни|запуск)/i;
  let el = els.find((e) => textRe.test((e.textContent || '').trim())) ||
           els.find((e) => /(start|play|играть|начать)/i.test((e.id || '') + ' ' + (e.getAttribute('data-action') || '')));
  if (!el) {
    const c = document.querySelector('canvas');
    if (c) el = c;
  }
  return el;
}

setTimeout(() => {
  try {
    const startEl = findStart();
    if (startEl) {
      try { startEl.dispatchEvent(new window.MouseEvent('mousedown', { bubbles: true, cancelable: true })); } catch (e) {}
      try { startEl.dispatchEvent(new window.Event('pointerdown', { bubbles: true, cancelable: true })); } catch (e) {}
      try { startEl.click(); } catch (e) { errors.push('click: ' + ((e && e.message) || e)); }
    }
  } catch (e) { errors.push('start click: ' + ((e && e.message) || e)); }
  setTimeout(() => {
    const uniq = [...new Set(errors)];
    const hasCanvas = !!document.querySelector('canvas');
    const result = { ok: uniq.length === 0, errors: uniq.slice(0, 5), drawCalls, hasCanvas };
    if (uniq.length === 0 && hasCanvas && drawCalls === 0) {
      result.ok = false;
      result.errors = ['после запуска игры канвас ничего не рисует (0 обращений к отрисовке)'];
    }
    console.log(JSON.stringify(result));
    try { window.close(); } catch (e) {}
    setTimeout(() => process.exit(0), 20);
  }, 450);
}, 120);
'''


def _html_runtime_check(content):
    """Открывает страницу в jsdom (Node), нажимает «Играть» и ловит ошибки выполнения."""
    node = shutil.which("node")
    if not node:
        return []
    tmp_html = tmp_js = None
    try:
        fd, tmp_html = tempfile.mkstemp(suffix=".html")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        fd2, tmp_js = tempfile.mkstemp(suffix=".cjs")
        with os.fdopen(fd2, "w", encoding="utf-8") as f:
            f.write(_HTML_SMOKE_JS)
        env = dict(os.environ)
        nm = str(Path(__file__).resolve().parent / "node_modules")
        env["NODE_PATH"] = nm + (os.pathsep + env["NODE_PATH"] if env.get("NODE_PATH") else "")
        res = subprocess.run([node, tmp_js, tmp_html], capture_output=True, text=True, timeout=45, env=env)
        out = (res.stdout or "").strip()
        if not out:
            return []
        data = json.loads(out.splitlines()[-1])
        if data.get("unavailable"):
            return []
        if data.get("ok"):
            return []
        errs = data.get("errors") or ["неизвестная ошибка"]
        return ["ошибка при запуске страницы: " + "; ".join(str(e).strip()[:220] for e in errs[:3])]
    except Exception as e:
        log.info(f"html runtime check skipped: {e}")
        return []
    finally:
        for p in (tmp_html, tmp_js):
            if p:
                try:
                    os.unlink(p)
                except Exception:
                    pass


def _html_checks(content):
    """Проверка HTML/JS: ссылки на id, синтаксис и запуск в jsdom с нажатием «Играть»."""
    issues = []
    low = (content or "").lower()
    if "<html" not in low:
        issues.append("нет тега <html>")
    if "</html>" not in low:
        issues.append("нет закрывающего тега </html>")
    ids = set(re.findall(r'\bid\s*=\s*["\']([^"\']+)["\']', content, flags=re.I))
    refs = set()
    for pat in (
        r'getElementById\s*\(\s*["\']([^"\']+)["\']\s*\)',
        r'\$\s*\(\s*["\']([A-Za-z][\w\-]*)["\']\s*\)',
        r'querySelector(?:All)?\s*\(\s*["\']#([A-Za-z][\w\-]*)["\']\s*\)',
    ):
        for m in re.findall(pat, content):
            refs.add(m)
    missing = sorted(r for r in refs if r not in ids)
    if missing:
        issues.append("в JS используются несуществующие id: " + ", ".join(missing[:12]))
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", content, flags=re.S | re.I)
    js = "\n;\n".join(s for s in scripts if s.strip())
    if js.strip():
        node = shutil.which("node")
        if node:
            tmp = None
            try:
                fd, tmp = tempfile.mkstemp(suffix=".js")
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(js)
                res = subprocess.run([node, "--check", tmp], capture_output=True, text=True, timeout=20)
                if res.returncode != 0:
                    lines = [ln for ln in (res.stderr or "").strip().splitlines() if ln.strip()]
                    best = ""
                    for ln in lines:
                        if "SyntaxError" in ln:
                            best = ln
                            break
                    if not best:
                        for ln in lines:
                            if ln.strip().startswith("^"):
                                best = ln
                        if not best and lines:
                            best = lines[0]
                    issues.append("ошибка синтаксиса JS: " + (best[:240] if best else "node --check failed"))
            except Exception:
                pass
            finally:
                if tmp:
                    try:
                        os.unlink(tmp)
                    except Exception:
                        pass
    if not issues:
        issues.extend(_html_runtime_check(content))
    return issues


def _html_fix_messages(request, content, issues):
    return [
        {"role": "system", "content": HTML_AGENT_SYSTEM_PROMPT},
        {"role": "user", "content": _shield_lt(request)},
        {"role": "assistant", "content": _shield_lt(content)},
        {"role": "user", "content": (
            "В этом HTML-файле есть ошибки, из-за которых страница или игра не работает:\n- "
            + "\n- ".join(_shield_lt(i) for i in issues)
            + "\nИсправь их: убери обращения к несуществующим элементам или добавь недостающие элементы/кнопки, "
              "исправь синтаксис JS. Верни ВЕСЬ исправленный HTML-файл целиком, от доктайпа до закрывающего тега html, без markdown и пояснений. "
            + _HTML_SHIELD_NOTE
        )},
    ]


def _finish_html_with_continuation(base_messages, content, model, temperature=0.25):
    """Если ответ оборвался, просит модель дописать HTML до конца. Возвращает (content, model)."""
    for _ in range(12):
        if _html_complete(content):
            break
        cont_messages = [
            {"role": "system", "content": HTML_AGENT_SYSTEM_PROMPT},
            {"role": "user", "content": _shield_lt(base_messages[1]["content"])},
            {"role": "assistant", "content": _shield_lt(content[-6000:])},
            {"role": "user", "content": "Продолжи HTML-файл ровно с того места, где текст оборвался, без markdown и пояснений. Закончи файл закрывающими тегами. " + _HTML_SHIELD_NOTE},
        ]
        more, err, used = _arena_chat_resilient(cont_messages, model, 8192, temperature)
        if used:
            model = used
        if err or not (more or "").strip():
            break
        content = _merge_continuation(content, _strip_code_fences(more))
    return content, model


def create_html_file_agent(request, model=None):
    content = ""
    last_err = None
    model_used = model if (model and model in ARENA_MODELS) else arena_pick_random_model()
    t_game = time.time()
    example_kind = pick_html_example_kind(request)
    example_prompt = build_html_user_prompt(request, with_example=True)
    _diag_sync({"stage": "game_start", "model": model_used, "ex": example_kind, "ex_bytes": len(example_prompt), "req": (request or "")[:60]})
    # 0) Первичная генерация: если модель Arena не отвечает, пробуем следующую (до 2 смен модели).
    for model_try in range(3):
        if example_kind == "site":
            first_prompt = build_site_user_prompt(request, with_example=True)
        else:
            first_prompt = example_prompt
        messages = [
            {"role": "system", "content": HTML_AGENT_SYSTEM_PROMPT},
            {"role": "user", "content": first_prompt},
        ]
        t_round = time.time()
        text, err, used = _arena_chat_resilient(messages, model_used, 8192, 0.35)
        if used:
            model_used = used
        chunk = _strip_code_fences(text) if text else ""
        _diag_sync({"stage": "game_round", "att": 1, "round": 1, "mtry": model_try + 1, "model": model_used, "err": (str(err)[:80] if err else (None if chunk.strip() else "empty")), "chunk": len(chunk or ""), "len": len(content), "ms": int((time.time() - t_round) * 1000)})
        if not err and chunk.strip() and "<html" in chunk.lower():
            content = _extract_html_start(chunk)
            break
        if not err and chunk.strip() and "<html" not in chunk.lower():
            last_err = "модель вернула текст без HTML-кода"
        else:
            last_err = err or "модель вернула пустой ответ"
        log.warning(f"html gen first round failed (model try {model_try + 1}): {last_err}")
        content = ""
    # 1) Если ответ оборвался — продолжаем, пока файл не дойдёт до конца (60 раундов продолжения).
    if content.strip():
        for round_i in range(60):
            if _html_complete(content):
                break
            messages = [
                {"role": "system", "content": HTML_AGENT_SYSTEM_PROMPT},
                {"role": "user", "content": _shield_lt(request)},
                {"role": "assistant", "content": _shield_lt(content[-6000:])},
                {"role": "user", "content": "Продолжи HTML-файл ровно с того места, где текст оборвался. Не повторяй уже написанное, не начинай заново с доктайпа или открывающего тега html, не добавляй markdown и пояснения — только продолжение кода. Закончи файл закрывающими тегами. " + _HTML_SHIELD_NOTE},
            ]
            t_round = time.time()
            text, err, used = _arena_chat_resilient(messages, model_used, 8192, 0.35)
            if used:
                model_used = used
            chunk = _strip_code_fences(text) if text else ""
            if err or not chunk.strip():
                last_err = err or "модель вернула пустой ответ"
                log.warning(f"html gen continue round {round_i + 1}: {last_err}")
                _diag_sync({"stage": "game_round", "att": 1, "round": round_i + 2, "model": model_used, "err": str(last_err)[:80], "chunk": len(chunk or ""), "len": len(content), "ms": int((time.time() - t_round) * 1000)})
                break
            content = _merge_continuation(content, chunk)
            _diag_sync({"stage": "game_round", "att": 1, "round": round_i + 2, "model": model_used, "err": None, "chunk": len(chunk or ""), "len": len(content), "complete": _html_complete(content), "ms": int((time.time() - t_round) * 1000)})
            if _html_complete(content):
                break
    if not content.strip():
        _diag_sync({"stage": "game_end", "ok": False, "err": str(last_err)[:120], "ms": int((time.time() - t_game) * 1000)})
        return None, None, last_err or "ИИ не вернул HTML-код", model_used
    low = content.lower()
    if not _html_complete(content):
        if "</body>" not in low:
            content += "\n</body>"
        if "</html>" not in low:
            content += "\n</html>"
    # 2) Проверка кода и автоисправление ошибок (несуществующие id, синтаксис JS, запуск в jsdom).
    for fix_i in range(3):
        issues = _html_checks(content)
        _diag_sync({"stage": "game_check", "try": fix_i + 1, "len": len(content), "issues": [str(i)[:80] for i in issues[:3]]})
        if not issues:
            break
        log.warning(f"html checks failed (try {fix_i + 1}/3): {issues}")
        fix_messages = _html_fix_messages(request, content, issues)
        t_fix = time.time()
        text, err, used = _arena_chat_resilient(fix_messages, model_used, 8192, 0.25)
        if used:
            model_used = used
        if err or not (text or "").strip():
            last_err = err or "модель вернула пустой ответ при исправлении"
            log.warning(f"html fix attempt {fix_i + 1} failed: {last_err}")
            _diag_sync({"stage": "game_fix", "try": fix_i + 1, "err": str(last_err)[:80], "ms": int((time.time() - t_fix) * 1000)})
            if last_err == ARENA_CF_ERR:
                break
            continue
        fixed = _extract_html_start(_strip_code_fences(text))
        fixed, model_used = _finish_html_with_continuation(fix_messages, fixed, model_used, 0.25)
        if not fixed.strip() or not _html_complete(fixed):
            log.warning("html fix incomplete; keeping previous version")
            _diag_sync({"stage": "game_fix", "try": fix_i + 1, "err": "incomplete", "chunk": len(fixed), "ms": int((time.time() - t_fix) * 1000)})
            continue
        new_issues = _html_checks(fixed)
        if not new_issues:
            content = fixed
            break
        if len(new_issues) <= len(issues):
            content = fixed
        log.warning(f"html fix {fix_i + 1} still has issues: {new_issues}")
    final_issues = _html_checks(content)
    _diag_sync({"stage": "game_end", "ok": not final_issues, "len": len(content), "issues": [str(i)[:80] for i in final_issues[:3]], "ms": int((time.time() - t_game) * 1000)})
    if final_issues:
        # Автоисправление не выдало идеально чистую страницу, но если игра собирается
        # и предупреждения не критичные (например, канвас не рисовал в jsdom) — отдаём как есть.
        hard = [i for i in final_issues if "синтаксиса" in i or "несуществующие id" in i or "нет тега" in i]
        if hard:
            log.warning(f"html final issues: {final_issues}")
            return None, None, "Не получилось собрать рабочую страницу: " + "; ".join(final_issues[:3]), model_used
        log.warning(f"html delivered with minor issues: {final_issues}")
    m = re.search(r"([\w\-]+\.html?)", request or "", re.IGNORECASE)
    raw_name = m.group(1) if m else "index.html"
    filename = _sanitize_filename(raw_name, "html")
    return filename, content.encode("utf-8"), None, model_used


def edit_html_file_agent(old_html, request, model=None):
    """Правит существующий HTML-сайт/игру по запросу пользователя. Возвращает (filename, data, err, model_used)."""
    model_used = model if (model and model in ARENA_MODELS) else arena_pick_random_model()
    t0 = time.time()
    _diag_sync({"stage": "edit_start", "model": model_used, "old": len(old_html or ""), "req": (request or "")[:60]})
    orig_len = len(old_html or "")
    content = ""
    last_err = None
    for model_try in range(2):
        messages = [
            {"role": "system", "content": HTML_AGENT_SYSTEM_PROMPT},
            {"role": "user", "content": build_edit_user_prompt(old_html, request)},
        ]
        text, err, used = _arena_chat_resilient(messages, model_used, 8192, 0.3)
        if used:
            model_used = used
        chunk = _strip_code_fences(text) if text else ""
        if err or not chunk.strip():
            last_err = err or "модель вернула пустой ответ"
            _diag_sync({"stage": "edit_round", "mtry": model_try + 1, "err": str(last_err)[:80], "chunk": len(chunk or "")})
            if err == ARENA_CF_ERR:
                break
            continue
        if "<html" not in chunk.lower():
            last_err = "модель вернула текст без HTML-кода"
            _diag_sync({"stage": "edit_round", "mtry": model_try + 1, "err": last_err, "chunk": len(chunk)})
            continue
        content = _extract_html_start(chunk)
        break
    if not content.strip():
        _diag_sync({"stage": "edit_end", "ok": False, "err": str(last_err)[:120], "ms": int((time.time() - t0) * 1000)})
        return None, None, last_err or "ИИ не вернул HTML-код", model_used
    for round_i in range(40):
        if _html_complete(content):
            break
        messages = [
            {"role": "system", "content": HTML_AGENT_SYSTEM_PROMPT},
            {"role": "user", "content": _shield_lt("Правка страницы: " + (request or ""))},
            {"role": "assistant", "content": _shield_lt(content[-6000:])},
            {"role": "user", "content": "Продолжи HTML-файл ровно с того места, где текст оборвался. Не повторяй уже написанное, не начинай заново с доктайпа или открывающего тега html, не добавляй markdown и пояснения — только продолжение кода. Закончи файл закрывающими тегами. " + _HTML_SHIELD_NOTE},
        ]
        t_round = time.time()
        text, err, used = _arena_chat_resilient(messages, model_used, 8192, 0.3)
        if used:
            model_used = used
        chunk = _strip_code_fences(text) if text else ""
        if err or not chunk.strip():
            last_err = err or "модель вернула пустой ответ"
            _diag_sync({"stage": "edit_round", "round": round_i + 2, "err": str(last_err)[:80], "chunk": len(chunk or ""), "len": len(content), "ms": int((time.time() - t_round) * 1000)})
            break
        content = _merge_continuation(content, chunk)
        _diag_sync({"stage": "edit_round", "round": round_i + 2, "err": None, "chunk": len(chunk), "len": len(content), "complete": _html_complete(content), "ms": int((time.time() - t_round) * 1000)})
        if _html_complete(content):
            break
    low = content.lower()
    if not _html_complete(content):
        if "</body>" not in low:
            content += "\n</body>"
        if "</html>" not in low:
            content += "\n</html>"
    for fix_i in range(2):
        issues = _html_checks(content)
        _diag_sync({"stage": "edit_check", "try": fix_i + 1, "len": len(content), "issues": [str(i)[:80] for i in issues[:3]]})
        if not issues:
            break
        fix_messages = _html_fix_messages(request, content, issues)
        text, err, used = _arena_chat_resilient(fix_messages, model_used, 8192, 0.25)
        if used:
            model_used = used
        if err or not (text or "").strip():
            if err == ARENA_CF_ERR:
                break
            continue
        fixed = _extract_html_start(_strip_code_fences(text))
        fixed, model_used = _finish_html_with_continuation(fix_messages, fixed, model_used, 0.25)
        if not fixed.strip() or not _html_complete(fixed):
            continue
        new_issues = _html_checks(fixed)
        if not new_issues or len(new_issues) <= len(issues):
            content = fixed
        if not new_issues:
            break
    final_issues = _html_checks(content)
    hard = [i for i in final_issues if "синтаксиса" in i or "несуществующие id" in i or "нет тега" in i]
    ok = not hard
    _diag_sync({"stage": "edit_end", "ok": ok, "len": len(content), "old": orig_len, "issues": [str(i)[:80] for i in final_issues[:3]], "ms": int((time.time() - t0) * 1000)})
    if not ok:
        return None, None, "Не получилось применить правку: " + "; ".join(final_issues[:3]), model_used
    m = re.search(r"([\w\-]+\.html?)", request or "", re.IGNORECASE)
    raw_name = m.group(1) if m else "index.html"
    filename = _sanitize_filename(raw_name, "html")
    return filename, content.encode("utf-8"), None, model_used


def _wait_url_live(url, timeout=150):
    """GitHub Pages собирается 20–90 секунд — ждём, пока страница реально откроется."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            check_url = url + ("&" if "?" in url else "?") + "check=" + str(int(time.time()))
            req = urllib.request.Request(check_url, headers={"User-Agent": "Mozilla/5.0", "Cache-Control": "no-cache"})
            with urllib.request.urlopen(req, timeout=15, context=TLS) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(3)
    log.warning(f"publish: страница не ответила 200 за {timeout}s: {url}")
    return False


def publish_html_to_site(filename, data):
    if not PUBLISH_TOKEN:
        log.warning("publish_html_to_site: PUBLISH_TOKEN не задан")
        return None
    try:
        stem = _sanitize_filename(filename, "html").rsplit(".", 1)[0]
        ascii_stem = re.sub(r"[^a-zA-Z0-9_-]+", "-", stem).strip("-")[:40] or "site"
        slug = f"{ascii_stem}-{int(time.time())}-{os.urandom(2).hex()}.html"
        path = f"docs/generated/{slug}"
        api = f"https://api.github.com/repos/{PUBLISH_REPO}/contents/{path}"
        headers = {
            "Authorization": f"Bearer {PUBLISH_TOKEN}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "vasek-bot",
        }
        payload = {
            "message": f"Publish HTML: {filename}",
            "content": base64.b64encode(data).decode(),
            "branch": PUBLISH_BRANCH,
        }
        req = urllib.request.Request(
            api,
            data=json.dumps(payload).encode("utf-8"),
            headers={**headers, "Content-Type": "application/json"},
            method="PUT",
        )
        with urllib.request.urlopen(req, timeout=30, context=TLS) as r:
            r.read()
        url = f"{PUBLISH_PAGES_BASE.rstrip('/')}/generated/{slug}"
        _wait_url_live(url, 150)
        return url
    except Exception as e:
        log.warning(f"publish html failed: {e}")
        return None


def build_file_from_spec(spec):
    raw_name = str(spec.get("filename") or "").strip()
    raw_fmt = str(spec.get("format") or "").strip().lower().lstrip(".")
    file_ext = raw_name.rsplit(".", 1)[-1].lower() if "." in raw_name else ""
    fmt = FILE_FORMAT_ALIASES.get(raw_fmt, raw_fmt)
    if not fmt:
        fmt = FILE_FORMAT_ALIASES.get(file_ext, file_ext)
    ext = FILE_EXT_BY_FORMAT.get(fmt) or (fmt if re.fullmatch(r"[a-z0-9]{1,8}", fmt or "") else None) or FILE_EXT_BY_FORMAT.get(file_ext) or "txt"
    if ext in FILE_FORMAT_ALIASES:
        ext = FILE_FORMAT_ALIASES[ext]
    ext = FILE_EXT_BY_FORMAT.get(ext, ext)
    filename = _sanitize_filename(raw_name, ext)
    real_ext = filename.rsplit(".", 1)[-1].lower()
    if real_ext in ("xlsx", "xlsm"):
        data = _build_xlsx(spec)
    elif real_ext == "docx":
        data = _build_docx(spec)
    elif real_ext == "pdf":
        data = _build_pdf(spec)
    elif real_ext == "pptx":
        data = _build_pptx(spec)
    elif real_ext == "csv" and spec.get("rows"):
        rows = spec.get("rows")
        if rows and isinstance(rows[0], dict) and "rows" in rows[0]:
            rows = rows[0].get("rows") or []
        out = io.StringIO()
        wr = csv.writer(out, delimiter=";")
        for row in rows if isinstance(rows, list) else []:
            wr.writerow([str(x) if not isinstance(x, (dict, list)) else json.dumps(x, ensure_ascii=False) for x in (row if isinstance(row, (list, tuple)) else [row])])
        data = out.getvalue().encode("utf-8")
    else:
        content = spec.get("content")
        if isinstance(content, (dict, list)):
            content = json.dumps(content, ensure_ascii=False, indent=2)
        if content is None:
            content = ""
        if not str(content).strip() and spec.get("lines"):
            content = "\n".join(str(x) for x in spec.get("lines"))
        if real_ext == "json" and isinstance(content, str):
            try:
                content = json.dumps(json.loads(content), ensure_ascii=False, indent=2)
            except Exception:
                pass
        data = str(content).encode("utf-8")
    return filename, data


def create_file_from_request(request):
    """Создание файла или игры через случайную модель Arena AI. Возвращает (filename, data, err, model_used)."""
    if is_html_request(request):
        return create_html_file_agent(request)
    raw = ""
    spec = None
    last_err = None
    model_used = arena_pick_random_model()
    for round_i in range(20):
        if round_i == 0:
            messages = [
                {"role": "system", "content": FILE_SYSTEM_PROMPT},
                {"role": "user", "content": _shield_lt(request)},
            ]
        else:
            messages = [
                {"role": "system", "content": FILE_SYSTEM_PROMPT},
                {"role": "user", "content": _shield_lt(request)},
                {"role": "assistant", "content": _shield_lt(raw[-6000:])},
                {"role": "user", "content": "Продолжи JSON-ответ ровно с места обрыва, не повторяя уже написанное, без markdown и пояснений. Закончи корректный JSON. " + _HTML_SHIELD_NOTE},
            ]
        text, err, used = _arena_chat_resilient(messages, model_used, 3000, 0.35)
        if used:
            model_used = used
        if err:
            last_err = err
            if not raw:
                return None, None, err, model_used
            break
        chunk = _strip_code_fences(text) if text else ""
        if not chunk.strip():
            last_err = "модель вернула пустой ответ"
            break
        raw = chunk if round_i == 0 else _merge_continuation(raw, chunk)
        spec = _extract_json_object(raw)
        if isinstance(spec, dict):
            break
    if not isinstance(spec, dict):
        spec = {"filename": "vasilek-file.txt", "format": "txt", "content": (raw or "").strip()}
    if not any(spec.get(k) for k in ("content", "lines", "rows", "sheets", "slides")):
        return None, None, last_err or "ИИ не вернул содержимое файла", model_used
    try:
        filename, data = build_file_from_spec(spec)
    except Exception as e:
        log.warning(f"build file error: {e}")
        return None, None, f"Не удалось собрать файл: {e}", model_used
    return filename, data, None, model_used


# ============================ Страницы: память и публикация ============================


def publish_html_update(slug, filename, data):
    """Обновляет уже опубликованную страницу по тому же адресу (та же ссылка)."""
    if not PUBLISH_TOKEN or not slug:
        return None
    try:
        path = f"docs/generated/{slug}"
        api = f"https://api.github.com/repos/{PUBLISH_REPO}/contents/{path}?ref={PUBLISH_BRANCH}"
        headers = {
            "Authorization": f"Bearer {PUBLISH_TOKEN}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "vasek-bot",
        }
        sha = None
        try:
            req = urllib.request.Request(api, headers=headers)
            with urllib.request.urlopen(req, timeout=25, context=TLS) as r:
                sha = json.loads(r.read().decode("utf-8", "replace")).get("sha")
        except Exception:
            sha = None
        payload = {
            "message": f"Update HTML: {filename}",
            "content": base64.b64encode(data).decode(),
            "branch": PUBLISH_BRANCH,
        }
        if sha:
            payload["sha"] = sha
        req = urllib.request.Request(
            f"https://api.github.com/repos/{PUBLISH_REPO}/contents/{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={**headers, "Content-Type": "application/json"},
            method="PUT",
        )
        with urllib.request.urlopen(req, timeout=30, context=TLS) as r:
            r.read()
        url = f"{PUBLISH_PAGES_BASE.rstrip('/')}/generated/{slug}"
        _wait_url_live(url, 150)
        return url
    except Exception as e:
        log.warning(f"publish html update failed: {e}")
        return None


def fetch_published_html(slug):
    """Скачивает текущий HTML страницы из репозитория сайта."""
    if not PUBLISH_TOKEN or not slug:
        return None
    try:
        api = f"https://api.github.com/repos/{PUBLISH_REPO}/contents/docs/generated/{slug}?ref={PUBLISH_BRANCH}"
        headers = {
            "Authorization": f"Bearer {PUBLISH_TOKEN}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "vasek-bot",
        }
        req = urllib.request.Request(api, headers=headers)
        with urllib.request.urlopen(req, timeout=25, context=TLS) as r:
            j = json.loads(r.read().decode("utf-8", "replace"))
        content = j.get("content") or ""
        if not content:
            return None
        return base64.b64decode(content).decode("utf-8", "replace")
    except Exception as e:
        log.warning(f"fetch published html failed: {e}")
        return None


def remember_page(url, slug, filename, chat_id, msg_ids=None):
    """Запоминает опубликованную страницу и сообщения о ней (чтобы потом редактировать ответом)."""
    if not url or not slug:
        return
    pages = DATA.setdefault("pages", {})
    if not isinstance(pages, dict):
        pages = {}
        DATA["pages"] = pages
    entry = {
        "url": url,
        "slug": slug,
        "filename": filename or "index.html",
        "chat_id": int(chat_id or 0),
        "ts": time.time(),
    }
    pages[str(url)] = entry
    for mid in (msg_ids or []):
        if mid:
            pages["msg:" + str(mid)] = entry
    keys = list(pages.keys())
    if len(keys) > 400:
        for k in keys[: len(keys) - 400]:
            pages.pop(k, None)
    save_data(sync=False)
    sync_data_if_due()


def find_page_for_reply(reply_msg):
    """Ищет страницу, к сообщению о которой пользователь ответил (reply)."""
    if reply_msg is None:
        return None
    pages = DATA.get("pages", {})
    if not isinstance(pages, dict):
        return None
    rid = getattr(reply_msg, "message_id", None)
    if rid:
        e = pages.get("msg:" + str(rid))
        if isinstance(e, dict) and e.get("url"):
            return e
    text = (getattr(reply_msg, "text", None) or getattr(reply_msg, "caption", None) or "")
    m = re.search(r"https?://[^\s<>\"']+", text)
    if m:
        cand = m.group(0).rstrip(".,;:)!?»\"'")
        e = pages.get(cand)
        if isinstance(e, dict) and e.get("url"):
            return e
    return None


def _looks_like_edit_request(text):
    low = (text or "").lower().replace("ё", "е")
    return bool(re.search(r"(отредакт|редакт|исправ|измен|добав|убери|удали|поменя|замени|переделай|обнови|дополни|вставь|сделай\s+\w+\s+(красивее|больше|лучше)|улучш|перекрас|расшир|поправ)", low))


# ============================ Оплата генерации (3 ⭐) ============================


def _short_pid():
    return os.urandom(5).hex()


def _gen_is_free(uid):
    return str(uid) in GEN_FREE_IDS or GEN_STARS_PRICE <= 0


async def _notify_gen(bot, uid, origin, text):
    try:
        await bot.send_message(int(uid), text)
    except Exception:
        pass
    if origin == "relay":
        await relay_publish_text(uid, "assistant", text)


async def send_generation_invoice(bot, uid, origin, text, page=None):
    """Выставляет счёт GEN_STARS_PRICE ⭐ за генерацию через Arena (игру, сайт, файл или правку)."""
    price = GEN_STARS_PRICE
    pid = _short_pid()
    pending = DATA.setdefault("gen_pending", {})
    if not isinstance(pending, dict):
        pending = {}
        DATA["gen_pending"] = pending
    pending[pid] = {
        "uid": int(uid),
        "origin": origin,
        "text": (text or "")[:2500],
        "page": page if isinstance(page, dict) else None,
        "ts": time.time(),
        "state": "waiting",
    }
    if len(pending) > 50:
        old = sorted(pending.items(), key=lambda kv: float((kv[1] or {}).get("ts") or 0))
        for k, _ in old[: len(pending) - 50]:
            pending.pop(k, None)
    save_data(sync=False)
    sync_data_if_due()
    if page:
        title = "Правка сайта (Arena AI)"
        desc = f"Изменения в странице «{page.get('filename') or 'сайт'}» — {price} ⭐ (Arena AI)."
    else:
        low = (text or "").lower()
        if pick_html_example_kind(text) == "3d":
            what = "3D-игры"
        elif is_html_request(text) and not re.search(r"(сайт|лендинг|визитк|веб-?страниц|страниц)", low):
            what = "игры"
        elif is_html_request(text):
            what = "сайта"
        else:
            what = "файла"
        title = f"Создание {what} (Arena AI)"
        desc = f"Запрос: «{(text or '')[:80]}». Стоимость — {price} ⭐."
    ok = False
    try:
        await bot.send_invoice(
            chat_id=int(uid),
            title=title[:32],
            description=desc[:255],
            payload=f"gen:{pid}",
            provider_token="",
            currency="XTR",
            prices=[LabeledPrice(label="Генерация (Arena AI)", amount=price)],
        )
        ok = True
    except Exception as e:
        log.warning(f"send_invoice failed: {e!r}")
    if ok:
        tip = f"💫 Генерация через Arena AI стоит {price} ⭐ — счёт отправлен в Telegram-чат с ботом. После оплаты сразу начну."
    else:
        tip = "⚠️ Не удалось выставить счёт на оплату. Попробуй ещё раз чуть позже."
    await _notify_gen(bot, uid, origin, tip)


async def _gen_charge_refund(bot, uid, charge_id, total):
    if charge_id:
        try:
            ok = await bot.refund_star_payment(user_id=int(uid), telegram_payment_charge_id=str(charge_id), request_timeout=25)
            if ok:
                log.info(f"gen refund ok: uid={uid} charge={charge_id}")
        except Exception as e:
            log.warning(f"gen refund failed: {e!r}")


async def on_generation_paid(bot, uid, pid, total, charge_id, origin_hint=None):
    """Вызывается после оплаты счёта gen:<pid> — запускает генерацию."""
    pending = DATA.get("gen_pending") or {}
    task = pending.get(pid) if isinstance(pending, dict) else None
    if not isinstance(task, dict):
        await _gen_charge_refund(bot, uid, charge_id, total)
        return
    if str(task.get("state")) == "running":
        return
    task["state"] = "running"
    task["charge_id"] = charge_id
    task["paid_ts"] = time.time()
    save_data(sync=False)
    sync_data_if_due()
    origin = task.get("origin") or origin_hint or "tg"
    await _notify_gen(bot, uid, origin, f"✅ Оплата получена ({total} ⭐). Начинаю…")
    _spawn_bg(run_paid_generation(bot, task, pid))


async def run_paid_generation(bot, task, pid):
    uid = int(task.get("uid") or 0)
    origin = task.get("origin") or "tg"
    text = task.get("text") or ""
    page = task.get("page")
    try:
        if page:
            await run_edit_flow(bot, uid, origin, text, page)
        else:
            await run_create_flow(bot, uid, origin, text)
    except Exception as e:
        log.warning(f"run_paid_generation error: {e!r}", exc_info=True)
        try:
            await _notify_gen(bot, uid, origin, "⚠️ Что-то пошло не так во время генерации. Попробуй ещё раз.")
        except Exception:
            pass
    finally:
        pending = DATA.get("gen_pending")
        if isinstance(pending, dict):
            pending.pop(pid, None)
            save_data(sync=False)
            sync_data_if_due()


# ============================ Потоки генерации ============================


async def run_create_flow(bot, chat_id, origin, text):
    """Генерация файла/игры/сайта через Arena и доставка результата (TG + мини-приложение)."""
    chat_id = int(chat_id)
    await relay_publish_progress(chat_id, 12, "Разбираю запрос на файл…")
    try:
        await bot.send_chat_action(chat_id, ChatAction.UPLOAD_DOCUMENT)
    except Exception:
        pass
    await relay_publish_progress(chat_id, 20, "ИИ придумывает содержимое файла…")
    stop = asyncio.Event()
    ticker = _spawn_bg(_progress_ticker(chat_id, 20, 72, "ИИ придумывает содержимое файла…", stop))
    filename, data, err, model_used = await asyncio.to_thread(create_file_from_request, text)
    stop.set()
    try:
        await ticker
    except Exception:
        pass
    if err or not data:
        msg_text = f"⚠️ {err or 'Не получилось создать файл.'}"
        try:
            await bot.send_message(chat_id, msg_text)
        except Exception:
            pass
        await relay_publish_text(chat_id, "assistant", msg_text)
        return
    is_html = filename.lower().endswith((".html", ".htm"))
    if not is_html and len(data) > 49 * 1024 * 1024:
        msg_text = "📦 Файл получился больше 49 МБ — слишком большой для Telegram."
        try:
            await bot.send_message(chat_id, msg_text)
        except Exception:
            pass
        await relay_publish_text(chat_id, "assistant", msg_text)
        return
    await relay_publish_progress(chat_id, 82, "Собираю файл…")
    page_url = None
    if is_html:
        await relay_publish_progress(chat_id, 86, "Публикую HTML-страницу…")
        page_url = await asyncio.to_thread(publish_html_to_site, filename, data)
    caption = f"📄 Готово: {filename}"
    if page_url:
        caption += f"\n🌐 {page_url}"
    caption += _model_line(model_used)
    sent_doc = None
    try:
        sent_doc = await bot.send_document(chat_id, BufferedInputFile(data, filename=filename), caption=caption[:1000])
    except Exception as e:
        log.warning(f"send generated file failed: {e}")
        if not is_html:
            msg_text = "😔 Не удалось отправить файл, попробуй ещё раз."
            try:
                await bot.send_message(chat_id, msg_text)
            except Exception:
                pass
            await relay_publish_text(chat_id, "assistant", msg_text)
            return
    await relay_publish_progress(chat_id, 92, "Готовлю файл для скачивания в приложении…")
    note = f"📄 Файл «{filename}»" + (f" — 🌐 {page_url}" if page_url else "") + _model_line(model_used)
    push_history(chat_id, "user", text)
    push_history(chat_id, "assistant", note)
    DATA["stats"]["files"] = DATA["stats"].get("files", 0) + 1
    DATA.setdefault("last", {})[str(chat_id)] = {"prompt": text, "answer": f"[файл] {filename}"}
    save_data(sync=False)
    sync_data_if_due()
    await relay_publish_file(chat_id, filename, data, caption=f"Готово: {filename}", url=page_url)
    await relay_publish_text(chat_id, "assistant", note)
    msg_ids = []
    if sent_doc is not None:
        msg_ids.append(getattr(sent_doc, "message_id", None))
    if page_url:
        sent_page = None
        try:
            sent_page = await bot.send_message(chat_id, f"🌐 Страница опубликована: {page_url}{_model_line(model_used)}")
        except Exception:
            pass
        if sent_page is not None:
            msg_ids.append(getattr(sent_page, "message_id", None))
        slug = page_url.rstrip("/").rsplit("/", 1)[-1]
        remember_page(page_url, slug, filename, chat_id, msg_ids)
    await relay_publish_progress(chat_id, 100, "Готово!")


async def run_edit_flow(bot, chat_id, origin, instruction, page):
    """Правит ранее опубликованную страницу и публикует по той же ссылке."""
    chat_id = int(chat_id)
    page_url = (page or {}).get("url") or ""
    slug = (page or {}).get("slug") or page_url.rstrip("/").rsplit("/", 1)[-1]
    filename = (page or {}).get("filename") or "index.html"
    await relay_publish_progress(chat_id, 10, "Загружаю текущую страницу…")
    try:
        await bot.send_chat_action(chat_id, ChatAction.UPLOAD_DOCUMENT)
    except Exception:
        pass
    current = await asyncio.to_thread(fetch_published_html, slug)
    if not current:
        msg_text = "⚠️ Не удалось загрузить текущую версию страницы — попробуй чуть позже."
        try:
            await bot.send_message(chat_id, msg_text)
        except Exception:
            pass
        await relay_publish_text(chat_id, "assistant", msg_text)
        return
    await relay_publish_progress(chat_id, 20, "ИИ вносит изменения…")
    stop = asyncio.Event()
    ticker = _spawn_bg(_progress_ticker(chat_id, 20, 72, "ИИ вносит изменения в страницу…", stop))
    new_filename, data, err, model_used = await asyncio.to_thread(edit_html_file_agent, current, instruction)
    stop.set()
    try:
        await ticker
    except Exception:
        pass
    if err or not data:
        msg_text = f"⚠️ {err or 'Не получилось отредактировать страницу.'}"
        try:
            await bot.send_message(chat_id, msg_text)
        except Exception:
            pass
        await relay_publish_text(chat_id, "assistant", msg_text)
        return
    await relay_publish_progress(chat_id, 86, "Публикую обновлённую страницу…")
    new_url = await asyncio.to_thread(publish_html_update, slug, filename, data)
    final_url = new_url or page_url
    caption = f"✏️ Страница обновлена: {filename}\n🌐 {final_url}" + _model_line(model_used)
    sent_doc = None
    try:
        sent_doc = await bot.send_document(chat_id, BufferedInputFile(data, filename=filename), caption=caption[:1000])
    except Exception as e:
        log.warning(f"edit send doc failed: {e}")
    sent_page = None
    try:
        sent_page = await bot.send_message(chat_id, f"🌐 Страница обновлена: {final_url}{_model_line(model_used)}")
    except Exception:
        pass
    msg_ids = []
    if sent_doc is not None:
        msg_ids.append(getattr(sent_doc, "message_id", None))
    if sent_page is not None:
        msg_ids.append(getattr(sent_page, "message_id", None))
    note = f"✏️ Страница «{filename}» обновлена — 🌐 {final_url}" + _model_line(model_used)
    push_history(chat_id, "user", instruction)
    push_history(chat_id, "assistant", note)
    save_data(sync=False)
    sync_data_if_due()
    await relay_publish_file(chat_id, filename, data, caption=f"Обновлено: {filename}", url=final_url)
    await relay_publish_text(chat_id, "assistant", note)
    remember_page(final_url, slug, filename, chat_id, msg_ids)
    await relay_publish_progress(chat_id, 100, "Готово!")


async def start_generation_or_invoice(bot, uid, origin, text, page=None):
    """Если включена бесплатная генерация (тест) — сразу запускает; иначе выставляет счёт GEN_STARS_PRICE ⭐."""
    if _gen_is_free(uid):
        if page:
            _spawn_bg(run_edit_flow(bot, uid, origin, text, page))
        else:
            _spawn_bg(run_create_flow(bot, uid, origin, text))
        return
    await send_generation_invoice(bot, uid, origin, text, page=page)


def looks_like_file_request(text):
    low = (text or "").lower().replace("ё", "е")
    verb = r"\b(создай|сделай|сформируй|сгенерируй|собери|подготовь|оформи|выгрузи|сверстай|напиши|отправь|пришли|скинь|сделать|создать|сформировать|сгенерировать|подготовить|отправить|прислать|сделаем|разработай)\b"
    noun = r"\b(файл\w*|документ\w*|таблиц\w*|презентац\w*|сайт\w*|лендинг\w*|веб-?страниц\w*|html-?страниц\w*|pdf|docx|xlsx|pptx|csv|json|txt|md|html|xml|svg|zip|word|excel|пдф|ворд|эксель|файлом)\b"
    if re.search(verb, low) and re.search(noun, low):
        return True
    # «сделай игру», «создай змейку», «напиши тетрис» и т.п. — тоже создание HTML-файла.
    if re.search(r"\b(сделай|создай|напиши|сверстай|разработай|собери|сделать|создать|написать|сделаем)\b[^\n]{0,60}\b" + GAME_WORDS_RE + r"\b", low):
        return True
    if re.search(r"\b(нужен|нужна|нужно|хочу|можно|давай)\b.{0,40}\b(файл|pdf|docx|xlsx|pptx|csv|excel|word|таблиц\w*|презентац\w*|сайт\w*|лендинг\w*)\b", low):
        return True
    return False


async def ask_and_reply(msg: Message, user_content, history_text, extra_system=None, max_tokens=1500, temperature=0.7):
    chat_id = msg.chat.id
    model = get_pref_model(chat_id)
    await msg.bot.send_chat_action(msg.chat.id, ChatAction.TYPING)
    await relay_publish_progress(chat_id, 15, "Думаю над ответом…")
    stop = asyncio.Event()
    ticker = _spawn_bg(_progress_ticker(chat_id, 15, 80, "Думаю над ответом…", stop))
    msgs = build_messages(chat_id, user_content, extra_system=extra_system)
    text, err = await asyncio.to_thread(chat_completion, msgs, model, max_tokens, temperature)
    stop.set()
    try:
        await ticker
    except Exception:
        pass
    if err:
        await msg.answer(err)
        return
    await relay_publish_progress(chat_id, 90, "Формулирую ответ…")
    push_history(chat_id, "user", history_text)
    push_history(chat_id, "assistant", text)
    DATA["stats"]["messages"] = DATA["stats"].get("messages", 0) + 1
    DATA.setdefault("last", {})[str(chat_id)] = {"prompt": history_text, "answer": text}
    save_data(sync=False)
    sync_data_if_due()
    await send_answer(msg, text)
    await relay_publish_progress(chat_id, 100, "Готово!")


async def ask_fun(msg: Message, prompt: str):
    await ask_and_reply(msg, prompt, prompt, max_tokens=600, temperature=0.9)


@dp.message(Command("start"))
async def cmd_start(msg: Message):
    await msg.answer(
        "👋 Привет! Я — <b>Васёк</b>, твой ИИ-приятель.\n\n"
        "Что я умею:\n"
        "• 💬 болтать на любые темы и отвечать на вопросы;\n"
        "• 💻 писать и объяснять код;\n"
        "• 🖼 смотреть фотографии: опишу, разберу, пошути про них;\n"
        "• 📎 читать документы, таблицы, тексты и презентации;\n"
        "• 📄 создавать файлы (txt, docx, xlsx, pdf, pptx и др.) и присылать их документом — /file <что сделать>;\n"
        "• 🎭 рассказывать анекдоты, стихи, факты — загляни в меню ниже.\n\n"
        "Команды: /help, /model, /file, /reset, /joke, /poem, /fact, /art, /coin, /dice\n"
        "Просто напиши мне что-нибудь!",
        parse_mode="HTML",
        reply_markup=menu_kb,
    )


@dp.message(Command("help"))
async def cmd_help(msg: Message):
    await msg.answer(
        "📖 <b>Мои команды</b>\n"
        "/model — выбрать модель ИИ (для общения — GigaChat)\n"
        "/file &lt;что сделать&gt; — создать файл и прислать документом\n"
        "/reset — забыть историю диалога\n"
        "/joke — анекдот\n"
        "/poem &lt;тема&gt; — стих на тему\n"
        "/fact — интересный факт\n"
        "/art &lt;описание&gt; — нарисую ASCII-артом\n"
        "/quote — мудрая мысль\n"
        "/compliment — комплимент\n"
        "/coin — орёл или решка\n"
        "/dice — бросок кубика\n\n"
        "🎮 <b>Игры, сайты и файлы</b> — через Arena AI (случайная модель):\n"
        f"«сделай 3д игру», «сделай игру змейка», «сделай сайт-визитку для кофейни», «сделай файл …».\n"
        f"Стоимость — {GEN_STARS_PRICE} ⭐ за генерацию (оплата звёздами Telegram прямо в чате). "
        "Обычное общение в GigaChat — бесплатно.\n\n"
        "✏️ <b>Редактирование сайта:</b> ответь на сообщение бота со ссылкой на страницу (или на файл) "
        "и напиши, что изменить: «добавь блок с отзывами», «сделай шапку ярче». Страница обновится по той же ссылке.\n\n"
        "Можно прислать фото или любой документ — я разберусь 📎",
        parse_mode="HTML",
        reply_markup=menu_kb,
    )


@dp.message(Command("file"))
async def cmd_file(msg: Message):
    parts = (msg.text or "").split(maxsplit=1)
    request = parts[1].strip() if len(parts) > 1 else ""
    if not request:
        await msg.answer(
            "📄 Напиши, какой файл сделать, например:\n"
            "<code>/file таблица расходов за месяц в xlsx</code>\n"
            "или просто: «сделай файл со списком покупок».",
            parse_mode="HTML",
        )
        return
    if not rate_ok(msg.from_user.id):
        await msg.answer("⏳ Слишком часто пишу. Подожди минутку!")
        return
    await start_generation_or_invoice(msg.bot, msg.chat.id, "tg", request)


@dp.message(Command("reset"))
async def cmd_reset(msg: Message):
    DATA.setdefault("histories", {})[str(msg.chat.id)] = []
    DATA.setdefault("last", {}).pop(str(msg.chat.id), None)
    save_data()
    await msg.answer("🧹 Память очищена — начинаем разговор с чистого листа!")


@dp.message(Command("model"))
async def cmd_model(msg: Message):
    parts = (msg.text or "").split(maxsplit=1)
    if len(parts) > 1:
        mid = parts[1].strip()
        if mid in GIGA_MODELS:
            DATA.setdefault("prefs", {})[str(msg.chat.id)] = mid
            save_data()
            await msg.answer(f"🧠 Модель выбрана: {MODELS.get(mid, mid)}")
        else:
            await msg.answer("Такой модели нет. Напиши /model, чтобы увидеть доступные модели GigaChat.")
        return
    cur = get_pref_model(msg.chat.id)
    await msg.answer(
        f"🧠 Модель для общения: {MODELS.get(cur, cur)}\nВыбери другую (модели GigaChat):",
        reply_markup=model_kb(),
    )


@dp.callback_query(F.data.startswith("model:"))
async def cb_model(cb: CallbackQuery):
    mid = cb.data.split(":", 1)[1]
    if mid in GIGA_MODELS:
        DATA.setdefault("prefs", {})[str(cb.message.chat.id)] = mid
        save_data()
        await cb.message.edit_text(f"🧠 Модель выбрана: {MODELS.get(mid, mid)}")
    await cb.answer()


@dp.message(Command("joke"))
async def cmd_joke(msg: Message):
    await ask_fun(msg, "Расскажи короткий смешной анекдот (не длиннее 500 символов).")


@dp.message(Command("fact"))
async def cmd_fact(msg: Message):
    await ask_fun(msg, "Расскажи один удивительный научный или исторический факт (до 400 символов).")


@dp.message(Command("quote"))
async def cmd_quote(msg: Message):
    await ask_fun(msg, "Поделись мудрой мыслью или цитатой известного человека и коротко поясни её (до 400 символов).")


@dp.message(Command("compliment"))
async def cmd_compliment(msg: Message):
    name = msg.from_user.first_name or "друг"
    await ask_fun(msg, f"Сделай искренний и тёплый комплимент человеку по имени {name} (до 300 символов).")


@dp.message(Command("poem"))
async def cmd_poem(msg: Message):
    parts = (msg.text or "").split(maxsplit=1)
    theme = parts[1].strip() if len(parts) > 1 else "настроение дня"
    await ask_fun(msg, f"Сочини короткое (4-8 строк) смешное стихотворение на тему: {theme}.")


@dp.message(Command("art"))
async def cmd_art(msg: Message):
    parts = (msg.text or "").split(maxsplit=1)
    what = parts[1].strip() if len(parts) > 1 else "котик"
    await ask_and_reply(
        msg,
        f"Нарисуй ASCII-арт (из символов, в блоке ```) на тему: {what}. Только арт и одна короткая подпись.",
        f"[ascii-art] {what}",
        max_tokens=600,
        temperature=0.9,
    )


@dp.message(Command("coin"))
async def cmd_coin(msg: Message):
    import random
    await msg.answer("🪙 " + random.choice(["Орёл!", "Решка!"]))


@dp.message(Command("dice"))
async def cmd_dice(msg: Message):
    import random
    await msg.answer("🎲 Выпало: " + str(random.randint(1, 6)))


@dp.pre_checkout_query()
async def on_pre_checkout(q: PreCheckoutQuery):
    try:
        await q.answer(ok=True)
    except Exception as e:
        log.warning(f"pre_checkout answer failed: {e}")


@dp.message(F.successful_payment)
async def on_successful_payment(msg: Message):
    sp = msg.successful_payment
    total = int(getattr(sp, "total_amount", 0) or 0)
    uid = msg.from_user.id if msg.from_user else msg.chat.id
    charge_id = str(getattr(sp, "telegram_payment_charge_id", "") or "")
    DATA["stats"]["stars"] = DATA["stats"].get("stars", 0) + total
    payments = DATA.setdefault("stars_payments", [])
    payments.append({
        "uid": int(uid),
        "amount": total,
        "charge_id": charge_id,
        "date": time.time(),
        "username": ((msg.from_user.username if msg.from_user else "") or ""),
    })
    if len(payments) > 200:
        del payments[:-200]
    save_data(sync=False)
    sync_data_if_due()
    log.info(f"successful_payment: uid={uid} total={total} charge={charge_id}")
    # Оплата генерации/правки через Arena (счёт с payload gen:<pid>): запускаем задачу.
    payload_raw = str(getattr(sp, "invoice_payload", "") or "")
    if payload_raw.startswith("gen:"):
        pid = payload_raw[4:]
        await on_generation_paid(msg.bot, uid, pid, total, charge_id)
        return
    # Оплаты владельца (@Fifnid) сразу возвращаем ему же на баланс.
    if uid == OWNER_ID and AUTO_REFUND_OWNER_STARS and charge_id:
        if await refund_owner_stars(msg.bot, uid, charge_id, total, source="instant"):
            return
    # Обычные донаты: уведомляем владельца, звёзды уже автоматически на балансе бота.
    if uid != OWNER_ID and OWNER_ID:
        uname = ("@" + msg.from_user.username) if (msg.from_user and msg.from_user.username) else (
            (msg.from_user.first_name if msg.from_user else "") or "пользователь"
        )
        try:
            await msg.bot.send_message(
                chat_id=OWNER_ID,
                text=f"💰 Пришла поддержка: {total} ⭐ от {uname} (ID {uid}). Звёзды уже на балансе бота.",
            )
        except Exception as e:
            log.warning(f"owner stars notify failed: {e}")
    text = f"⭐ Спасибо за поддержку! Отправлено {total} ⭐ разработчику @Fifnid."
    try:
        await msg.answer(text)
    except Exception as e:
        log.warning(f"stars thanks tg failed: {e}")
    await relay_publish_text(uid, "assistant", text)


@dp.message(F.photo)
async def on_photo(msg: Message):
    if not rate_ok(msg.from_user.id):
        await msg.answer("⏳ Слишком часто пишу. Подожди минутку!")
        return
    await msg.bot.send_chat_action(msg.chat.id, ChatAction.TYPING)
    try:
        f = await msg.bot.get_file(msg.photo[-1].file_id)
        buf = io.BytesIO()
        await msg.bot.download_file(f.file_path, buf)
        data = buf.getvalue()
    except Exception as e:
        log.warning(f"download photo failed: {e}")
        await msg.answer("😔 Не смог загрузить фото, попробуй ещё раз.")
        return
    caption = (msg.caption or "Опиши, что на этой картинке, подробно и с юмором.").strip()
    await relay_publish_text(msg.chat.id, "user", f"[фото] {caption}")
    if len(data) <= INLINE_IMAGE_LIMIT:
        b64 = base64.b64encode(data).decode()
        content = [
            {"type": "text", "text": caption},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]
    else:
        file_id, err = await upload_file("photo.jpg", data)
        if err:
            await msg.answer(err)
            return
        content = [
            {"type": "text", "text": caption},
            {"type": "file", "file": {"file_id": file_id}},
        ]
    ans, err = await asyncio.to_thread(
        chat_completion,
        build_messages(msg.chat.id, content),
        get_pref_model(msg.chat.id),
        1500,
        0.7,
    )
    if err:
        await msg.answer(err)
        return
    DATA["stats"]["photos"] = DATA["stats"].get("photos", 0) + 1
    push_history(msg.chat.id, "user", f"[фото] {caption}")
    push_history(msg.chat.id, "assistant", ans)
    DATA["last"][str(msg.chat.id)] = {"prompt": caption, "answer": ans}
    save_data()
    await send_answer(msg, ans)


@dp.message(F.document)
async def on_document(msg: Message):
    if not rate_ok(msg.from_user.id):
        await msg.answer("⏳ Слишком часто пишу. Подожди минутку!")
        return
    doc = msg.document
    if doc.file_size and doc.file_size > MAX_FILE_BYTES:
        await msg.answer("📦 Файл больше 18 МБ — такой я не смогу переварить.")
        return
    await msg.bot.send_chat_action(msg.chat.id, ChatAction.TYPING)
    try:
        f = await msg.bot.get_file(doc.file_id)
        buf = io.BytesIO()
        await msg.bot.download_file(f.file_path, buf)
        data = buf.getvalue()
    except Exception as e:
        log.warning(f"download document failed: {e}")
        await msg.answer("😔 Не смог скачать файл, попробуй ещё раз.")
        return
    file_id, err = await upload_file(doc.file_name or "document.bin", data)
    if err:
        await msg.answer(err)
        return
    caption = (msg.caption or "Кратко опиши и разбери этот файл.").strip()
    await relay_publish_text(msg.chat.id, "user", f"[файл {doc.file_name or ''}] {caption}")
    content = [
        {"type": "text", "text": caption},
        {"type": "file", "file": {"file_id": file_id}},
    ]
    ans, err = await asyncio.to_thread(
        chat_completion,
        build_messages(msg.chat.id, content),
        get_pref_model(msg.chat.id),
        2000,
        0.5,
    )
    if err:
        await msg.answer(err)
        return
    DATA["stats"]["files"] = DATA["stats"].get("files", 0) + 1
    push_history(msg.chat.id, "user", f"[файл {doc.file_name or ''}] {caption}")
    push_history(msg.chat.id, "assistant", ans)
    DATA["last"][str(msg.chat.id)] = {"prompt": caption, "answer": ans}
    save_data()
    await send_answer(msg, ans)


@dp.message(F.voice | F.audio)
async def on_voice(msg: Message):
    await msg.answer("🎧 Голосовые я пока не понимаю — напиши текстом или пришли файл.")


@dp.message(F.text & ~F.text.startswith("/"))
async def on_text(msg: Message):
    t = (msg.text or "").strip()
    low = t.lower()
    if low in ("🎭 анекдот", "анекдот"):
        await cmd_joke(msg)
        return
    if low in ("📜 стих", "стих"):
        await cmd_poem(msg)
        return
    if low in ("💡 факт", "факт"):
        await cmd_fact(msg)
        return
    if low in ("🧠 модель", "модель"):
        await cmd_model(msg)
        return
    if low in ("🧹 сбросить память", "сбросить память"):
        await cmd_reset(msg)
        return
    if low in ("❓ помощь", "помощь"):
        await cmd_help(msg)
        return
    if not rate_ok(msg.from_user.id):
        await msg.answer("⏳ Слишком часто пишу. Подожди минутку!")
        return
    await relay_publish_text(msg.chat.id, "user", t)
    # Ответ на сообщение бота об опубликованной странице с просьбой «отредактируй/добавь…»
    # → правим именно ту страницу и публикуем по той же ссылке.
    if msg.reply_to_message is not None:
        page = find_page_for_reply(msg.reply_to_message)
        if page and _looks_like_edit_request(t):
            await start_generation_or_invoice(msg.bot, msg.chat.id, "tg", t, page=page)
            return
    if looks_like_file_request(t):
        await start_generation_or_invoice(msg.bot, msg.chat.id, "tg", t)
        return
    await ask_and_reply(msg, t, t)


async def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN не задан")
    bot = Bot(token=BOT_TOKEN)
    try:
        me = await bot.get_me()
        log.info(f"Васёк запущен: @{me.username} (ИИ: {'вкл' if GIGACHAT_API_KEY else 'выкл'})")
    except Exception as e:
        log.warning(f"get_me failed: {e}")
        log.info("Васёк запущен")
    try:
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="Васёк", web_app=WebAppInfo(url=PAGE_URL))
        )
        log.info("Кнопка меню с мини-приложением установлена")
    except Exception as e:
        log.warning(f"set_chat_menu_button failed: {e}")
    if ARENA_API_KEY:
        arena_err = None
        arena_model = None
        try:
            arena_ok = await asyncio.to_thread(setup_arena_models)
            if arena_ok:
                arena_ok, arena_model, arena_err = await asyncio.to_thread(select_working_arena_model)
            else:
                arena_err = "список моделей Arena не получен"
        except Exception as e:
            arena_ok = False
            arena_err = repr(e)
        log.info(f"Arena init: ok={arena_ok}, models={len(ARENA_MODELS)}, default={ARENA_DEFAULT_MODEL or '-'}, model={arena_model or '-'}, err={arena_err}")
        await relay_diag({
            "stage": "arena_init",
            "ok": bool(arena_ok),
            "arena_model": arena_model,
            "count": len(ARENA_MODELS),
            "default": ARENA_DEFAULT_MODEL,
            "models": ARENA_MODELS[:50],
            "err": arena_err,
        })
    for base in RELAY_BASES:
        _spawn_bg(relay_poll_forever(bot, base))
    log.info("Релей синхронизации чата запущен")
    _spawn_bg(refund_pending_owner_stars(bot))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
