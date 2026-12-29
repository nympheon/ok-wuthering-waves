"""Local axis recording format and background media encoding.

Adapted from coco-ww cd8c76e (src/recorder/recorder.py and media.py).
"""

import json
import logging
import queue
import re
import threading
from collections import Counter, deque
from datetime import datetime
from pathlib import Path
from time import monotonic

import cv2

from src.coco.thread_priority import pin_background_thread_to_ecores
from . import gamelog
from .diagnostics import SwitchTracker
from .timing import CombatTiming, runtime_info, timing_for, wgc_readbacks
from .video import VIDEO_FPS, open_writer

RUN_FOLDER = re.compile(r'\d{8}_\d{6}_\d{6}')
MEDIA_FILE = re.compile(r'(?:frame_\d+\.jpg|read_\d+\.png|video\.mp4)')
QUALITY = {'Standard': (960, 82), 'High': (1600, 92), 'Original': (None, 97)}
logger = logging.getLogger('ok')
_WRITERS_LOCK = threading.Lock()
_WRITING = set()


def run_directory():
    return Path.cwd() / 'logs' / 'axis_runs'


def recordings(root):
    if not root.is_dir():
        return []
    return sorted((path for path in root.iterdir()
                   if RUN_FOLDER.fullmatch(path.name) and not path.is_symlink()
                   and (path / 'events.jsonl').is_file()), reverse=True)


def _prune(root, keep_runs, keep_media):
    for index, folder in enumerate(recordings(root)):
        if index < keep_media or folder in _WRITING or folder.resolve().parent != root.resolve():
            continue
        for path in folder.iterdir():
            if MEDIA_FILE.fullmatch(path.name):
                path.unlink(missing_ok=True)
        if index >= keep_runs:
            (folder / 'events.game.json').unlink(missing_ok=True)
            (folder / 'events.jsonl').unlink(missing_ok=True)
            try:
                folder.rmdir()
            except OSError:
                # A local recording folder may also contain the user's own files.
                pass


def party_snapshot(task):
    from src.char.CharFactory import describe_char_code_source

    members = []
    for char in getattr(task, 'chars', None) or ():
        if char is None:
            continue
        name = getattr(char, 'display_name', None) or getattr(char, 'name', None) or type(char).__name__
        members.append({'slot': char.index, 'name': str(name), 'class': type(char).__name__,
                        'role': str(getattr(char, 'char_type', '') or ''),
                        'code_source': describe_char_code_source(char),
                        'confidence': round(float(getattr(char, 'confidence', 0) or 0), 3)})
    return members


def _team_code_snapshot(task, members):
    from src.char.CustomCharLoader import (
        TEAM_MANIFEST_FILE, TeamCodeSnapshot, get_custom_team_folder, get_team_key, is_team_char_class,
    )

    if len(members) != 3:
        return {}
    team = [member['class'] for member in members]
    if len(set(team)) != 3:
        return {}
    overrides = getattr(task, 'team_code_overrides', None)
    if isinstance(overrides, dict):
        snapshot = overrides.get(get_team_key(team))
        if isinstance(snapshot, TeamCodeSnapshot):
            return {'team_dir': snapshot.name, 'team_ver': snapshot.version, 'code_tag': snapshot.tag}

    # Outside endgame, only a loaded team implementation identifies a team version.
    team_chars = [char for char in getattr(task, 'chars', None) or ()
                  if char is not None and is_team_char_class(type(char))]
    if not team_chars:
        return {}
    folder = None
    for char in team_chars:
        loaded = getattr(type(char), '_echodesk_code_folder', None) or getattr(char, '_echodesk_code_folder', None)
        if loaded:
            folder = Path(loaded)
            break
    if folder is None:
        folder = get_custom_team_folder(team)
    try:
        manifest = json.loads((folder / TEAM_MANIFEST_FILE).read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        return {}
    if not isinstance(manifest, dict):
        return {}
    return {'team_dir': manifest.get('name') or folder.name, 'team_ver': manifest.get('version') or ''}


def _game_frame(image):
    # ok-script frames are BGR; a few Windows capture paths expose BGRA.
    if image.ndim == 2:
        return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    if image.shape[2] == 4:
        return cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
    return image


def _fit_width(image, width, even=False):
    height, original_width = image.shape[:2]
    width = min(width, original_width) if width else original_width
    height = max(1, round(height * width / original_width))
    if even:
        width, height = width - width % 2, height - height % 2
    if image.shape[:2] == (height, width):
        return image
    return cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA)


class Recording:
    def __init__(self, root, task, scheduled_task, settings):
        self.root = root
        self.task = task
        self.scheduled_task = scheduled_task
        self.settings = settings
        self.timing = None
        if settings.get('timing'):
            self.timing = timing_for(getattr(task, 'executor', None), task) or CombatTiming()
            self._readbacks = wgc_readbacks(getattr(task, 'executor', None))
        self.thread_id = threading.get_ident()
        wall = datetime.now().astimezone()
        self.wall_start = wall.timestamp()
        self.path = root / wall.strftime('%Y%m%d_%H%M%S_%f')
        self.started = monotonic()
        self.header = {'kind': 'start', 't': 0, 'format': 1, 'date': wall.isoformat(),
                       'mode': 'Automatic', 'task': task.name, 'team': party_snapshot(task),
                       'media': settings['media'], 'quality': settings['quality']}
        self.header['recorded_logs'] = settings.get('logs', False)
        self.header.update(_team_code_snapshot(task, self.header['team']))
        self.events = deque(maxlen=4000)
        self.recent_logs = deque(maxlen=60)
        self.recent_field = deque(maxlen=120)
        self.field_changes = []
        self.field_times = Counter()
        self.switch_tracker = self.timing.switch_tracker if self.timing is not None else SwitchTracker()
        self.await_handoff = False
        self.confirmed_switches = 0
        self.switch_delays = deque(maxlen=20)
        self.counts = Counter()
        self.reads = {}
        self.slot = None
        self.slot_since = 0.0
        self.last_slot = None
        self.last_frame_at = -1.0
        self.pending_frames = threading.BoundedSemaphore(4)
        self.messages = queue.SimpleQueue()
        self.ending = None
        self.error = None
        self.live_log_sub = None
        self.record_game_log = False
        self.log_sources = ()
        self.worker = threading.Thread(target=self._write, name='AxisRecording', daemon=True)

    def elapsed(self, now=None):
        return round(max(0.0, (monotonic() if now is None else now) - self.started), 3)

    def add(self, kind, when=None, *, returned_at=None, **fields):
        if when is None:
            when = monotonic()
        event = {'kind': kind, 't': self.elapsed(when), **fields}
        if kind in ('input', 'field', 'switch_cancel'):
            switch = (self.timing.event(event, when, returned_at) if self.timing is not None else
                      self.switch_tracker.observe(event))
            if switch is not None:
                self.confirmed_switches += 1
                self.switch_delays.append(switch.duration)
        self.events.append(event)
        if kind == 'log':
            self.recent_logs.append(event)
        self.counts[kind] += 1
        self.messages.put((event, None))
        return event

    def field(self, slot):
        if self.slot == slot and self.counts['field']:
            # The first HUD after sending a switch can still show the old character.
            if self.timing is not None:
                self.timing.observe_hud(slot, monotonic())
            return
        event = self.add('field', slot=slot)
        self.recent_field.append((event['t'], slot))
        if self.slot is not None:
            self.field_times[self.slot] += event['t'] - self.slot_since
        self.slot = slot
        self.slot_since = event['t']
        if slot is not None and self.last_slot != slot:
            self.last_slot = slot
            self.field_changes.append((event['t'], slot))

    def frame(self, frame):
        if self.timing is not None and frame is not None:
            self.timing.frame_layout(frame)
        media = self.settings['media']
        if media == 'Off' or frame is None or not frame.size:
            return
        now = monotonic()
        interval = 1 / VIDEO_FPS if media == 'Video' else 0.25
        if now - self.last_frame_at < interval:
            return
        if not self.pending_frames.acquire(blocking=False):
            self.counts['dropped frames'] += 1
            return
        self.last_frame_at = now
        if self.timing is not None:
            started = monotonic()
        pixels = frame.copy()
        if self.timing is not None:
            self.timing.measure('media_copy', monotonic() - started)
        self.messages.put(({'kind': 'frame', 't': self.elapsed(now)}, pixels))

    def read(self, fields, frame):
        name = (fields['reader'], fields['label'], fields.get('source'))
        data = fields.get('value'), fields.get('boxes')
        now = monotonic()
        previous = self.reads.get(name)
        if previous and previous[0] == data and now - previous[1] < 1:
            return
        self.reads[name] = (data, now)
        if not self.settings['crops'] or frame is None or not frame.size or not fields.get('region'):
            self.add('read', now, **fields)
            return
        x, y, width, height = fields['region']
        top, left = max(0, y), max(0, x)
        crop = frame[top:y + height, left:x + width] if y + height > top and x + width > left else None
        if crop is None or not crop.size or not self.pending_frames.acquire(blocking=False):
            self.add('read', now, **fields)
            return
        event = {'kind': 'read', 't': self.elapsed(now), **fields,
                 'crop': f"read_{self.counts['read']:06d}.png"}
        self.events.append(event)
        self.counts['read'] += 1
        self.messages.put((event, crop.copy()))

    def close(self, reason):
        self.ending = {'kind': 'end', 't': self.elapsed(), 'reason': reason,
                       'dropped_frames': self.counts['dropped frames']}
        if self.timing is not None:
            timing = self.ending['timing'] = self.timing.summary()
            sample = wgc_readbacks(getattr(self.task, 'executor', None))
            if sample and self._readbacks and sample[0] == self._readbacks[0]:
                current, initial = sample[1], self._readbacks[1]
                for name in ('slow_readbacks', 'readback_timeouts'):
                    if name in current and name in initial and current[name] >= initial[name]:
                        timing['counts'][name] = current[name] - initial[name]
                # readback_bytes is the most recent read, not an accumulating counter.
                if timing['counts']['frames_returned'] and 'readback_bytes' in current:
                    timing['counts']['last_readback_bytes'] = current['readback_bytes']
            try:
                self.ending['timing']['runtime'].update(runtime_info(getattr(self.task, 'executor', None)))
            except Exception:
                # Device teardown can race the last observation. Always let the writer exit.
                logging.getLogger(__name__).warning('Could not read combat runtime details', exc_info=True)
        self.messages.put((self.ending, None))

    def snapshot(self):
        elapsed = self.ending['t'] if self.ending else self.elapsed()
        times = dict(self.field_times)
        if self.slot is not None:
            times[self.slot] = times.get(self.slot, 0.0) + elapsed - self.slot_since
        return {'header': self.header, 'path': self.path, 'elapsed': elapsed, 'active': self.slot,
                'field_times': times, 'switches': tuple(self.field_changes), 'field': tuple(self.recent_field),
                'counts': dict(self.counts), 'switch_delays': tuple(self.switch_delays),
                'confirmed_switches': self.confirmed_switches,
                'end': self.ending, 'events': tuple(self.events), 'logs': tuple(self.recent_logs), 'error': self.error}

    @staticmethod
    def _json_line(handle, event):
        handle.write(json.dumps(event, ensure_ascii=False, separators=(',', ':')) + '\n')

    def _write(self):
        video = None
        frame_index = 0
        size = None
        video_requested = self.settings['media'] == 'Video'
        width, quality = QUALITY[self.settings['quality']]
        with _WRITERS_LOCK:
            _WRITING.add(self.path)
        try:
            self.path.mkdir(parents=True)
            with (self.path / 'events.jsonl').open('x', encoding='utf-8', buffering=1) as handle:
                self._json_line(handle, self.header)
                while True:
                    event, image = self.messages.get()
                    if image is not None:
                        try:
                            if event['kind'] == 'frame':
                                source_height, source_width = image.shape[:2]
                                image = _fit_width(_game_frame(image), width, even=video_requested)
                                if video_requested:
                                    if video is None:
                                        size = image.shape[1::-1]
                                        video = open_writer(self.path / 'video.mp4', size)
                                    if video is not None:
                                        try:
                                            video.write(cv2.resize(image, size) if image.shape[1::-1] != size else image)
                                        except (OSError, cv2.error):
                                            video.release()
                                            video = None
                                    if video is None:
                                        video_requested = False
                                        self.settings = {**self.settings, 'media': 'Images'}
                                        self._json_line(handle, {'kind': 'note', 't': event['t'],
                                                                 'message': 'Video encoder unavailable. Saving images instead.'})
                                if video is not None:
                                    event['index'] = frame_index
                                else:
                                    filename = f'frame_{frame_index:06d}.jpg'
                                    self._write_image(filename, image, [cv2.IMWRITE_JPEG_QUALITY, quality])
                                    event['file'] = filename
                                event['source'] = [source_width, source_height]
                                frame_index += 1
                            else:
                                self._write_image(event['crop'], _game_frame(image), [cv2.IMWRITE_PNG_COMPRESSION, 2])
                        except (cv2.error, OSError, ValueError) as error:
                            event = {key: value for key, value in event.items() if key != 'crop'}
                            self._json_line(handle, {'kind': 'note', 't': event['t'], 'message': str(error)})
                            if event['kind'] == 'frame':
                                continue
                        finally:
                            self.pending_frames.release()
                    ending = event['kind'] == 'end'
                    if ending and video is not None:
                        if video.release():
                            self._json_line(handle, {'kind': 'note', 't': event['t'],
                                                     'message': 'Video encoder failed to finalize the recording.'})
                        video = None
                    self._json_line(handle, event)
                    if ending:
                        break
        except (OSError, ValueError) as error:
            self.error = str(error)
            logger.error('Axis recording could not be written: %s', error)
        finally:
            if video is not None:
                video.release()
            with _WRITERS_LOCK:
                _WRITING.discard(self.path)
                if self.ending and not self.error:
                    try:
                        _prune(self.root, self.settings['keep'], self.settings['keep_media'])
                    except OSError as error:
                        logger.warning('Could not clean up old axis recordings: %s', error)

    def _write_image(self, filename, image, parameters):
        ok, encoded = cv2.imencode(Path(filename).suffix, image, parameters)
        if not ok:
            raise ValueError(f'Could not encode {filename}')
        (self.path / filename).write_bytes(encoded.tobytes())


class LogTap(logging.Handler):
    def __init__(self, recorder):
        super().__init__()
        self.recorder = recorder

    def emit(self, record):
        run = self.recorder.run
        if run and run.thread_id == record.thread and run.settings['logs']:
            try:
                self.recorder.event(run, 'log', level=record.levelname, message=record.getMessage())
            except (TypeError, ValueError):
                self.handleError(record)


class Recorder:
    def __init__(self, owner, root=None):
        self.owner = owner
        self.executor = owner.executor
        self.root = root if root is not None else run_directory()
        self.lock = threading.RLock()
        self.run = None
        self.last = None
        self.workers = []
        self._game_log_timers = {}
        self.log_tap = LogTap(self)

    def start(self, task):
        with self.lock:
            if self.run is not None or not self.owner.enabled:
                return self.run
            scheduled_task = getattr(self.executor, 'current_task', None) or task
            run = Recording(self.root, task, scheduled_task, self.owner.recording_settings())
            self.workers = [thread for thread in self.workers if thread.is_alive()]
            self.workers.append(run.worker)
            self.run = run
            self.executor._axis_recording = self
            if run.settings.get('game_log'):
                try:
                    from src.coco.gamelog_hub import get_gamelog_hub, is_live_fusion_enabled, local_log_allowed
                    run.record_game_log = local_log_allowed(task)
                    if run.record_game_log:
                        run.log_sources = tuple(gamelog.game_exe_paths())
                    if run.record_game_log and is_live_fusion_enabled():
                        hub = get_gamelog_hub(auto_start=True)
                        if hub is not None and hub.running:
                            run.live_log_sub = hub.subscribe(include_lines=True, include_events=False,
                                                             replay_only=True, maxlen=65536)
                except Exception:
                    run.live_log_sub = None
            if run.settings['logs']:
                logger.addHandler(self.log_tap)
            run.worker.start()
            return run

    def stop(self, reason, expected=None, *, schedule_game_log=True):
        with self.lock:
            run = self.run
            if run is None or expected is not None and expected is not run:
                return
            run.close(reason)
            logger.removeHandler(self.log_tap)
            self.last, self.run = run, None
            if schedule_game_log and run.record_game_log:
                # Replay promises ten seconds after the fight, including buffered writes.
                timer = threading.Timer(gamelog.CAPTURE_DELAY, self._finish_game_log, args=(run,))
                timer.daemon = True
                self._game_log_timers[timer] = run
                timer.start()
            elif run.live_log_sub is not None:
                run.live_log_sub.close()
                run.live_log_sub = None
            if getattr(self.executor, '_axis_recording', None) is self:
                self.executor._axis_recording = None

    def _finish_game_log(self, run):
        # shutdown() takes ownership of pending timers, including their subscriptions.
        timer = threading.current_thread()
        with self.lock:
            if timer not in self._game_log_timers:
                return
            self._game_log_timers[timer] = None
        try:
            pin_background_thread_to_ecores()
            self._capture_game_events(run)
        except OSError as error:
            logger.info('Game events unavailable for %s: %s', run.path.name, type(error).__name__)
        finally:
            with self.lock:
                self._game_log_timers.pop(timer, None)

    def _capture_game_events(self, run):
        sub = getattr(run, 'live_log_sub', None)
        if sub is not None:
            sub.close()
            run.live_log_sub = None
        path = run.path / 'events.jsonl'
        if run.error or not path.is_file():
            return
        folder = getattr(sub, 'source_folder', None)
        start = run.wall_start - gamelog.MARGIN_BEFORE
        wall_end = run.wall_start + run.ending['t']
        end = wall_end + gamelog.MARGIN_AFTER
        raw_lines = []
        if sub is not None and not sub.gap:
            shift = sub.source_shift or 0
            raw_lines = sub.drain_lines()
            if (not sub.dropped
                    and sub.coverage_start is not None and sub.coverage_start <= start
                    and sub.coverage_end is not None and sub.coverage_end >= end
                    and self._write_live_game_events(path, run, raw_lines, shift=shift)):
                return
        try:
            if not folder:
                sources = getattr(run, 'log_sources', ())
                if sources:
                    folder = gamelog.find_log_dir(sources)
                    if not folder:
                        raise gamelog.GameLogError('原始日志目录不可用')
                elif getattr(run, 'task', None) is not None:
                    from src.coco.gamelog_hub import local_log_allowed
                    if not local_log_allowed(run.task):
                        return
            gamelog.capture(path, run.wall_start, wall_end, log_dir=folder,
                            busy=lambda: self.run is not None)
        except (OSError, gamelog.GameLogError) as error:
            # Keep a single session's surviving fragment if its backup was already removed.
            # A marked discontinuity can span logins and must never be stitched together.
            if raw_lines:
                coverage = gamelog._WindowCoverage(run.wall_start, wall_end, shift)
                coverage.observe(raw_lines[0][0].encode('ascii'))
                coverage.observe(raw_lines[-1][0].encode('ascii'))
                first = coverage.first if coverage.first is not None else coverage.end
                last = coverage.last if coverage.last is not None else coverage.start
                if not sub.dropped and sub.coverage_start is not None:
                    first = round(sub.coverage_start - run.wall_start, 3)
                if sub.coverage_end is not None:
                    last = round(sub.coverage_end - run.wall_start, 3)
                coverage.mark(coverage.start, first, 'overflow' if sub.dropped else 'unverified')
                coverage.mark(last, coverage.end, 'unverified')
                if self._write_live_game_events(path, run, raw_lines, shift=shift, gaps=coverage.gaps):
                    return
            logger.info('Game events unavailable for %s: %s', run.path.name, error)

    @staticmethod
    def _write_live_game_events(run_path, run, raw_lines, *, shift=0, gaps=None):
        if not raw_lines:
            return False
        start_s = gamelog.epoch_stamp(run.wall_start - gamelog.MARGIN_BEFORE + shift)
        end_s = gamelog.epoch_stamp(run.wall_start + run.ending['t'] + gamelog.MARGIN_AFTER + shift)
        lines = []
        for stamp, text in raw_lines:
            if start_s <= stamp <= end_s and gamelog._REPLAY_WANTED.search(text):
                lines.append((stamp, text))
        if not lines:
            return False
        lines.sort(key=lambda item: item[0])
        data = {
            'v': gamelog.FORMAT,
            'files': [gamelog.LOG_NAME],
            'from': -gamelog.MARGIN_BEFORE,
            'to': round(run.ending['t'] + gamelog.MARGIN_AFTER, 3),
        }
        if shift:
            data['shift'] = shift
        if gaps:
            data['gaps'] = gaps
        data.update(gamelog.parse_lines(lines, run.wall_start, shift))
        out_path = gamelog.game_log_path(str(run_path))
        part = out_path + '.part'
        with open(part, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
        Path(part).replace(out_path)
        return True

    def frame(self, run, frame):
        with self.lock:
            if run is self.run and not run.error:
                run.frame(frame)

    def event(self, run, kind, when=None, **fields):
        with self.lock:
            if run is self.run and not run.error:
                run.add(kind, when, **fields)

    def field(self, run, slot):
        with self.lock:
            if run is self.run and not run.error:
                run.field(slot)

    def read(self, run, fields, frame):
        with self.lock:
            if run is self.run and not run.error:
                run.read(fields, frame)

    def snapshot(self):
        with self.lock:
            run = self.run or self.last
            return run.snapshot() if run is not None else None

    def shutdown(self):
        self.stop('Application closed', schedule_game_log=False)
        with self.lock:
            timers, self._game_log_timers = self._game_log_timers, {}
        for timer, run in timers.items():
            timer.cancel()
            if run is not None and run.live_log_sub is not None:
                run.live_log_sub.close()
                run.live_log_sub = None
        deadline = monotonic() + 2
        for thread in [*self.workers, *timers]:
            thread.join(timeout=max(0.0, deadline - monotonic()))
