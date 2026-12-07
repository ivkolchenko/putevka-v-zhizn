# Логи production

Django и воркеры пишут однострочные JSON-записи. Заголовок `X-Request-ID` содержит идентификатор из записи `http_request`. Воркер пишет `task_finished` с идентификатором задачи, типом и результатом. `report_error` означает сбой передачи результата в Django. После такого сбоя состояние задачи определяется очередью и сроком аренды.

## Архив

Перед выкладкой установи выделенный журнал на обоих хостах из репозитория `putevka-observability` командой `sudo bash logging/install.sh`. Установщик проверяет доставку записи в namespace `putevka`. Архив приложения ротируется по возрасту и размеру, старые текстовые файлы остаются на месте.

```bash
sudo journalctl --namespace=putevka -t putevka-web -o cat --since today
sudo journalctl --namespace=putevka -t putevka-ai-worker -o cat -f
sudo journalctl --namespace=putevka -t putevka-telegram-service -o cat -f
sudo journalctl --namespace=putevka --disk-usage
sudo systemctl status putevka-log-retention.timer
```

Для поиска обращения передай UUID из заголовка ответа.

```bash
sudo journalctl --namespace=putevka -t putevka-web -o cat --since today |
  jq -c --arg id "$request_id" 'select(.request_id == $id)'
```

## Dozzle

Текущие логи доступны на каждом хосте по SSH-туннелю. Подставь SSH-адреса из действующего инвентаря и порты Dozzle, если они переопределены.

```bash
ssh -N -L 18080:127.0.0.1:8080 "$production_ssh"
ssh -N -L 18081:127.0.0.1:8081 "$workers_ssh"
```

Открой `http://127.0.0.1:18080` для Django или `http://127.0.0.1:18081` для воркеров. Dozzle на хосте воркеров читает оба сервиса с одного Docker Engine.

## Выкладка и откат

В production используется `docker-compose.production.yml` совместно с `docker-compose.yml`. Перед выкладкой проверь сокет `/run/systemd/journal.putevka/dev-log` и активность `putevka-log-retention.timer`. Для воркеров на их хосте используй существующие каталоги, проекты Compose и env-файлы. Добавь соответствующий production overlay после основного файла и пересоздавай по одному сервису.

```bash
docker compose --env-file .env.ai.local -f docker-compose.ai.yml -f docker-compose.ai.production.yml up -d --build --no-deps ai-worker
docker compose --env-file .env.telegram.local -f docker-compose.telegram.yml -f docker-compose.telegram.production.yml up -d --build --no-deps telegram-service
```

После каждого пересоздания проверь новые записи в `docker logs` и `journalctl` и убедись, что опрос очереди снова проходит. Для Django проверь `/healthz`, `/metrics` и заголовок `X-Request-ID`. Перед пересозданием сохрани идентификатор предыдущего образа и конфигурацию Compose. При сбое восстанови предыдущую версию затронутого сервиса с его прежними Compose-файлами. Выделенный журнал сохранится.
