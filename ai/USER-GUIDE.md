# AI-TV AI-агент — инструкция для владельца

## Где что лежит

- Рабочая копия агента: `C:\Users\Admin\Downloads\ai-tv-agent`
- Репозиторий программы: `C:\Users\Admin\Downloads\AI-TV`, ветка `ai`,
  каталог агента — `ai/`
- Локальная база: `ai-tv-agent\data\agent.db`
- Постеры, превью и описания панели: `ai-tv-agent\data\panel-assets\`
- Сводка этапа: [INTERIM-SUMMARY.md](INTERIM-SUMMARY.md)
- Данные для следующего обучения: `datasets/rated-candidates-2026-12-26.jsonl`

## 1. Открыть панель

Панель уже запущена, если процесс не останавливался:

**http://127.0.0.1:8765/**

Окно открывается только на этом ПК (localhost), из интернета недоступно.

Если браузер закрыт — просто откройте ссылку. Если сервер остановлен,
запустите из PowerShell:

```powershell
cd C:\Users\Admin\Downloads\ai-tv-agent
.\ai-tv-agent.cmd panel
```

Команда сама откроет браузер. Если порт 8765 занят:

```powershell
.\ai-tv-agent.cmd panel --port 8766 --no-open
```

и откройте `http://127.0.0.1:8766/`.

Проверить, что сервер жив:

```powershell
Invoke-RestMethod http://127.0.0.1:8765/health
```

## 2. Как пользоваться панелью

1. Сверху выберите вкладку **My**, **Kids** или **Relax**.
2. В карточке смотрите постер/превью, название, год, жанры, описание и
   блок «оценка ИИ» с объяснением.
3. Внизу карточки нажмите:
   - **👍 Нравится** — сохраняется `like`;
   - **😐 Нейтрально** — сохраняется `skip`;
   - **👎 Нет** — сохраняется `dislike`.
4. Оценка сохраняется сразу. Если нажать другую кнопку в той же карточке,
   оценка изменится. Ссылка **«Сбросить»** убирает оценку.
5. Переключатель «Все / Нравится / Нейтрально / Не нравится / Без оценки»
   фильтрует карточки. Поиск ищет по названию, описанию и причинам ИИ.
6. У длинных описаний есть кнопка **«Показать полностью»**.

Оценка владельца не меняет оценку ИИ. Это два отдельных слоя: ИИ пишет
`score` 0–100, вы пишете `like / skip / dislike`. Оба хранятся в SQLite.

Текущее состояние после вашей разметки:

| Канал | Нравится | Нейтрально | Не нравится | Всего |
| --- | ---: | ---: | ---: | ---: |
| My | 14 | 3 | 2 | 19 |
| Kids | 72 | 0 | 1 | 73 |
| Relax | 14 | 1 | 1 | 16 |

## 3. Обычные команды агента

Все команды выполняются из `C:\Users\Admin\Downloads\ai-tv-agent`:

```powershell
.\ai-tv-agent.cmd report --channel my --top 20
.\ai-tv-agent.cmd report --channel kids --top 20
.\ai-tv-agent.cmd report --channel relax --top 20
```

Показать одну карточку и ваши оценки:

```powershell
.\ai-tv-agent.cmd show tmdb:movie:872585 --channel my
```

Если нужно добавить оценку из терминала (обычно проще через панель):

```powershell
.\ai-tv-agent.cmd feedback tmdb:movie:872585 like --channel my --note "нравится"
```

Если Ollama не запущена, новая оценка кандидатов не пойдёт. Проверить
процесс:

```powershell
Get-Process ollama -ErrorAction SilentlyContinue
```

Запустить локальную Ollama при необходимости:

```powershell
Start-Process 'C:\deckpanel\ollama\ollama.exe' -ArgumentList 'serve' -WindowStyle Hidden
```

Новая оценка кандидатов (может идти долго — `qwen3:8b` считает локально):

```powershell
.\ai-tv-agent.cmd evaluate --channel my
.\ai-tv-agent.cmd evaluate --channel kids
```

Обычно уже оценённые карточки не пересчитываются. Принудительно:
`--force`; ограничить число новых: `--limit 10`.

## 4. Проверка и обслуживание панели

Обновить постеры, превью и описания из интернета:

```powershell
.\ai-tv-agent.cmd panel --refresh-assets --no-open
```

Посмотреть ошибки сервера:

```powershell
Get-Content .\logs\panel.err.log -Tail 40
Get-Content .\logs\panel.out.log -Tail 20
```

Если панель зависла, остановить её процесс из файла PID:

```powershell
$panelPid = Get-Content .\data\panel.pid
Stop-Process -Id $panelPid
```

и снова `.\ai-tv-agent.cmd panel`.

## 5. Проверить проект и тесты

```powershell
cd C:\Users\Admin\Downloads\ai-tv-agent
.\.venv\Scripts\python.exe -m pytest -q
```

Ожидаемо: **49 passed**.

Запустить копию из репозитория на другом ПК (необязательно):

```powershell
cd C:\Users\Admin\Downloads\AI-TV\ai
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

Заполните `.env`, затем:

```powershell
.\.venv\Scripts\python.exe -m ai_tv_agent panel
```

## 6. Git: ветка с AI

В основном репозитории:

```powershell
cd C:\Users\Admin\Downloads\AI-TV
git switch ai
git status --short --branch
git log --oneline -3
```

Ветка `ai` создана от актуального `origin/main` и отправлена в
`origin/ai`. Код агента лежит в `ai/`; основной код AI-TV не менялся.
После изменений в будущем:

```powershell
git switch ai
git pull origin ai
```

## 7. Чего не делать

- Не добавлять в git `.env`, `data/`, `logs/`, базу `*.db` и cookie.
  В ветке нет паролей, API-ключей, cookie и сырой истории просмотров.
- Не публиковать локальную панель в интернет: она слушает `127.0.0.1`.
- Не запускать скачивание и не менять очередь AI-TV без вашего решения:
  текущий этап — только метаданные, оценка и обратная связь.

## 8. Что дальше

1. **RAG по оценкам**: использовать liked/disliked примеры при оценке
   новых кандидатов. Пока оценки в базе есть, но prompt их не использует.
2. **Ранкер**: после накопления большего числа минусов и плюсов обучить
   лёгкую модель, оставив `qwen3:8b` для сложных случаев.
3. **Интеграция с AI-TV**: подключить отбор к очередям NAS и включить
   квоты My (60% роликов, 10–20% новостей, 1–3 фильма/сериала в день).
4. **Источники**: добавить VK/новостные источники и полный архив
   «Барбоскиных» при необходимости.
