"""Print the requirements Home Assistant needs before its UI can list the services.

To validate the services' `supported_features`, Home Assistant imports a set of
base components (conversation, assist_satellite, camera...) the moment the UI
asks for the services. Their Python requirements are only installed when they
are set up, so on a fresh install the UI stays stuck on a ModuleNotFoundError
(hassil, pymicro_vad...). The start script installs them first, with those
of the domains given as arguments (set up at the first start, before Home
Assistant could install their requirements).

Reads the list from the installed Home Assistant, so it follows its version.
"""
from __future__ import annotations

import inspect
import json
import re
import sys
from pathlib import Path

import homeassistant.components
from homeassistant.helpers import service


def main() -> None:
    components = Path(homeassistant.components.__file__).parent
    # The components _base_components() imports, as named in its source.
    imports = inspect.getsource(service._base_components).split("import (", 1)[1].split(")", 1)[0]
    todo = [name for name in re.findall(r"\b([a-z_]+)\b", imports) if (components / name).is_dir()]
    todo += sys.argv[1:]
    seen: set[str] = set()
    requirements: set[str] = set()
    while todo:
        domain = todo.pop()
        if domain in seen or not (components / domain).is_dir():
            continue
        seen.add(domain)
        manifest = json.loads((components / domain / "manifest.json").read_text(encoding="utf-8"))
        requirements.update(manifest.get("requirements", []))
        todo += manifest.get("dependencies", [])
    print(" ".join(sorted(requirements)))


if __name__ == "__main__":
    main()
