from ok import TriggerTask
from ok.util.config import Config

from src.task.task_icons import task_icon
from .hooks import install_hooks
from .recording import QUALITY, Recorder


class _RecorderConfig(Config):
    def verify_config(self, current, default_config):
        # An enabled legacy hotkey recorder must not silently start recording automation.
        if current.get('Recording mode') == 'Manual':
            current['_enabled'] = False
        return super().verify_config(current, default_config)


class AxisRecorderTask(TriggerTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = 'Combat Axis Recorder'
        self.description = 'Record automated combat inputs, switches, recognition, logs and game frames for local replay.'
        self.icon = task_icon('diagnosis')
        self.trigger_interval = 0
        self.recorder = None
        self.default_config.update({
            '_enabled': False,
            'Record other combat tasks': False,
            'Record combat timing': False,
            'Record combat recognition': True,
            'Record combat logs': True,
            'Record game events from plaintext Client.log': True,
            'Combat recording media': 'Images',
            'Combat recording quality': 'High',
            'Save recognition crops': False,
            'Keep combat recordings': 50,
            'Keep combat media': 5,
        })
        self.config_type.update({
            'Combat recording media': {'type': 'drop_down', 'options': ['Off', 'Images', 'Video']},
            'Combat recording quality': {'type': 'drop_down', 'options': list(QUALITY)},
        })
        self.config_description.update({
            'Record other combat tasks': 'Include battles from on-demand tasks such as farming Echoes.',
            'Record combat timing': 'Save combat timing statistics for replay and recording comparisons.',
            'Record combat recognition': 'Save feature matches, OCR, color ratios, cooldowns and Concerto readings.',
            'Record combat logs': 'Save the automation thread’s logs during each recorded battle.',
            'Record game events from plaintext Client.log': 'Read local Client.log (plaintext or XOR-obfuscated) from disk to annotate hits and skills without reading game memory.',
            'Combat recording media': 'Images save about four frames per second. Video saves up to twelve.',
            'Combat recording quality': 'Standard uses up to 960 px wide, High uses up to 1600 px, and Original uses the full resolution.',
            'Save recognition crops': 'Save full-resolution crops for recorded recognition results.',
            'Keep combat recordings': 'Keep this many recent timelines under logs/axis_runs.',
            'Keep combat media': 'Keep images, video and crops for this many recent recordings.',
        })

    def load_config(self):
        self.config = _RecorderConfig(type(self).__name__, self.default_config, validator=self.validate)

    def accepts_automatic(self, task):
        return (self.enabled and
                (self.config.get('Record other combat tasks') or type(task).__name__ == 'AutoCombatTask'))

    def recording_settings(self):
        config = self.config
        keep = max(1, config.get('Keep combat recordings'))
        quality = config.get('Combat recording quality')
        return {'game_log': config.get('Record game events from plaintext Client.log', True),
                'timing': config.get('Record combat timing', False),
                'reads': config.get('Record combat recognition'), 'logs': config.get('Record combat logs'),
                'media': config.get('Combat recording media'), 'quality': quality if quality in QUALITY else 'High',
                'crops': config.get('Save recognition crops'), 'keep': keep,
                'keep_media': min(keep, max(1, config.get('Keep combat media')))}

    def on_create(self):
        super().on_create()
        self.recorder = Recorder(self)
        if self.enabled:
            install_hooks()

    def enable(self):
        install_hooks()
        super().enable()

    def should_trigger(self):
        # The combat hooks drive the recorder. Scheduling a task would request an extra frame.
        return False

    def disable(self):
        super().disable()
        if self.recorder is not None:
            self.recorder.stop('Recorder disabled')

    def on_destroy(self):
        if self.recorder is not None:
            self.recorder.shutdown()
