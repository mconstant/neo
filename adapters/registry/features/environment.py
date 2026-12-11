import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import registry


def before_scenario(context, scenario):
    context.tmp = tempfile.TemporaryDirectory()
    context.root = Path(context.tmp.name)
    context.db = context.root / "registry.db"
    context.count = 0


def after_scenario(context, scenario):
    context.tmp.cleanup()


def before_all(context):
    context.registry = registry
