# Новые квартиры в аренду: Минск, Kufar + Realt.by → Telegram

Каждые 5 минут проверяет долгосрочную аренду квартир в Минске до 1205 BYN на Kufar и Realt.by и присылает в Telegram новые объявления: цену, адрес, комнаты, площадь, метро и ссылку.

- Работает бесплатно на GitHub Actions. Каждые 5 минут его запускает cron-job.org.
- Уже отправленные объявления запоминаются в `seen.json`, поэтому дублей нет.
- Если сайт не отвечает дольше 30 минут, в Telegram придёт предупреждение.

## Настройка

### 1. Telegram-бот
1. В Telegram откройте **@BotFather** → `/newbot` → придумайте имя → получите **токен** вида `123456:ABC...`.
2. Откройте своего бота и нажмите **Start** (или напишите ему что угодно).
3. Скопируйте `.env.example` в `.env` и вставьте токен в `TELEGRAM_BOT_TOKEN=`.
4. Узнайте свой chat id:
   ```
   python monitor.py --get-chat-id
   ```
   Вставьте выведенное число в `TELEGRAM_CHAT_ID=` в `.env`.
5. Проверка: `python monitor.py`. В Telegram должно прийти «👋 Слежу за арендой…».

### 2. GitHub
1. Создайте **публичный** репозиторий. В публичных минуты Actions бесплатные и без лимита.
2. Загрузите туда этот проект. Файл `.env` не загрузится, он в `.gitignore`.
3. **Settings → Secrets and variables → Actions → New repository secret**, создайте два секрета:
   - `TELEGRAM_BOT_TOKEN`: токен бота;
   - `TELEGRAM_CHAT_ID`: ваш chat id.
4. **Actions → Check listings → Run workflow**. Через ~30 секунд откройте запуск и проверьте лог: должно быть `[Kufar] ...` и `[Realt.by] ...` без `failed`.

### 3. Запуск каждые 5 минут (cron-job.org)
Встроенное расписание GitHub часто опаздывает на 10–60 минут, поэтому проверку запускает внешний сервис.

1. Токен GitHub: **github.com → Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**.
   - Repository access: **Only select repositories** → этот репозиторий.
   - Permissions → **Actions: Read and write**. Больше ничего не нужно.
   - Срок действия: максимальный. Поставьте себе напоминание продлить токен.
2. На **cron-job.org** зарегистрируйтесь → **Create cronjob**:
   - URL: `https://api.github.com/repos/ВАШ_ЛОГИН/ИМЯ_РЕПО/actions/workflows/check.yml/dispatches`
   - Расписание: каждые 5 минут.
   - Вкладка **Advanced**:
     - Request method: **POST**
     - Headers:
       - `Accept: application/vnd.github+json`
       - `Authorization: Bearer ТОКЕН_ИЗ_ШАГА_1`
       - `X-GitHub-Api-Version: 2022-11-28`
     - Request body: `{"ref":"main"}`
3. Нажмите **Test run**. Ответ **204** означает, что всё работает.

## Как поменять цену
**Settings → Secrets and variables → Actions → Variables → New repository variable**: `MAX_PRICE_BYN` = новая цена. Для локального запуска поменяйте значение в `.env`.

## Если что-то сломалось
- **В Telegram пришло «⚠️ … не получается загрузить»**: сайт недоступен или заблокировал серверы GitHub. Ошибка видна в логе Actions.
- **Ничего не приходит**: проверьте, что на cron-job.org запуски возвращают 204, а в **Actions** появляются новые запуски.
- **Начать с нуля** (заново запомнить текущие объявления): удалите `seen.json` из репозитория.
