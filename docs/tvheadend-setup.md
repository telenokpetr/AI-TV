# Однократная настройка Tvheadend

Эти действия выполняются один раз после запуска Docker Compose. Порты 9981 и 9982 должны быть доступны только в домашней сети.

1. Откройте `http://NAS_IP:9981`, завершите мастер первого запуска и создайте администратора и отдельного пользователя для просмотра потоков.
2. Откройте **Configuration → DVB Inputs → Networks** и добавьте **IPTV Automatic Network**. Укажите URL `http://controller:8000/tvheadend/channels.m3u` и включите сканирование сети.
3. Когда появятся три службы, откройте **Configuration → DVB Inputs → Services → Map Services → Map All** и выполните сопоставление. Проверьте имена и номера: `1 / My`, `2 / Kids`, `3 / Relax`.
4. Откройте **Configuration → Channel / EPG → EPG Grabber Modules** и включите **External XMLTV**. Сокет Tvheadend — `/var/lib/tvheadend/epggrab/xmltv.sock`; общий том делает его доступным контроллеру как `/tvh/epggrab/xmltv.sock`.
5. Если программа передач не сопоставилась автоматически, свяжите XMLTV ID `my`, `kids` и `relax` с одноимёнными каналами Tvheadend.
6. В IPTV-плеере Android TV откройте `http://NAS_IP:9982/playlist` и проверьте все три канала. Если плеер запрашивает авторизацию, используйте созданного пользователя для просмотра.

Внутренние потоки контроллера — `http://controller:8000/streams/my`, `/streams/kids` и `/streams/relax`. Они предназначены для Tvheadend; клиенты сети используют итоговый плейлист Tvheadend на порту 9982.
