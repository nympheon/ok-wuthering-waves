"""Use the test profile even for direct file runs and discovery with -s tests."""
from config import config as desktop_config
from tests import CONFIG_DIR

config = dict(desktop_config, config_folder=str(CONFIG_DIR), custom_tasks=False,
              windows=None, browser=None, disable_file_log=True)
