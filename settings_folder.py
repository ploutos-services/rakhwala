"""The folder that holds what is a home's own: `homes.json`, `devices.json`, `rules.json`, `service.json`,
`row-corrections.json` and the folder `ours`. RAKHWALA_SETTINGS names it; not set, it is the folder of this code.

So a home keeps its files in a repository of its own, with this one beside them or inside it, unchanged."""
import os
import pathlib
import sys

CODE = pathlib.Path(__file__).resolve().parent
FOLDER = pathlib.Path(os.environ.get("RAKHWALA_SETTINGS") or CODE).resolve()

if not FOLDER.is_dir():
    raise SystemExit(f"RAKHWALA_SETTINGS names {FOLDER}, which is no folder")
# Last on the path: `ours` is found there, and nothing there takes the place of a module of this code.
if FOLDER != CODE and str(FOLDER) not in sys.path:
    sys.path.append(str(FOLDER))
