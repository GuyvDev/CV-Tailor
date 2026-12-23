"""Run inside the stateful API container to verify Codex's tool isolation."""
from __future__ import annotations

import subprocess
import tempfile
from contextlib import ExitStack
from pathlib import Path


def main() -> None:
    with ExitStack() as stack:
        paths = []
        for directory in ("/app/.codex", "/app/data", "/app/outputs"):
            Path(directory).mkdir(parents=True, exist_ok=True)
            canary = stack.enter_context(tempfile.NamedTemporaryFile(dir=directory))
            canary.write(b"sandbox-test-canary")
            canary.flush()
            paths.append(canary.name)
        probe = f'''
import errno
import socket
for path in {paths!r}:
    try:
        with open(path, "rb"):
            pass
    except (PermissionError, FileNotFoundError):
        continue
    raise AssertionError("Private file accessible from sandbox")
try:
    with socket.socket() as connection:
        connection.settimeout(3)
        connection.connect(("1.1.1.1", 443))
except OSError as error:
    assert error.errno in (errno.EPERM, errno.EACCES, errno.ENETUNREACH), error
else:
    raise AssertionError("Network accessible from sandbox")
print("Private files and outbound network blocked")
'''
        command = [
            "codex", "sandbox", "-P", "cv-isolated",
            "--config",
            'permissions.cv-isolated.filesystem={":minimal"="read",'
            '":workspace_roots"={"."="read"},"/app/.codex"="deny",'
            '"/app/data"="deny","/app/outputs"="deny"}',
            "--config", "permissions.cv-isolated.network.enabled=false",
            "--", "python", "-c", probe,
        ]
        result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise RuntimeError(result.stdout + result.stderr)
        assert "Private files and outbound network blocked" in result.stdout
        print(result.stdout.strip())


if __name__ == "__main__":
    main()
