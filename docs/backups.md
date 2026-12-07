---
title: "Резервные копии PostgreSQL"
description: "Зашифрованные дампы production PostgreSQL на Яндекс Диске."
search:
  exclude: true
---

# Резервные копии PostgreSQL на Яндекс Диске

Ежедневный таймер в 10:30 по Томску с разбросом до 15 минут создаёт дамп через
`docker compose exec db`, проверяет его через `pg_restore --list`, сжимает через
`zstd -12` и помещает части по 256 КиБ в `BACKUP_DIR/parts-queue`. Загрузчик
передаёт до восьми частей одновременно. Размер новых частей задаётся через
`BACKUP_PART_BYTES` (от 65536 до 2097152 байт). Таймер загрузчика срабатывает каждые
пять минут. Текущая загрузка работает до 30 минут. Пока она идёт, таймер пропускает
запуски. Следующая попытка продолжает с отсутствующих или неполных частей. Готовый комплект
находится в `RCLONE_PATH/parts-v1/<идентификатор UTC>` и содержит `manifest.json`.
Локальный комплект освобождается после подтверждения манифеста. Ротация удаляет
опубликованные комплекты старше `RETENTION_DAYS` по времени создания дампа.

## Установка

На сервере нужен `zstd`. В root-конфигурации rclone нужен зашифрованный remote `yadisk_crypt` поверх
WebDAV remote `yadisk` с адресом `https://webdav.yandex.ru` и паролем приложения
Яндекс Диска. Параметры production задаются в `/etc/putevka-backup.env`.
Укажи `BACKUP_QUEUE_MAX_BYTES` с учётом свободного места на разделе
`BACKUP_DIR`. Резерв на время создания — примерно два размера очередного дампа.
При исчерпании лимита очередь сохраняется, а создание новой копии завершится
ошибкой.

Запусти **Actions → Configure Production Backups → Run workflow**. Workflow
устанавливает скрипт и таймеры из выбранной ветки. Для уже установленной системы добавь лимит в существующий
файл окружения перед запуском workflow. Для ручной установки из корня репозитория:

```bash
sudo install -m 0750 scripts/postgres-backup-parts.py /usr/local/sbin/putevka-postgres-backup-parts
sudo install -m 0644 deploy/backups/putevka-postgres-backup*.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now putevka-postgres-backup.timer putevka-postgres-backup-upload.timer
sudo systemctl restart putevka-postgres-backup.timer putevka-postgres-backup-upload.timer
```

Для ручного запуска последовательно запусти
`putevka-postgres-backup-capture.service` и `putevka-postgres-backup.service`.
Журналы доступны через `journalctl -u` с именем соответствующего сервиса.

## Проверка и восстановление

Под root загрузи настройки и укажи идентификатор каталога и новый выходной файл
в существующем каталоге. Команда проверяет SHA-256 каждой части и полного дампа,
затем запускает `pg_restore --list`. Существующий выходной файл защищён от перезаписи.

```bash
set -a
. /etc/putevka-backup.env
set +a
/usr/local/sbin/putevka-postgres-backup-parts restore 2026-12-01T14-41-20Z /var/tmp/putevka-test.dump
```

Копии прежнего формата лежат непосредственно в `RCLONE_PATH`. Для них скачай
пару `.dump` и `.sha256`, сравни SHA-256 и запусти `pg_restore --list`.
