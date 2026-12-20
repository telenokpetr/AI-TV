# Локальные IPTV-каналы My, Kids и Relax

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
http://NAS_IP:9982/playlist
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

## 5. Quick Sync и диагностика

Проверьте аппаратное кодирование на NAS:

```bash
docker compose exec controller sh /app/scripts/check_qsv.sh
```

Успешный результат: `QSV encode OK`. При ошибке исправьте проброс `/dev/dri`, GID или драйвер. Не происходит скрытого переключения на CPU.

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

### Проверено у владельца

Аппаратная приёмка пока не выполнялась. На реальном NAS выполните:

```bash
docker compose exec controller sh /app/scripts/check_qsv.sh
python3 scripts/smoke_test.py --base "http://$LAN_IP:8080"
docker stats
```

Проверьте три одновременных QSV-кодирования, нагрузку и температуру, каналы 1/2/3 и current/next на Android TV, LAN-only доступ и пароль администратора. После фактической проверки запишите здесь дату, модель NAS, CPU, версию FFmpeg и использованный плеер. До этого система не считается принятой в производственную эксплуатацию.

## Проверки разработки

```bash
.venv/bin/python -m pytest -q
# Windows: .venv/Scripts/python.exe -m pytest -q
docker compose config -q
docker compose build controller
```

Реальные YouTube/VK, Quick Sync и Android TV проверяются отдельно на вашем NAS с разрешёнными к использованию ссылками. Unit-тесты не заменяют эти аппаратные и сетевые проверки.
