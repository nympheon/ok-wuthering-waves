"""Keep offline tests out of the desktop profile, including during collection."""
import os
import sys
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory

from ok.util.config import Config


# The project runner starts one interpreter per module. pytest and unittest
# also import this package before importing individual test modules.
_workspace = TemporaryDirectory(prefix='echodesk-tests-')
CONFIG_DIR = Path(_workspace.name) / 'configs'
CONFIG_DIR.mkdir()
Config.config_folder = str(CONFIG_DIR)
os.environ['OK_DISABLE_FILE_LOG'] = '1'
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

# ok-script's Qt singleton resolves "configs/ui_config.json" at import time,
# independently of Config.config_folder.
with chdir(_workspace.name):
    from ok.ui.qt.common.config import cfg
cfg.path = str(CONFIG_DIR / 'ui_config.json')


# Fail closed if a future upstream module bypasses Config with a literal path.
_profile = Path(__file__).resolve().parents[1] / 'configs'


def _protect_profile(event, args):
    if event == 'open':
        if not args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            return
        paths = args[:1]
    elif event == 'os.rename':
        paths = args[:2]
    elif event in ('os.mkdir', 'os.remove', 'os.rmdir', 'os.chmod', 'os.truncate', 'os.utime'):
        paths = args[:1]
    else:
        return
    for path in paths:
        if isinstance(path, int):
            continue
        target = Path(os.fsdecode(path))
        if target.absolute().is_relative_to(_profile) or target.resolve().is_relative_to(_profile):
            raise PermissionError(f'Offline test attempted to modify live settings: {path}')


sys.addaudithook(_protect_profile)
