import tempfile
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def before_scenario(context, scenario):
    context.tmp = tempfile.TemporaryDirectory()
    context.root = Path(context.tmp.name)


def after_scenario(context, scenario):
    context.tmp.cleanup()
