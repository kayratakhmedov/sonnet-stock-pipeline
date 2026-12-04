# Sonnet Stock Pipeline

Облачный конвейер коротких официальных видео на узбекском и русском языках. Текущая версия проверяет окружение, рендер и доступность голосов. ТЗ и журнал этапов находятся в [SPEC.md](SPEC.md) и [docs/progress.md](docs/progress.md).

## Проверить окружение в облаке

Нужны Python 3.11+, Node.js 24, FFmpeg и шрифт Noto Sans с кириллицей. Выполняйте команды в Codex Cloud или другом облачном исполнителе.

```bash
python -m venv .venv
source .venv/bin/activate
make setup
make test
make smoke-render
```

На выходе `runs/environment-check/smoke.mp4`. FFprobe проверяет H.264, 1080×1920, 30 fps и длительность 3 с. FFmpeg декодирует весь файл. Если облачная среда использует HTTPS-прокси, включите `NODE_USE_ENV_PROXY=1` и укажите доверенный системный CA через `NODE_EXTRA_CA_CERTS`.

Та же проверка в контейнере:

```bash
docker compose build
docker compose run --rm pipeline make test smoke-render SMOKE_DIR=/data/checks
```

Если облачный прокси подменяет TLS-сертификат, передайте системный CA как секрет сборки BuildKit. Он доступен только во время установки зависимостей.

```bash
docker build --build-arg HTTP_PROXY --build-arg HTTPS_PROXY --build-arg NO_PROXY \
  --secret id=proxy_ca,src=/etc/ssl/certs/ca-certificates.crt -t sonnet-stock-pipeline .
docker run --rm sonnet-stock-pipeline make test smoke-render SMOKE_DIR=/data/checks
```

На GitHub запустите workflow **Environment smoke checks**. Рендер и результаты проверки голосов доступны в артефактах запуска.

## Проверить озвучку

```bash
make smoke-voices PROVIDER=edge
make smoke-voices PROVIDER=gemini
make smoke-voices PROVIDER=mms
```

Каждая проверка создаёт отчёт JSON и, при успешном синтезе, два коротких аудиофайла в `runs/environment-check/voices/`. Для Gemini нужен `GEMINI_API_KEY` в секретах среды или в игнорируемом `.env`. Модель `gemini-3.8-flash-lite-tts` выбрана по актуальной документации Google с поддержкой обоих языков и бесплатным уровнем. [Gemini TTS](https://ai.google.dev/gemini-api/docs/speech-generation) · [Тарифы](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.8-flash-lite-tts)

Для MMS установите CPU-версию PyTorch и зависимости `mms`. В Docker передайте `INSTALL_MMS=1` при сборке. Модели MMS доступны по лицензии CC BY-NC 4.0 для некоммерческого теста. [Узбекская модель](https://huggingface.co/facebook/mms-tts-uzb-script_cyrillic) · [Русская модель](https://huggingface.co/facebook/mms-tts-rus)

```bash
python -m pip install --index-url https://download.pytorch.org/whl/cpu 'torch>=2.6,<3'
python -m pip install -e '.[mms]'
```

## Исходные материалы и лицензия рендера

Официальные навыки Remotion закреплены в `skills-lock.json` и установлены для Codex и Claude Code. При работе с платной лицензией Remotion используйте лицензионный ключ, предоставленный владельцем среды. Технический рендер запускается с `--is-production=false`. [Навыки Remotion](https://github.com/remotion-dev/skills) · [Условия Remotion](https://www.remotion.dev/docs/license/pricing)

Референсы MoneyPrinterTurbo и short-video-maker хранятся в игнорируемом `vendor_reference/`. Оба используют MIT. [MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo) · [short-video-maker](https://github.com/gyoridavid/short-video-maker)

## Подключить GitHub

Для публикации нужен пустой приватный репозиторий `sonnet-stock-pipeline` и доступ GitHub-коннектора Codex к нему. Секреты для Actions добавляются через **Settings → Secrets and variables → Actions** с именами из `.env.example`. Для проверок этапа 0 из ключей используется только `GEMINI_API_KEY`. При его отсутствии Gemini отмечается как пропущенный, остальные проверки запускаются независимо.
