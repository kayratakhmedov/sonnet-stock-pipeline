# Sonnet Stock Pipeline

Облачный конвейер коротких официальных видео на узбекском и русском языках. Текущая версия проверяет окружение и подготавливает брифы с возобновлением запуска. ТЗ и журнал этапов находятся в [SPEC.md](SPEC.md) и [docs/progress.md](docs/progress.md).

## Подготовить бриф в облаке

```bash
pipeline quick --agency "Demo Agency" --task "Как экономить воду"
pipeline run --brief briefs/queue/brief.yaml
pipeline run --resume RUN_ID
```

После установки проекта команда `pipeline` также доступна как `python -m pipeline.cli`. Бриф принимает задачу, текст фактов и HTTP(S)-ссылку. Другие поля и примеры YAML есть в [§5.1 ТЗ](SPEC.md#51-brief-loader). По умолчанию запуск включает узбекский и русский. Флаг `--lang uz` или `--lang ru` выбирает один язык. В `quick` файл фактов передаётся через `--facts facts.txt`, ссылка через `--url`.

Перейдите к нужному каталогу данных через `--home` или `PIPELINE_HOME`. Приоритет каталога данных идёт от флага к переменной окружения, затем к `storage.home` в YAML и корню репозитория. Флаги `--config` и `--style` дополняют основные YAML-файлы из `config/`. Конфиг, бриф и выбранные языки сохраняются в `runs/<id>/run.json`. Повтор с `--resume` использует эти настройки и завершённые этапы. Для другого брифа, языка или конфигурации создайте новый запуск.

`progress.json` содержит последнее событие, `progress.jsonl` хранит двуязычный журнал, `cost.json` хранит расходы API в долларах. Итог команды в stdout содержит идентификатор, языки, готовые и восстановленные шаги и стоимость. Сообщения о ходе работы идут в stderr.

На этапе 1 выполняется подготовка брифа. Ссылка сохраняется для загрузки источника на этапе сценария. Вызовы Claude и производство ролика добавляются по следующим этапам ТЗ.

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
