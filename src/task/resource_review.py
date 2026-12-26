"""Keep a resource operation on the active one-time task's stack while awaiting review."""
import re
from datetime import datetime

from ok import TaskDisabledException, WaitFailedException
from ok.task.exceptions import CaptureException, CaptureBusyException


class ReviewRequired(RuntimeError):
    """The same check failed outside a running queue (e.g. isolated recognition)."""


def active_task(task):
    executor = getattr(task, '_executor', None)
    return getattr(executor, '__dict__', {}).get('current_task')


def set_account(task, index, target=None):
    """The outer multi-account task owns the queue even inside a configured runner."""
    owner = active_task(task) or task
    owner.farm_status = None
    owner._resource_account = (task, target, index)
    owner._resource_hud = None
    owner.resource_status = dict(step='多账号', target='', account=f'账号 {index}', last='',
                                 sent=False, action='running', reason='正在处理当前账号')


def finish_account(task, reason):
    owner = active_task(task) or task
    owner.farm_status = None
    if getattr(owner, 'resource_status', None):
        owner.resource_status = dict(owner.resource_status, step='多账号', action='confirmed',
                                     last='', target='', sent=False, reason=reason)
    owner._resource_account = None
    owner._resource_hud = None


def _uid_crop(task, *, allow_previous=False):
    # Copy only the already captured HUD corner. Do not request another frame or log the UID.
    executor = getattr(task, '_executor', None)
    cache = getattr(executor, '__dict__', {})
    frame = cache.get('_frame')
    if frame is None and allow_previous:
        # ensure_main ends with sleep(), clearing _frame but preserving its last capture.
        frame = cache.get('_last_frame')
    if frame is not None:
        h, w = frame.shape[:2]
        return frame[int(.95 * h):, int(.82 * w):].copy()


def remember_account_frame(task):
    """Bind the already captured login/world HUD to this run. OCR only if review is needed."""
    owner = active_task(task)
    if owner is None:
        return
    crop = _uid_crop(task, allow_previous=True)
    if crop is not None or not getattr(owner, '_resource_account', None):
        owner._resource_hud = crop


def _read_uid(task, crop):
    if crop is None:
        return None
    # Use the installed OCR engine directly: the task wrapper publishes boxes
    # to the debug overlay and logs their full text in debug mode.
    try:
        lines = task._executor.ocr_lib().ocr(crop)[0] or []
    except (RuntimeError, ValueError, CaptureException, CaptureBusyException):
        return None
    texts = [text.strip() for _, (text, score) in lines if score >= .9]
    found = [m[1] for text in texts if (m := re.fullmatch(r'UID\s*[:：]?\s*(\d{6,12})', text, re.I))]
    if not found and any(re.fullmatch(r'UID\s*[:：]?', text, re.I) for text in texts):
        found = [text for text in texts if re.fullmatch(r'\d{6,12}', text)]
    return found[0] if len(found) == 1 else None


class ResourceStep:
    """Only observations may be repeated. The caller owns all consume/confirm clicks."""

    def __init__(self, task, step, target='', *, last='', sent=False, region=(.20, .15, .82, .88)):
        self.task = task
        self.owner = active_task(task)
        self.account = getattr(self.owner, '_resource_account', None)
        self.initial = _uid_crop(task, allow_previous=True)
        self.uid = None
        self.reviewed = False
        self.region = region
        self.status = dict(step=step, target=target, sent=sent, last=last,
                           account=f'账号 {self.account[2]}' if self.account else '')
        self.publish('running', '正在核对结果' if sent else '正在核对条件')

    def publish(self, action, reason, **values):
        self.status = dict(self.status, action=action, reason=reason, **values)
        if self.owner is not None:
            self.owner.farm_status = None
            self.owner.resource_status = self.status

    def sent(self, last):
        if self.initial is None:
            self.initial = _uid_crop(self.task)
        self.publish('running', '已操作，等待结果', sent=True, last=last)

    def confirm(self, result):
        self.publish('confirmed', result, last=result)

    def _same_account(self, uid):
        if self.account is not getattr(self.owner, '_resource_account', None):
            return False
        if self.account:
            runner, key, _ = self.account
            if getattr(runner, '_target_account_key', None) != key:
                return False
        return uid is not None and uid == _read_uid(self.task, _uid_crop(self.task))

    def _pause_owner(self):
        owner = self.owner
        executor = owner.executor
        try:
            owner.pause()
            while owner.paused:
                executor.check_enabled()
                executor.sleep(.1)
            executor.check_enabled()
            if active_task(self.task) is not owner or not owner.enabled:
                raise TaskDisabledException()
        except TaskDisabledException:
            # A stopped one-time task ordinarily hands control straight to the
            # next enabled task. Keep the queue intact until the user resumes.
            if any(item is not owner and getattr(item, 'enabled', False)
                   for item in vars(executor).get('onetime_tasks', ())):
                executor.pause()
            raise

    def review(self, reason, *, on_review=None, error=None):
        """Pause the executor's actual owner, retaining the child stack and pending account."""
        task, owner = self.task, self.owner
        self.reviewed = True
        if on_review:
            on_review()
        if owner is None:
            raise error or ReviewRequired(reason)
        executor = owner.executor
        if self.uid is None:
            self.uid = _read_uid(task, vars(owner).get('_resource_hud')) or _read_uid(task, self.initial)
        can_resume = self.uid is not None
        if not can_resume:
            reason = f'{reason}。未能确认原账号，请停止并人工核对结果'
        frame = vars(executor).get('_frame')
        if frame is not None:
            h, w = frame.shape[:2]
            l, t, r, b = self.region
            crop = frame[int(t*h):int(b*h), int(l*w):int(r*w)]
            try:
                task.screenshot(name=datetime.now().strftime('resource/%Y%m%d_%H%M%S_%f'), frame=crop.copy())
            except (OSError, CaptureException, CaptureBusyException):
                reason += '，未能保存复核截图'
        while True:
            self.publish('review', reason, can_resume=can_resume)
            prompt = '请恢复原账号和页面，继续复核或停止。' if can_resume else ''
            owner.log_warning(f"{self.status['step']}：{reason}。{prompt}", notify=True)
            self._pause_owner()
            if not can_resume:
                continue
            try:
                task.next_frame()
            except (CaptureException, CaptureBusyException):
                reason = '无法获取当前账号的画面'
                continue
            if self._same_account(self.uid):
                self.publish('running', '正在复核原步骤')
                return
            reason = '账号已改变或原账号暂时不可见'

    def wait(self, read, reason, *, timeout=5, settle=0, on_review=None, error=None):
        """Check until verified. Timeouts after manual resume pause the same operation again."""
        while True:
            try:
                result = self.task.wait_until(read, time_out=timeout, settle_time=settle)
            except (WaitFailedException, CaptureException, CaptureBusyException):
                result = None
            if result:
                return result
            self.review(reason, on_review=on_review, error=error)
