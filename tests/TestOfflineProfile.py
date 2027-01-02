import json
import sys
import unittest
from pathlib import Path

from tests import CONFIG_DIR
from ok import Config
from ok.ui.qt.common.config import cfg


class TestOfflineProfile(unittest.TestCase):
    def test_config_and_ui_stay_in_temporary_profile(self):
        from tests.offline import config
        from src.coco.boss_book import LEARNED_FILE
        from src.coco.endgame.formation import LEARNED_FOLDER
        from src.coco.endgame.settings import SETTINGS_FILE
        from src.coco.guide.storage import GuideStore
        from src.task.account.MultiAccountConfigStore import MultiAccountConfigStore
        from src.task.redeem_codes import RECORD_FILE

        self.assertFalse(CONFIG_DIR.is_relative_to(Path(__file__).resolve().parents[1] / 'configs'))
        self.assertEqual(Path(config['config_folder']), CONFIG_DIR)
        for path in (cfg.path, LEARNED_FILE, LEARNED_FOLDER, SETTINGS_FILE, GuideStore().root,
                     MultiAccountConfigStore().path, RECORD_FILE):
            self.assertTrue(Path(path).is_relative_to(CONFIG_DIR), path)
        keys = Config('Test Hotkeys', {'Echo Key': 'q', 'Liberation Key': 'r'})
        keys['Echo Key'] = 'r'
        self.assertEqual(json.loads((CONFIG_DIR / 'Test Hotkeys.json').read_text('utf-8'))['Echo Key'], 'r')

    def test_guard_rejects_bypasses_without_touching_real_files(self):
        profile = Path(__file__).resolve().parents[1] / 'configs'
        for event, args in [('open', (str(profile / 'Game Hotkey.json'), 'w', 1)),
                            ('os.rename', ('sample.tmp', str(profile / 'MatrixTask.json'))),
                            ('os.remove', (str(profile / 'ui_config.json'),))]:
            with self.subTest(event=event), self.assertRaises(PermissionError):
                sys.audit(event, *args)
