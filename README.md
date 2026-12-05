# Project_MediaGrid

Система дизайна, официальный знак, локализация и критерии приёмки находятся в [MediaGrid Design System v1.1](design/DESIGN_SYSTEM.md).

Облачный конвейер коротких официальных видео на узбекском и русском. Принимает задачу, тезисы или ссылку, проверяет сценарий, подбирает кадры, озвучивает и монтирует ролик, сохраняет субтитры, обложку, кредиты и отчёты. На тесте используется вымышленное ведомство Demo Agency. [ТЗ](SPEC.md) · [Журнал этапов](docs/progress.md)

## Запуск в облаке

```bash
make setup
make test
pipeline run --brief briefs/demo-01.yaml --mock
pipeline quick --agency "Demo Agency" --task "Как экономить воду" --mock
pipeline run --resume RUN_ID
```

Для работы с провайдерами заполните секреты среды или игнорируемый `.env` по списку в `.env.example` и запустите команду без `--mock`. В демо используются тестовые сценарии и проверенные видео и фотографии из каталога с атрибуцией. Озвучка, монтаж и технический контроль выполняются конвейером. Редакторские оценки Claude появляются только в режиме с подключённым API. Без ключа Pexels работают остальные настроенные стоки. Покрытие видео и фото и причины замены кадров графикой указываются в итоговом аудите.

Рабочий запуск допускает сценарий к поиску кадров, а раскадровку к озвучке только после редакторской проверки. Перед полным рендером Remotion собирает открытие, кадры сцен с титрами и субтитрами и финальную карточку. Проверка оценивает эти кадры. При замечаниях запуск ждёт редакторского решения, а JSON-отчёт и изображения остаются в каталоге запуска. Возобновление проверяет допуск повторно. Явный режим `--mock` и результаты с вердиктом `needs_human` помечаются как черновики.

`--through script_audit` останавливает запуск после подготовки сценария и редакторского аудита. `--lang uz` или `--lang ru` выбирает один язык. Для брифа без YAML используйте `quick`, `--facts facts.txt` и `--url URL`. Поля YAML описаны в [§5.1 ТЗ](SPEC.md#51-brief-loader).

В `config/pipeline.yaml` блок `editing` задаёт вступительный отступ, длину финальной карточки, предел ускорения озвучки и громкость музыки. Для новых запусков со свободной длительностью конвейер сохраняет естественный темп короткой начитки. Монтаж переключает одобренные планы на границах реплик. В редакторский просмотр попадают первые три секунды и кадры после смены плана.

```bash
pipeline batch briefs/queue/
pipeline revise --run RUN_ID --scene 3 --note "Нужен более крупный план"
pipeline revise --run RUN_ID --scene 3 --note "Обновить заголовок" --text "Оставьте чистую воду"
pipeline telegram-sync
```

Папку данных задают по приоритету `--home`, `PIPELINE_HOME`, `storage.home` и корень проекта. `--config` и `--style` дополняют основные YAML-файлы. Сохранённый запуск хранит бриф, настройки и результаты этапов. `progress.json` и `progress.jsonl` показывают ход работы, `cost.json` содержит расходы всех запросов. Пакеты находятся в `output/<id>/v1/<lang>/`, рядом с ними сохраняются версии доработок. Файл `metadata.json` указывает общий расход за запуск и выбранный TTS. Бриф может запросить несколько вариантов через `variants`.

Для облачного Docker выберите проектный образ через `docker compose build` и `docker compose up`. Проверки запускаются через `docker compose run --rm pipeline make test smoke-render SMOKE_DIR=/data/checks`. Если HTTPS-прокси среды требует свой CA, сборка принимает его как секрет `proxy_ca` BuildKit.

## Веб-интерфейс и автоматизация

Для Gradio заполните `WEB_USERNAME` и `WEB_PASSWORD`. Просмотр сценария, повторы, очередь и одобрение используют те же функции, что CLI. [Запуск и приватный Docker Space](web/README.md)

В GitHub Actions workflow **Render short videos** принимает путь к YAML при ручном запуске и ежедневно обрабатывает `briefs/queue/` в 08:23 по Ташкенту. Секреты добавляются через **Settings → Secrets and variables → Actions**. При использовании Telegram команда `telegram-sync` принимает решения и пояснения. Для доступа YouTube Data API может понадобиться проверка приложения Google. Публикация на тестовом этапе выключена.

## Бесплатная озвучка Azure Speech

1. В Azure Portal создайте ресурс **Speech**. Выберите подписку, группу ресурсов, регион и тариф **Free F0**. F0 включает до 500 000 символов нейронной озвучки в месяц. [Создание ресурса](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/get-started-text-to-speech) · [Тарифы Microsoft](https://azure.microsoft.com/en-us/pricing/details/speech/)
2. В разделе **Keys and Endpoint** скопируйте **KEY 1** в секрет `AZURE_SPEECH_KEY`. Код региона ресурса, например `westeurope`, сохраните как `AZURE_SPEECH_REGION`. Задайте оба значения в секретах среды запуска или в локальном игнорируемом `.env`. В GitHub Actions ключ задаётся в Secrets, регион можно задать в Secrets или Variables. Настройки GitHub Actions доступны только его раннерам. Для отдельного облачного рендера задайте настройки также в облачной среде рендера.
3. В Docker SDK уже установлен. Для локального запуска установите `python -m pip install -e '.[azure]'`. Команда `make smoke-voices PROVIDER=azure` проверяет русскую и узбекскую озвучки. В GitHub Actions ту же проверку запускает **Environment smoke checks** с параметром `voice_provider=azure`. Женские голоса Azure по умолчанию — Маша для русского и Мадина для узбекского. Мадина возвращает пословные метки. Для Маши пайплайн выравнивает субтитры по звуку через faster-whisper, если установлена зависимость `.[alignment]` и модель доступна в локальном кэше. При наличии двух настроек новые запуски автоматически пробуют Azure первым. Чтобы требовать именно Azure для отдельного запуска, передайте `--config` с `tts.provider: azure` и `tts.fallback_chain: []`.

Тон Azure можно настроить для конкретного голоса в `tts.azure.prosody`. `rate` меняет темп, `pitch` — высоту, а `style` и `style_degree` управляют стилем и его выраженностью у поддерживающих их голосов. Для Маши задан мягкий `reflective`, для Мадины — небольшая поправка высоты и темпа. [Параметры речи Azure](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-synthesis-markup-voice)

## Источники, качество и лицензии

- Для Pexels и Pixabay сохраняются страница клипа, автор и лицензия. License Guard в тестовом конфиге пишет решения в отчёт. Включите его перед публикацией. [Pexels](https://www.pexels.com/license/) · [Pixabay](https://pixabay.com/service/license-summary/)
- Для Coverr API на бесплатном Demo-тарифе требуется указать Coverr и автора, если он указан. Адаптеры исключают помеченные платные и спонсорские позиции. Музыка ищется через `GET /audios` и загружается при наличии разрешённой ссылки. Для Pixabay Music публичный API не подтверждён. При отсутствии доступного трека используется локальная лицензированная библиотека или оригинальная инструментальная подложка проекта. [Coverr API](https://api.coverr.co/docs/audios/) · [Лицензия Coverr](https://coverr.co/license)
- За Azure в очереди голосов идут Edge TTS, Gemini и Meta MMS. В Docker включаются CPU PyTorch и faster-whisper. MMS разрешён для некоммерческого теста по CC BY-NC 4.0. [Узбекская модель MMS](https://huggingface.co/facebook/mms-tts-uzb-script_cyrillic) · [Русская модель MMS](https://huggingface.co/facebook/mms-tts-rus)
- Автоматический подбор проверяет до 12 кандидатов на каждый тип материала за сцену. Фото рассматриваются после поиска видео. Claude оценивает связь с репликой и качество кадра отдельно. Итоговый аудит требует, чтобы движущееся видео занимало не менее половины основного хронометража. CLIP доступен через дополнительную зависимость `.[vision]`. При отсутствии CLIP предварительный отбор использует метаданные. Claude и стоки используют ключи среды.
- Установлены официальные навыки Remotion для Codex и Claude Code. Материалы тестового прогона маркируются как такие через флаг Remotion `--is-production=false`. Референсы MoneyPrinterTurbo и short-video-maker используются по MIT. [Навыки Remotion](https://github.com/remotion-dev/skills) · [Лицензия Remotion](https://www.remotion.dev/docs/license/pricing) · [MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo) · [short-video-maker](https://github.com/gyoridavid/short-video-maker)
