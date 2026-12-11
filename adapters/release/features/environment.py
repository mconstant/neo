from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def before_scenario(context, scenario):
    temp = tempfile.TemporaryDirectory()
    context.add_cleanup(temp.cleanup)
    context.tmp = Path(temp.name)
