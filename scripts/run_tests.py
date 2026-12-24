r"""Uruchamia testy. Nie potrzebują Dockera ani bazy, tylko uzupełnionego ``.env``.

Użycie (z katalogu projektu, Pythonem z .venv):
    .venv\Scripts\python scripts\run_tests.py              # wszystkie testy
    .venv\Scripts\python scripts\run_tests.py -k clamav    # argumenty trafiają do pytest
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    command = [sys.executable, "-m", "pytest", *sys.argv[1:]]
    sys.exit(subprocess.run(command, cwd=ROOT).returncode)


if __name__ == "__main__":
    main()
