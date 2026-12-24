"""Selected coco-ww rotation changes based on the current native character."""

import time

from src.char.YangYangSp import YangYangSp as NativeYangYangSp
from src.coco.characters.base import CocoCharacter


class YangYangSp(CocoCharacter, NativeYangYangSp):
    def do_perform(self):
        duration = self.INTRO_PERFORM_DURATION if self.has_intro else self.PERFORM_DURATION
        start = time.time()
        self.task.mouse_down()
        resonance_available = 0
        try:
            while self.time_elapsed_accounting_for_freeze(start) < duration:
                if self.liberation_available():
                    self.logger.debug('共鸣解放可用')
                    if not self.click_liberation(send_click=False, wait_if_cd_ready=0):
                        pass
                    else:
                        duration += 2
                elif self.resonance_available():
                    self.logger.debug('共鸣技能可用')
                    if resonance_available == 0:
                        resonance_available = time.time()
                    if resonance_available != 0 and time.time() - resonance_available > 0.2:
                        self.logger.debug('共鸣技能已可用 0.2 秒')
                        self.click_resonance(send_click=False, time_out=1)
                elif self.echo_available():
                    # 按到进冷却为止: 她的声骸输入缓存只有 0.1 秒, 重击没打完、人在空中、
                    # 变奏入场没演完时按的都会丢, 只按一下多半放不出来
                    resonance_available = 0
                    self.click_echo(time_out=0)
                else:
                    resonance_available = 0
                self.sleep(0.05)
        finally:
            self.task.mouse_up()
            # Let the released heavy attack settle before another character reads
            # the shared long-action indicator.
            self.sleep(self.LONG_PRESS_RELEASE_DELAY, check_combat=False)
        self.switch_next_char()
