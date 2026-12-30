# AI-TV

A self-hosted IPTV application for a home NAS. AI-TV discovers videos, manages downloads and builds continuous 24-hour channels from your media library.

Домашнее IPTV-приложение для NAS. AI-TV подбирает видео, управляет загрузками и формирует непрерывный суточный эфир из медиатеки.

## English

AI-TV combines a FastAPI control panel, yt-dlp downloads, FFmpeg playout with Intel Quick Sync and Tvheadend distribution. The default channels are **My**, **Kids** and **Relax**. Each channel has its own queue and exclusions while downloaded files can be shared across channels.

- Browse personal YouTube recommendations, filter available watch history and prioritize recent uploads. Collect recent videos from selected VK communities.
- Mix series episodes in numeric order with 30-minute YouTube blocks. Preserve episode progress between broadcast days and when regenerating the same date.
- Monitor YouTube, VK and torrent download progress, speed, remaining time and errors in one dashboard.
- Import completed qBittorrent downloads in the **iptv-my-series** category. Stop the torrent, validate videos and copy them into Series, verify checksums, then remove the original video files from the downloads folder. Keep the stopped torrent entry as history.
- Review new RuTracker film, series and TV listings and select titles per channel. Match selected listings to validated library files for broadcast.
- Launch **AI-TV — управление** inside a TerraMaster TOS desktop window with the included registration script. The application opens without a separate browser toolbar.
- Create IPTV clients with one **+** button: sequential logins (`usertv1`, `usertv2`, …), eight-character alphanumeric passwords, ready-to-copy authenticated M3U links, channel selection and access revocation.
- Change the panel administrator login and password on **My account**. Administrator playlists use the current administrator credentials; client accounts remain independent.

Daily preparation runs at **01:00**, with the new program starting at **06:00** in the configured time zone. Completed series imports and manually downloaded videos regenerate the next program from cached media. Changes to the published current program take effect at the next broadcast-day boundary.

### Getting started

Copy `.env.example` to `.env`, set the NAS address, administrator credentials, library location and Intel device group IDs, then run `docker compose up --build -d`. The control panel uses port **8080**, and the Tvheadend HTTP playlist uses **9981**. Follow the detailed deployment instructions below and [Tvheadend setup](docs/tvheadend-setup.md).

For optional torrent imports, create `secrets/qbittorrent.json` containing `username` and `password`, configure `TORRENT_DOWNLOAD_ROOT`, grant the importer access to its category folder and Series, and enable the `torrents` Compose profile. Credentials, cookies and media files are stored locally.

A Netscape-format RuTracker session export can be placed at `data/rutracker-cookies.txt`. Refreshing the listings also verifies the account session and displays its status. Public Atom feeds provide the new-topic listings.

### AI agent and channel dashboard

The local AI agent in [`ai/`](ai/README.md) adds preference profiles, AI scoring and owner feedback in SQLite. The web dashboard has a survey mode for each channel, configurable broadcast shares (default **30% series / 30% movies / 40% YouTube**), a custom prompt with background re-evaluation and public YouTube channel import via URL or `@handle`. A starter channel **«витялохматаяжопа»** (`vitya`) with its own logo is included. The NAS scheduler itself still uses explicit rules and metadata.

See the Russian guide: [Каналы, анкета, промпт и YouTube](docs/channel-dashboard-ru.md).

## Русский

AI-TV объединяет панель FastAPI, загрузки через yt-dlp, вещание FFmpeg с Intel Quick Sync и раздачу каналов через Tvheadend. У каждого канала своя очередь и исключения, а скачанные файлы можно использовать в нескольких каналах.

В приложении есть рекомендации YouTube с учётом доступной истории просмотров, свежие видео пабликов VK, предложения RuTracker, смешанный эфир сериалов и YouTube, а также общий монитор загрузок.

Завершённые торренты категории **iptv-my-series** останавливаются, видео проверяются и переносятся в **Series**. После проверки копии исходные видео удаляются из папки загрузок, а запись раздачи сохраняется. Импортированные серии автоматически попадают в подготовку следующей программы My.

Страница **Клиенты IPTV** создаёт доступ кнопкой **+ Новый клиент**: `usertv1`, `usertv2` и далее, пароль из 8 букв и цифр. Кнопка **Скопировать ссылку** копирует готовый M3U-адрес с логином и паролем; данные доступа также включены в адрес каждого потока. Можно выбрать каналы, отключить клиента, сменить его пароль или удалить доступ. Удалённые номера не используются повторно. Отключение и смена пароля прекращают уже открытый поток не позднее следующей проверки (примерно 5 секунд).

На странице **Мой аккаунт** можно изменить логин и пароль администратора, подтвердив текущий пароль. Новый пароль — от 12 символов. Изменения хранятся в базе и сохраняются после перезапуска, старые значения из `.env` больше не восстанавливают вход. После сохранения войдите заново с новыми данными и обновите администраторский плейлист на телевизоре. Импорт сериалов использует отдельный служебный доступ и продолжает работать.

Клиентские ссылки имеют вид `/iptv/playlist.m3u?username=…&password=…`; ссылка администратора содержит его собственные данные. Пароли клиентов хранятся в локальной базе для повторного копирования ссылок, пароль администратора — только в виде salted scrypt hash. Не публикуйте базу и персональные ссылки. HTTP access log контроллера и TOS-прокси выключен, чтобы URL с паролями не попадали в журнал. Старые `/streams/*` и `/tvheadend/channels.m3u` доступны только служебным адресам: loopback и Docker-подсети `172.16.0.0/12`; при другой конфигурации задайте `IPTV_INTERNAL_STREAM_NETWORKS` (JSON-массив CIDR). Телевизоры должны использовать ссылки из панели.

### ИИ-агент и дашборд каналов

Локальный ИИ-агент в [`ai/`](ai/README.md) добавляет профили предпочтений, оценку контента и обратную связь владельца в SQLite. В веб-дашборде есть анкета для каждого канала, настраиваемые доли контента (по умолчанию **30% сериалы / 30% фильмы / 40% YouTube**), свой промпт с фоновой переоценкой и подключение публичного YouTube-канала по ссылке или `@handle`. В комплект входит стартовый канал **«витялохматаяжопа»** (`vitya`) с логотипом. Сам планировщик эфира на NAS пока использует явные правила и метаданные.

Подробная инструкция: [Каналы, анкета, промпт и YouTube](docs/channel-dashboard-ru.md).

# Настройка AI-TV на русском

Система готовит суточные программы из YouTube, VK Video и локальных фильмов, а затем вещает три канала через FFmpeg и Tvheadend. Панель управления работает на NAS, зрители в домашней сети получают обычный M3U-плейлист.

Добавляйте только контент, который вы вправе скачивать и транслировать. Локальная медиатека подключается read-only; автоочистка кэша и автоматическое удаление файлов выключены.

## Что работает

- `My` — канал 1, `Kids` — канал 2, `Relax` — канал 3.
- Программа каждого канала ровно 24 часа, смена ежедневно в 06:00 по `Europe/Saratov`.
- Подготовка в 01:00: обнаружение ссылок, скачивание через yt-dlp, ffprobe и короткое реальное декодирование каждого нового файла.
- Короткая очередь повторяется, неиспользованные ролики переносятся, последний фрагмент обрезается на границе суток.
- H.264/AAC, MPEG-TS и Intel Quick Sync по умолчанию. Software-кодирование включается только явно для диагностики.
- Watchdog следит за реальным выходом байтов, а не только за PID. Зависший канал перезапускается независимо с позиции по текущему времени.
- XMLTV содержит текущую и последующие передачи и отправляется во внешний сокет Tvheadend.

## 1. Подготовка NAS

Нужны Docker с Compose, Intel CPU с Quick Sync и доступ к `/dev/dri`. Скопируйте проект на NAS и выполните из его корня:

```bash
cp .env.example .env
set -a
. ./.env
set +a
mkdir -p data
mkdir -p "$MEDIA_ROOT/My" "$MEDIA_ROOT/Kids" "$MEDIA_ROOT/Relax"
getent group video
getent group render
```

Отредактируйте `.env`:

- `LAN_IP` — LAN-адрес NAS, например `192.168.1.10`;
- `ADMIN_PASSWORD` — длинный случайный пароль панели;
- `MEDIA_ROOT` — реальный каталог с фильмами;
- `VIDEO_GID` и `RENDER_GID` — числовые GID групп из `getent`;
- `IPTV_ENCODER=qsv` — оставить для производственного запуска.

Каталог `data` должен быть доступен пользователю контейнера с UID 1000 на запись. Локальные фильмы разложите по `$MEDIA_ROOT/My`, `$MEDIA_ROOT/Kids` и `$MEDIA_ROOT/Relax`. Внутри контейнера это `/media/My`, `/media/Kids`, `/media/Relax`.

## 2. Запуск

```bash
docker compose up --build -d
docker compose ps
docker compose logs --tail=100 controller
```

Панель: `http://NAS_IP:8080`. Войдите с `ADMIN_USER` и `ADMIN_PASSWORD` из `.env`. При первом запуске каналы показывают заставку до первой успешной подготовки.

Не публикуйте порты 8080, 9981 и 9982 в интернет и не пробрасывайте их на роутере. Compose привязывает их только к `LAN_IP`; дополнительно ограничьте доступ межсетевым экраном NAS.

## 3. Однократная настройка Tvheadend

Выполните [инструкцию Tvheadend](docs/tvheadend-setup.md): создайте администратора и пользователя просмотра, добавьте IPTV Automatic Network с `http://controller:8000/tvheadend/channels.m3u`, сопоставьте три службы и включите External XMLTV.

Плейлист для Android TV:

```text
http://NAS_IP:9981/playlist
```

Если Tvheadend требует авторизацию, введите учётные данные пользователя просмотра в IPTV-плеере.

## 4. Источники и расписание

В панели выберите канал и добавьте:

- отдельный ролик: `https://www.youtube.com/watch?v=…` или `https://youtu.be/…`;
- плейлист: `https://www.youtube.com/playlist?list=…`;
- канал YouTube: URL канала;
- отдельный ролик VK Video: `https://vk.com/video…`;
- локальную папку: `/media/My`, `/media/Kids` или `/media/Relax`.

Для приватных источников, которые вы вправе использовать, можно задать `IPTV_COOKIE_FILE=/data/cookies.txt` и положить экспортированный cookie-файл в `data/cookies.txt`. Не передавайте этот файл другим людям и не добавляйте его в Git.

Нажмите **«Подготовить программу»** для немедленной подготовки следующих суток. Операция может занять много времени при скачивании. Опубликованный текущий эфир не изменяется при редактировании источников или очереди: изменения попадают в следующую программу.

Кнопки **«Выше»**, **«Ниже»**, **«Исключить»**, переключатели источников и удаление источников также относятся к следующей подготовке. **Старт**, **Стоп** и **Перезапуск** управляют текущим FFmpeg соответствующего канала.

В очереди выберите «Добавить в канал…», чтобы использовать готовый файл на другом канале. Порядок и исключения сохраняются отдельно для каждого канала. Вернуть ролик можно в списке «Исключённые ролики». При подготовке одинаковый URL, найденный в нескольких источниках, использует общий проверенный файл. Старая база обновится при запуске контроллера.

### Рекомендации и свежие публикации

- Источник **YouTube: рекомендации** использует домашнюю ленту и доступную историю просмотров аккаунта. Поместите cookies аккаунта в формате Netscape в `data/cookies.txt` с правами чтения для пользователя контроллера. Из первых 60 рекомендаций контроллер отбирает до 12 непросмотренных роликов: сначала опубликованные за последние 7 дней по оценке YouTube, затем остальные в порядке ленты. При отключённой или очищенной истории доступные данные неполны. Контроллер работает с временной копией файла cookies и не изменяет исходный экспорт. Если YouTube сообщает, что cookies больше не действительны, экспортируйте их заново. Предпросмотр без скачивания: `docker compose exec controller python /app/scripts/youtube_recommendations.py`.
- Для **VK: свежие видео паблика** добавьте адрес сообщества или его раздела видео. Из первых 24 загрузок используются до 12 роликов с датой публикации за последние 7 дней, от новых к старым. При следующей подготовке выпавшие из отбора файлы остаются в кэше. Добавленные вручную файлы и исключения сохраняются по каналам.
- **Новинки RuTracker** обновляются в 00:45 по часовому поясу панели и кнопкой «Обновить». Это свежие публикации в разделах фильмов и сериалов. Нажмите «Отобрать для канала», затем выберите соответствующий проверенный файл из медиатеки и нажмите «Добавить в очередь». Отбор темы сам по себе не запускает загрузку.

## 5. Quick Sync и диагностика

Проверьте аппаратное кодирование на NAS:

```bash
docker compose exec controller sh /app/scripts/check_qsv.sh
```

Успешный результат: `QSV encode OK`. При ошибке исправьте проброс `/dev/dri`, GID или драйвер. Не происходит скрытого переключения на CPU.

На Celeron N5095 (Jasper Lake) low-power QSV не поддерживает режимы ICQ/VBR для `h264_qsv`. Контроллер использует поддерживаемый постоянный квантователь `-q:v 23`; `check_qsv.sh` проверяет именно эту настройку.

Для явной диагностики без QSV установите в `.env`:

```dotenv
IPTV_ENCODER=software
```

Затем выполните `docker compose up -d --build controller`. Это заметно увеличит нагрузку на CPU. Если на диагностической машине нет `/dev/dri`, временно уберите `devices` и `group_add` у controller в локальной копии Compose.

FFmpeg пишет журналы в `data/schedules/logs/my.log`, `kids.log` и `relax.log`. В панели доступны PID, время последнего выхода потока, счётчик байтов, свободное место и события.

## 6. Диск, ошибки и резервное копирование

- Перед подготовкой требуется не менее 5 ГиБ свободного места. При нехватке места старая программа остаётся в эфире.
- Повреждённые скачанные файлы перемещаются в `data/quarantine`; локальные оригиналы не изменяются.
- После трёх неудачных проверок скачанного файла повторные попытки пропускаются. После исправления источника удалите соответствующий `.attempts` в `data/quarantine`, чтобы разрешить новую попытку.
- Автоочистка отключена. Проверяйте `data/cache`, `data/normalized` и `data/quarantine` и удаляйте ненужное вручную, понимая, что скачивание может повториться.
- Для резервной копии остановите Compose и сохраните `data/` и том `tvheadend_config`. Не копируйте SQLite-файл во время активной записи.

## Локальный preview для разработки

Нужны Node.js, Python 3.12 с установленным проектом (`.venv`) и FFmpeg в PATH. Preview запускает настоящее приложение, но использует `data/dev`, `samples/media` и явный software-режим:

```bash
npm run dev -- --host 127.0.0.1 --port 7100
```

Вход по умолчанию: `admin` / `preview-only`. Для другого пароля задайте `IPTV_ADMIN_PASSWORD`. Остановка — `Ctrl+C`; дочерний Python и FFmpeg завершаются вместе с preview.

## Сквозная проверка без внешних загрузок

Генератор создаёт шесть коротких роликов со звуком — по два на канал:

```bash
python3 scripts/generate_samples.py
export MEDIA_ROOT="$PWD/samples/media"
IPTV_ENCODER=software docker compose up --build -d
```

В панели нажмите **«Подготовить программу»**, затем проверьте MPEG-TS и M3U:

```bash
python3 scripts/smoke_test.py --base "http://$LAN_IP:8080"
```

Ожидаются три строки `MPEG-TS sync OK` и `M3U OK`. Для проверки независимого watchdog заморозьте только Kids:

```bash
docker compose exec controller python -c 'import os,signal,pathlib; targets=[]
for entry in pathlib.Path("/proc").iterdir():
    if entry.name.isdigit():
        try: cmd=(entry/"cmdline").read_bytes().decode(errors="ignore")
        except OSError: continue
        if "ffmpeg" in cmd and "kids.ffconcat" in cmd: targets.append(int(entry.name))
assert len(targets)==1,targets
os.kill(targets[0],signal.SIGSTOP)
print("Frozen Kids FFmpeg PID",targets[0])'
```

Через 15 секунд Kids должен быть завершён и перезапущен, а My и Relax должны продолжить отдавать MPEG-TS. После не менее 30 секунд воспроизведения выполните `docker compose restart controller`: канал обязан продолжиться с позиции по wall-clock, а не с первого ролика. Проверьте смену программы на границе 06:00, отображение current/next в Tvheadend и отказ подготовки при нехватке места в одноразовом тестовом томе. После проверки остановите окружение:

```bash
docker compose down
```

Для сетевой проверки отдельно добавьте по одному разрешённому YouTube- и VK-URL, дважды запустите подготовку и убедитесь, что готовые файлы не скачиваются повторно. Текстовый файл, переименованный в `broken.mp4`, должен попасть в журнал ошибок и остаться нетронутым в локальной папке.

### Проверено на NAS

23.12.2026, NAS RE-STORAGE, Intel Celeron N5095 (Jasper Lake), FFmpeg 5.1.9 из образа контроллера:

- `docker compose exec controller sh /app/scripts/check_qsv.sh` → `QSV encode OK`; три канала одновременно кодируются через Quick Sync.
- Tvheadend 4.3: сеть `Local IPTV`, каналы `1 / My`, `2 / Kids`, `3 / Relax`; плейлист `http://NAS_IP:9981/playlist` с логином `viewer` отдаёт три канала.
- По 5 секунд потока каждого канала из Tvheadend получены с корректной синхронизацией MPEG-TS.
- XMLTV: 86 400 тестовых передач импортированы и сопоставлены с тремя каналами. Тестовые ролики, программы и события после проверки удалены из рабочей установки.

Клиент для проверки потоков — `curl`; воспроизведение на Android TV и длительная работа под нагрузкой пока не проверялись. Установка готова к добавлению источников и первой подготовке программы.

## Проверки разработки

```bash
.venv/bin/python -m pytest -q
# Windows: .venv/Scripts/python.exe -m pytest -q
docker compose config -q
docker compose build controller
```

Реальные YouTube/VK, Quick Sync и Android TV проверяются отдельно на вашем NAS с разрешёнными к использованию ссылками. Unit-тесты не заменяют эти аппаратные и сетевые проверки.


### Сериалы и YouTube в My

На NAS серии находятся в `/Volume1/local-iptv-manager/media/Series`, в контейнере — `/media/Series`. В панели My добавлен источник «Сериал: папка с сериями». Складывайте каждый сериал в отдельную папку, сезоны — во вложенные папки, называйте эпизоды `S01E01.mkv`, `S01E02.mkv` и т. д. Папки сериалов идут по имени, номера сезонов и серий сортируются как числа.

Программа чередует одну серию с 30 минутами роликов. Последний ролик блока может быть обрезан и продолжится в следующем блоке того же дня. На границе суток незавершённая серия продолжается со своей позиции, завершённая — сменяется следующей. Повторная подготовка одной даты использует позицию из предыдущих суток. Когда все серии закончились или папка пуста, оставшееся время заполняется роликами. После добавления новых файлов нажмите «Подготовить программу» или дождитесь подготовки в 01:00.

Предложения RuTracker для Relax фильтруются по названиям публикаций: русские мелодрамы, женские передачи и программы о здоровье. Отобранные вручную темы сохраняются. Метки в названии могут быть неполными, поэтому часть подходящих публикаций может отсутствовать.


## Исправления эфира от 24.12.2026

Каждый ролик теперь получает собственный процесс декодирования FFmpeg. Это позволяет последовательно воспроизводить файлы с разными кодеками. Позиция выбирается по времени расписания. Панель проверяет поступление видеопакетов и аудиопакетов отдельно. Проверка процесса доступна по /health, готовность трёх каналов — по /ready. Журналы FFmpeg ротируются по 4 МиБ с двумя резервными файлами.

Персональная ссылка из «Мой аккаунт» использует отдельный секрет просмотра. После обновления скопируйте новую ссылку на телевизор. Старые ссылки с паролем администратора перестают работать. Кнопка «Заменить ссылку» отзывает предыдущий секрет.

Импортёр сначала проверяет доступ WebAPI из доверенной сети qBittorrent. При необходимости использует JSON с учётными данными. Для NAS с Docker в доверенном списке может потребоваться точный адрес Docker-шлюза, который видит qBittorrent. Отказ входа увеличивает интервал повторов, состояние и время следующей проверки доступны в /api/system.

Панель запоминает вход в браузере на год и продлевает срок при использовании. Сессии сохраняются в базе NAS и переживают перезапуск контроллера. Смена данных администратора отзывает ранее сохранённые сессии. После очистки cookies или в другом браузере потребуется войти заново.

Python-зависимости сборки зафиксированы в requirements.lock, базовые образы — по digest. Обновляйте фиксации после проверки тестов и аппаратного кодирования.

[Автоподбор фильмов, сериалов и игровых видео](docs/curation.md)


## AI-агент (экспериментальная ветка `ai`)

Исходники, промежуточный итог и инструкция: [ai/README.md](ai/README.md), [ai/INTERIM-SUMMARY.md](ai/INTERIM-SUMMARY.md), [ai/USER-GUIDE.md](ai/USER-GUIDE.md).
