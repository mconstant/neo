import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tempfile import TemporaryDirectory


def before_scenario(context, scenario):
    context.directory = TemporaryDirectory()
    context.add_cleanup(context.directory.cleanup)
