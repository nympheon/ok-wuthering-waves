"""Only spend Waveplates on a verified claim screen. Never retry a submitted claim."""
import re
import unicodedata

from src.task.resource_review import ResourceStep


def compact(value):
    return ''.join(unicodedata.normalize('NFKC', value).split())


def parse_bar(boxes):
    """The crystal count sits directly left of the current/240 indicator."""
    current, reserves = [], []
    for box in boxes:
        text = compact(box.name)
        if match := re.fullmatch(r'([0-9]{1,3})/240', text):
            current.append((box, int(match[1])))
        elif re.fullmatch(r'[0-9]{1,3}', text):
            reserves.append((box, int(text)))
    if len(current) != 1:
        return None
    right, amount = current[0]
    x, y = right.center()
    nearby = [number for left, number in reserves if left.x + left.width < right.x and
              abs(left.center()[1] - y) < right.height * .7 and
              right.width < x - left.center()[0] < right.width * 3.5]
    if len(nearby) != 1 or nearby[0] > 480:
        return None
    return amount, nearby[0], amount + nearby[0]


def read_bar(task):
    return parse_bar(task.ocr(.49, 0., .92, .10, threshold=.8))


def get_stamina(task):
    step = ResourceStep(task, '体力', '结晶波片与结晶单质', region=(.49, 0, .92, .10))
    current, backup, total = step.wait(lambda: read_bar(task), '无法确认当前和备用体力')
    task.info_set('current_stamina', current)
    task.info_set('back_up_stamina', backup)
    step.confirm(f'当前 {current}，备用 {backup}')
    return current, backup, total


def claim_cost(current, reserve, once, must_use):
    available = current + (reserve if must_use > 0 else 0)
    if available < once:
        return 0
    if current >= 2 * once or (must_use > once and available >= 2 * once):
        return 2 * once
    return once


def offers_match(task, once):
    prices = task.ocr(.20, .55, .81, .70, threshold=.8)
    values = [(box.x, int(compact(box.name))) for box in prices
              if re.fullmatch(r'[0-9]{1,3}', compact(box.name))]
    return [amount for _, amount in sorted(values)] == [once, 2 * once]


def claim_screen(task, once):
    if task.has_claim_stamina() and offers_match(task, once):
        return read_bar(task)


def reserve_confirm(task, amount):
    """Reject the similar Crystal Solvent and Astrite dialogs, even if Confirm is visible."""
    if not task.find_one('gem_add_stamina', horizontal_variance=.4, vertical_variance=.05):
        return None
    lines = task.ocr(.22, .51, .78, .62, threshold=.8)
    wording = ''.join(compact(box.name) for box in lines)
    expected = rf'(?:消耗|使用){amount}(?:点|點)?[结結]晶[单單][质質](?:[补補]充|[恢回][复復]){amount}(?:点|點)?[结結]晶波片'
    english = rf'(?:Use|Consume){amount}WaveplateCrystals?to(?:restore|replenish){amount}Waveplates?'
    if not re.fullmatch(rf'(?:{expected}|{english})[.。]?', wording, re.I):
        return None
    buttons = task.ocr(.58, .65, .81, .78, match=re.compile(r'^(?:[确確][认認]|Confirm)$', re.I), threshold=.8)
    return buttons[0] if len(buttons) == 1 else None


def claim_result(task, expected, *, require_balance=False):
    """One capture must show both result controls and, if present, the correct balance."""
    texts = [compact(box.name) for box in task.ocr(.24, .77, .83, .97, threshold=.8)]
    exit_text = r'退出(?:副本|挑[战戰]|[领領]域)|[离離][开開](?:副本|挑[战戰])?|Exit(?:Domain|Challenge)?|Leave(?:Domain)?|退出|挑戦終了|退出する|나가기|Salir'
    retry_text = r'(?:重新|再次)挑[战戰]|Rechallenge|Retry|再挑戦|재도전|Reintentar'
    if (sum(bool(re.fullmatch(exit_text, t, re.I)) for t in texts) != 1 or
            sum(bool(re.fullmatch(retry_text, t, re.I)) for t in texts) != 1):
        return None
    balances = [t for t in texts if re.search(r'剩[余餘]|Remaining', t, re.I)]
    if not balances:
        return not require_balance
    if len(balances) == 1 and (amount := re.fullmatch(r'(?:剩[余餘]|Remaining):?(\d+)', balances[0], re.I)):
        return int(amount[1]) in (expected, expected + 1)
    return False


def use_stamina(task, once, must_use):
    step = ResourceStep(task, '领取奖励', f'每份 {once} 波片')
    current, reserve, total = step.wait(lambda: claim_screen(task, once), '无法确认领奖页、费用、当前或备用体力')
    cost = claim_cost(current, reserve, once, must_use)
    if not cost:
        step.confirm('可用体力不足，未领取')
        return False, 0
    click = task.click_dialog_right_button if cost == 2 * once else task.click_dialog_left_button
    last = f'当前 {current}，备用 {reserve}，本次 {cost}'
    if current < cost:
        deficit = cost - current
        # The first press opens the replenish dialog. Never confirm the default
        # selection without identifying the payment resource and exact shortfall.
        step.publish('running', '检查备用体力', last=last)
        click()
        confirm = step.wait(lambda: reserve_confirm(task, deficit),
                            f'请确认选用 {deficit} 结晶单质，不使用结晶溶剂或星声')
        step.sent(last)
        task.click(confirm)
        def replenished():
            bar = claim_screen(task, once)
            if bar and bar[0] in (cost, cost + 1) and bar[1] == reserve - deficit:
                return bar
        current, reserve, total = step.wait(replenished, '请回到领奖页，核对备用体力兑换结果', timeout=10)
        last = f'兑换后当前 {current}，备用 {reserve}，本次 {cost}'
    step.sent(last)
    click()
    require_balance = False

    def receipt():
        nonlocal require_balance
        result = claim_result(task, current - cost, require_balance=require_balance or step.reviewed)
        if result is False:
            # A later OCR dropout cannot erase an earlier unreadable or conflicting balance.
            require_balance = True
        return result

    step.wait(receipt, '未确认领奖结算或剩余体力不符，请查看结算页余额', timeout=15)
    step.confirm(f'已确认领取，消耗 {cost} 波片')
    can_continue = total - cost >= once and (must_use > cost or current - cost >= once)
    return can_continue, cost
