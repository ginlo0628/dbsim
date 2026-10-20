# -*- coding: utf-8 -*-
"""Load a DeltaSim synthetic preset into MariaDB (replaces base data and all scenarios).
Usage: python tools/load_synth.py [small|medium|large] [seed]"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dbsim import loader  # noqa: E402

preset = sys.argv[1] if len(sys.argv) > 1 else "small"
seed = int(sys.argv[2]) if len(sys.argv) > 2 else 42
print(json.dumps(loader.load(preset, seed), ensure_ascii=False, indent=1))
