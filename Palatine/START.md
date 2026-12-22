# Автообновление Palatine Search

Сайт размещён на Firebase Hosting. GitHub Actions запускает сборщик по расписанию каждые шесть часов, сохраняет историю сигналов и публикует свежий отчёт. Воркер работает независимо от компьютера. Полный сбой источников не заменяет прежнюю опубликованную версию.

## Однократная настройка

1. В корне репозитория должен лежать `.github/workflows/refresh.yml`. В нём настроены периодический и ручной запуски, а папка Firebase проекта указана как `Palatine`.
2. Открой корень репозитория в терминале и выполни `firebase login`, затем `firebase init hosting:github --project palatine-search`. Укажи репозиторий `Foggydk/Palatine-Search-v2`. CLI создаст сервисный аккаунт для публикации и загрузит его ключ в секрет GitHub.
3. В `.github/workflows/refresh.yml` укажи точное имя созданного секрета в поле `firebaseServiceAccount`. Сам ключ в файл не копируй.
4. В GitHub открой Settings → Actions → General → Workflow permissions и разреши запись `GITHUB_TOKEN` в репозиторий. Это нужно для сохранения истории SQLite между запусками.
5. Отправь workflow в основную ветку. После первого запуска проверь `https://palatine-search.web.app`. Расписание запускается каждые шесть часов по UTC.

## Ручной запуск

Можно запустить workflow через GitHub Actions → «Обновление Palatine Search» → Run workflow. Кнопка «Обновить данные» на сайте запускает тот же workflow. Для кнопки нужен fine-grained GitHub token с правами Actions: Read and write для этого репозитория. Токен передаётся только GitHub и хранится в памяти вкладки до перезагрузки.

История лежит в `Palatine/.history/history.sqlite`. Публичный отчёт и CSV лежат в `Palatine/public`.
