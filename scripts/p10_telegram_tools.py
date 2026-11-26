"""MCP агента обслуживания P-10. Команды выполняются только в контейнере dev."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

DEV = Path.home() / "projects/p10-orv-dev"
DIRS = ("app", "deploy", "docs", "prompts", "scripts", "tests")
FILES = ("README.md", "CHANGELOG.md", ".gitignore", "pyproject.toml", "pytest.ini", "requirements.txt")
IMAGE = "python:3.12-slim-bookworm"
MAX_OUTPUT = 24_000

TOOL = {
    "name": "dev_shell",
    "description": (
        "Выполнить команду bash из /project. Видны только файлы P-10 dev и зависимости Python. "
        "Сети, Git-учётных данных и прода нет. Для тестов используй python -m pytest."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {"command": {"type": "string", "description": "Команда в изолированной копии окружения dev"}},
        "required": ["command"],
        "additionalProperties": False,
    },
}


def shell(command: str, *, writable: bool) -> str:
    name = "p10-tg-dev-" + uuid.uuid4().hex[:12]
    cmd = [
        "docker", "run", "--rm", "--pull=never", "--name", name, "--network=none", "--read-only",
        "--user", f"{os.getuid()}:{os.getgid()}", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--pids-limit=128", "--memory=2g", "--cpus=2", "--tmpfs", "/tmp:rw,size=512m",
        "--workdir=/project", "--env=PYTHONPATH=/p10-deps:/project", "--env=HOME=/tmp",
        "--env=PYTHONDONTWRITEBYTECODE=1", "--env=PYTEST_ADDOPTS=-p no:cacheprovider",
    ]
    for relative in (*DIRS, *FILES, "AGENTS.md"):
        source = DEV / relative
        if source.is_symlink() or not source.exists():
            continue
        readonly = ",readonly" if not writable else ""
        cmd += ["--mount", f"type=bind,src={source},dst=/project/{relative}{readonly}"]
    libraries = DEV / ".venv/lib/python3.12/site-packages"
    cmd += [
        "--mount", f"type=bind,src={libraries},dst=/p10-deps,readonly",
        "--entrypoint", "/bin/bash", IMAGE, "-c", command,
    ]
    with tempfile.TemporaryFile() as output:
        try:
            result = subprocess.run(cmd, stdout=output, stderr=subprocess.STDOUT, timeout=150)
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=10)
            return "Команда остановлена по таймауту."
        output.seek(0)
        content = output.read(MAX_OUTPUT + 1)
    suffix = "\n… вывод ограничен" if len(content) > MAX_OUTPUT else ""
    return f"Код завершения {result.returncode}\n" + content[:MAX_OUTPUT].decode(errors="replace") + suffix


def handle(request: dict) -> dict | None:
    ident = request.get("id")
    if ident is None:
        return None
    method = request.get("method")
    params = request.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion", "2025-11-25"),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "p10dev", "version": "1.0"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [TOOL]}
    elif method == "tools/call":
        command = (params.get("arguments") or {}).get("command")
        valid = params.get("name") == "dev_shell" and isinstance(command, str) and 0 < len(command) <= 12000
        if not valid:
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "Некорректный вызов"}}
        try:
            text = shell(command, writable=os.environ.get("P10_AGENT_WRITE") == "1")
            result = {"content": [{"type": "text", "text": text}]}
        except (OSError, subprocess.SubprocessError) as error:
            result = {"isError": True, "content": [{"type": "text", "text": type(error).__name__}]}
    else:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "Метод недоступен"}}
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def main() -> None:
    for line in sys.stdin:
        try:
            response = handle(json.loads(line))
        except (ValueError, TypeError, AttributeError):
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Некорректный JSON"}}
        if response is not None:
            print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
