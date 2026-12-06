# pptx2png

> Russian version: [README.RU.md](README.RU.md). Keep both READMEs aligned when
> the project documentation changes.

The repository is organized as a shared core plus two runtimes:

- `core/` — reusable PPTX conversion, notes parsing, and Yandex Disk code.
- `bot/` — Telegram bot.
- `obs_local/` — local interactive workflow that prepares PNG slides for OBS.

## Setup

From the repository root:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ./core
python -m pip install -r bot/requirements.txt
```

For only the OBS workflow, install the core and local requirements:

```bash
python -m pip install -e ./core
python -m pip install -r obs_local/requirements.txt
```

## Run

```bash
python -m bot
python -m obs_local
```

The bot can also be started and managed with `./manage.sh start`,
`./manage.sh stop`, and `./manage.sh status`. The `run_obs_local.py` root
launcher remains available for compatibility.

## Configuration

Non-secret options live in `bot/settings.ini` and `obs_local/settings.ini`.
Create `bot/config.ini` and/or `obs_local/config.ini` for credentials. Both
applications also accept the legacy root-level `config.ini` during the
configuration transition. Do not commit credentials.

To route Telegram Bot API calls and Telegram file downloads through a proxy,
add these settings to the existing `[Telegram]` section of the bot's `config.ini`:

```ini
TELEGRAM_PROXY_MODE=proxy
TELEGRAM_PROXY_URL=http://127.0.0.1:7897
```

Install the updated `bot/requirements.txt` in the bot's Python environment and
restart the bot. The default mode is `direct`. Proxy mode also accepts
`socks4://` and `socks5://` URLs. Yandex Disk uses its own HTTP session.

## Documentation

- [Project architecture](ARCHITECTURE.md)
- [Telegram bot user guide and interaction flows](BOT_USER_FLOWS.md) (Russian)
- [Local OBS workflow](obs_local/README.md)
- [Local OBS workflow in Russian](obs_local/README.RU.md)
- [Development roadmap](promt.md) (Russian)
