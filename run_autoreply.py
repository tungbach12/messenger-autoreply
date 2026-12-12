import os
import runpy
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root))
# Launcher owns interpreter selection; do not pass inherited Python paths to Hermes.
os.environ.pop('PYTHONPATH', None)
os.environ.pop('PYTHONHOME', None)
sys.argv = [str(root / 'messenger-autoreply.py')]
runpy.run_path(sys.argv[0], run_name='__main__')
