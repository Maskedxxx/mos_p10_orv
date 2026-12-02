"""Оригинал ГАРАНТа остаётся в беседе, модели доступны только выбранные абзацы."""
from pathlib import Path
from tempfile import TemporaryDirectory
import fcntl
import shutil
import subprocess
from urllib.request import Request

from app import garant_limits

OFFSET = 10**12


def convert(source: Path, target: Path):
    with TemporaryDirectory(dir=target.parent) as tmp:
        folder = Path(tmp)
        try:
            subprocess.run(["libreoffice", "-env:UserInstallation=" + (folder / "profile").as_uri(),
                            "--headless", "--convert-to", target.suffix[1:], "--outdir", tmp, str(source)],
                           timeout=90, check=True, capture_output=True)
            result = folder / (source.stem + target.suffix)
            if not result.is_file() or not result.stat().st_size:
                raise ValueError("Не удалось преобразовать документ.")
            result.replace(target)
        except subprocess.SubprocessError as exc:
            raise ValueError("Не удалось преобразовать документ.") from exc


def imports(root):
    return [{"n": int(p.stem), "name": f"Акт ГАРАНТа {int(p.stem)-OFFSET}.docx"}
            for p in (root / "docs").glob("*.docx") if p.stem.isdigit() and int(p.stem) > OFFSET]


def prepare(root, topic):
    if type(topic) is not int or not 0 < topic < OFFSET:
        raise ValueError("Нужен номер документа из поиска ГАРАНТа.")
    folder = root / "docs"
    folder.mkdir(exist_ok=True)
    number = OFFSET + topic
    source = folder / f"{number}.rtf"
    target = source.with_suffix(".docx")
    with (folder / ".rtf.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not source.exists():
            token = garant_limits.GARANT_TOKEN_FILE.read_text().strip()
            request = Request(f"https://api.garant.ru/v2/topic/{topic}/download",
                              headers={"Authorization": "Bearer " + token})
            with TemporaryDirectory(dir=folder) as tmp:
                downloaded = Path(tmp) / "source.rtf"
                with garant_limits._opener.open(request, timeout=60) as response, downloaded.open("wb") as out:
                    shutil.copyfileobj(response, out)
                with downloaded.open("rb") as stream:
                    if stream.read(5) != b"{\\rtf":
                        raise ValueError("ГАРАНТ не вернул RTF.")
                downloaded.replace(source)
        if not target.exists():
            convert(source, target)
    return {"document_id": number, "topic": topic}
