"""Подготовить статические файлы Hosting после сканирования."""
import html
import json
import os
import shutil
from pathlib import Path
import tempfile
import monitor
import history

root = Path(__file__).resolve().parent
repo = html.escape(os.environ["GITHUB_REPOSITORY"], quote=True)
branch = html.escape(os.environ["GITHUB_REF_NAME"], quote=True)
state = root / ".history" / "history.sqlite"
ledger = Path(os.environ["PALATINE_HISTORY"]) if "PALATINE_HISTORY" in os.environ else None
state.parent.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory() as temp:
    folder = Path(temp)
    if ledger:
        history.restore(ledger, folder/"history.sqlite")
    elif state.exists():
        shutil.copyfile(state, folder/"history.sqlite")
    candidates = []
    stats = monitor.scan(folder, candidates)
    if all("Сбор прерван" in row[4] and row[2] == 0 for row in stats):
        raise SystemExit("Все источники недоступны. Прежний отчёт сохранён.")
    page = (folder/"report.html").read_text(encoding="utf-8")
    page = page.replace("<body>", f'<body data-repo="{repo}" data-branch="{branch}">')
    page = page.replace('<a class="export"', '<div class="actions"><button id="refresh" class="export">Обновить данные</button><a class="export"')
    page = page.replace("</nav>", '</div></nav><p class="feedback" role="status" id="feedback"></p>')
    page = page.replace("</body>", (root/"refresh-ui.html").read_text(encoding="utf-8")+"</body>")
    (root/"public/index.html").write_text(page, encoding="utf-8")
    shutil.copyfile(folder/"signals.csv", root/"public/signals.csv")
    if ledger:
        history.save(folder/"history.sqlite", ledger)
        if os.getenv("CANDIDATES"):
            Path(os.environ["CANDIDATES"]).write_text(json.dumps(candidates), encoding="utf-8")
    else:
        shutil.copyfile(folder/"history.sqlite", state)
