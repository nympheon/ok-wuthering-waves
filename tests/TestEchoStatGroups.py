"""Persistence of the single target, including export and restoration."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from ok.util.config import Config
from src import user_data_transfer
from src.echo_tuning.policy import default_rules
from src.task.EnhanceEchoTask import EnhanceEchoTask


class TestEchoSettings(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / 'configs'
        self.folder.mkdir()
        self.file = self.folder / 'EnhanceEchoTask.json'
        self.task = EnhanceEchoTask(Mock(), None)
        self.task.log_info = Mock()
        self.task.info_set = Mock()

    def reload(self):
        with patch.object(Config, 'config_folder', str(self.folder)):
            self.task.load_config()
        return self.task.tuning_rules()

    def test_new_settings_replace_legacy_after_restore(self):
        other = self.folder / 'Other.json'
        other.write_text('{"on":true}', encoding='utf8')
        archive = self.root / 'old.zip'
        old = {'有效词条': ['防御'], 'Alternate Substats': ['暴击'], '首条双爆>=': 9, 'Pause after Success': False}
        self.file.write_text(json.dumps(old), encoding='utf8')
        user_data_transfer.export_config(self.root, archive)
        self.assertEqual(self.reload(), default_rules())
        self.task.save_tuning_rules(default_rules() | {'rate': 7})
        user_data_transfer.import_config(self.root, archive)
        self.assertEqual(self.reload(), default_rules())
        self.assertEqual(json.loads(self.file.read_text(encoding='utf8')), {'Echo tuning': default_rules()})
        self.assertEqual(other.read_text(encoding='utf8'), '{"on":true}')

    def test_current_rules_round_trip_and_batch_is_frozen(self):
        rules = self.reload()
        rules.update(mode='sum', minimum=3, pause=False, total=18.0)
        self.task.save_tuning_rules(rules)
        archive = self.root / 'new.zip'
        user_data_transfer.export_config(self.root, archive)
        self.task._start_batch()
        self.task.save_tuning_rules(default_rules())
        self.assertEqual(self.task.tuning_status['rules'], rules)
        self.assertEqual(self.reload(), default_rules())
        user_data_transfer.import_config(self.root, archive)
        self.assertEqual(self.reload(), rules)

    def test_invalid_edit_cannot_overwrite_previous_target(self):
        rules = self.reload()
        rules['stats']['暴击'] = 0
        with self.assertRaises(ValueError):
            self.task.save_tuning_rules(rules | {'mode': 'sum'})
        self.assertEqual(self.task.tuning_rules(), default_rules())
