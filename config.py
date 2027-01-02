import os
import re
from pathlib import Path

from ok import Box, Config, ConfigOption, Icon
from ok.ui.qt.common.config import Language, cfg as ui_config
from ok.util.GlobalConfig import create_basic_options
from src.game_launcher import get_game_launch_arguments
from src.coco.foreground_input import SendInput
from src.coco.gamelog_hub import add_gamelog_settings
from src.coco.keybar import add_settings as add_key_bar_settings
from src.task.redeem_codes import codes_active
from src.task.process_feature import process_feature
from src.task.task_icons import task_icon
from src.identity import DISPLAY_NAME, LOG_NAME
from src.ocr import install_ocr_backend

# The desktop reads this before creating Globals. Applying it in memory
# leaves existing theme and window preferences untouched at startup.
ui_config.language = Language.CHINESE_SIMPLIFIED
install_ocr_backend()

version = "dev"


def _find_most_recently_run_pc_exe():
    try:
        import codecs
        import struct
        import winreg
    except ImportError:
        return None

    user_assist_key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\UserAssist"
    candidates = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, user_assist_key) as root:
            for index in range(winreg.QueryInfoKey(root)[0]):
                guid = winreg.EnumKey(root, index)
                try:
                    with winreg.OpenKey(root, fr"{guid}\Count") as count_key:
                        for value_index in range(winreg.QueryInfoKey(count_key)[1]):
                            encoded_path, data, _ = winreg.EnumValue(count_key, value_index)
                            path = os.path.expandvars(codecs.decode(encoded_path, "rot_13"))
                            if not path.casefold().endswith(r"\wuthering waves.exe"):
                                continue
                            if not Path(path).is_file():
                                continue
                            last_run = struct.unpack_from("<Q", data, 60)[0] if len(data) >= 68 else 0
                            candidates.append((last_run, path))
                except OSError:
                    continue
    except OSError:
        return None

    return max(candidates, default=(0, None))[1]


def _find_pc_exe_from_registry():
    try:
        import winreg
    except ImportError:
        return None

    uninstall_key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    registry_views = (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY)

    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in registry_views:
            try:
                with winreg.OpenKey(root, uninstall_key, 0, winreg.KEY_READ | view) as key:
                    subkey_count = winreg.QueryInfoKey(key)[0]
                    for index in range(subkey_count):
                        try:
                            subkey_name = winreg.EnumKey(key, index)
                            with winreg.OpenKey(key, subkey_name) as subkey:
                                display_name = _read_registry_value(subkey, "DisplayName", winreg)
                                if not _is_wuthering_waves_registry_entry(subkey_name, display_name):
                                    continue
                                for value_name in (
                                        "InstallPath", "InstallLocation", "LauncherPath",
                                        "DisplayIcon", "UninstallString"):
                                    registered_path = _read_registry_value(subkey, value_name, winreg)
                                    if game_exe := _find_pc_exe_near_registered_path(registered_path):
                                        return game_exe
                        except OSError:
                            continue
            except OSError:
                continue
    return None


def _read_registry_value(key, name, winreg):
    try:
        return str(winreg.QueryValueEx(key, name)[0])
    except OSError:
        return ""


def _is_wuthering_waves_registry_entry(subkey_name, display_name):
    names = f"{subkey_name} {display_name}".casefold()
    return "wuthering waves" in names or "鸣潮" in names or "鳴潮" in names


def _find_pc_exe_near_registered_path(registered_path):
    if not registered_path:
        return None

    path_text = os.path.expandvars(registered_path.strip().strip('"'))
    exe_end = path_text.casefold().find(".exe")
    if exe_end >= 0:
        path_text = path_text[:exe_end + 4]

    registered = Path(path_text)
    install_folder = registered.parent if registered.suffix.casefold() == ".exe" else registered
    candidates = (
        install_folder / "Wuthering Waves.exe",
        install_folder / "Wuthering Waves Game" / "Wuthering Waves.exe",
        install_folder.parent / "Wuthering Waves Game" / "Wuthering Waves.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def calculate_pc_exe_path(running_path):
    if running_path is None:
        return _find_most_recently_run_pc_exe() or _find_pc_exe_from_registry()
    game_exe_folder = Path(running_path).parents[3]
    return str(game_exe_folder / "Wuthering Waves.exe")


def blur_area(width, height):
    blur_width = int(0.12 * width)
    blur_height = int(0.024 * height)
    return Box(width * 0.879, height * 0.976, blur_width * 0.973, blur_height * 0.994)


basic_config_option = create_basic_options(enable_blur=True)
add_key_bar_settings(basic_config_option)
add_gamelog_settings(basic_config_option)

key_config_option = ConfigOption('Game Hotkey', {
    'Echo Key': 'q',
    'Liberation Key': 'r',
    'Resonance Key': 'e',
    'Tool Key': 't',
    'Jump Key': 'space',
    'Dodge Key': 'lshift',
    'Guidebook Key': 'f2',
    'Bag Key': 'b',
}, description='In Game Hotkey for Skills', config_description={
    'Bag Key': 'In-game hotkey used to open the Bag.',
}, show_at_tab=False, icon=Icon.GAME)

char_config_option = ConfigOption('Character Config', {
    'Iuno C6': False,
    'Roccia C6': False,
    'Chisa DPS': False,
    'Suoming DPS': False,
}, description='Character Config', show_at_tab=False, icon=Icon.PEOPLE)

monthly_card_config_option = ConfigOption('Monthly Card Config', {
    'Check Monthly Card': True,
    'Monthly Card Time': 4
}, description='Turn on to avoid interruption by monthly card when executing tasks', config_description={
    'Check Monthly Card': 'Check for monthly card to avoid interruption of tasks',
    'Monthly Card Time': 'Your computer\'s local time when the monthly card will popup, hour in (1-24)'
})

cloud_config_option = ConfigOption('Cloud Game', {
    'Enable Cloud Game': True,
    'Compat Mode': False,
    'Screen Resolution': '1920x1080',
    'Middle Click Without Moving': True,
    'Hide System Cursor': True,
    'Mouse Lock Mode': 'Fake Lock (legacy)',
}, config_type={
    'Screen Resolution': {
        'type': 'drop_down',
        'options': ['1920x1080', '1600x900', '1280x720'],
    },
    'Mouse Lock Mode': {
        'type': 'drop_down',
        'options': ['Real Pointer Lock', 'Absolute Coordinates', 'Fake Lock (legacy)'],
    },
}, config_description={
    'Enable Cloud Game': 'Turn off to remove the browser from the device list. Restart EchoDesk to apply.',
    'Compat Mode': 'Limit cloud ESC presses to 5 per 10 seconds and 3 per 15 seconds while returning to the main screen.',
    'Screen Resolution': 'Browser viewport size. Restart EchoDesk to apply.',
    'Middle Click Without Moving': 'Keep the pointer in place when centering the camera in cloud games.',
    'Hide System Cursor': 'Hide the pointer over the cloud game until you switch devices or disable this option.',
    'Mouse Lock Mode': 'How the cloud game page is allowed to lock the mouse. Fake Lock (legacy) is the default and keeps the previous behaviour. Real Pointer Lock: let the page lock it, so the platform hides its in-game pointer and camera input is exact; the window must stay in the foreground. Absolute Coordinates: refuse the lock, the pointer always follows the page coordinates and the in-game pointer stays visible.',
})

config = {
    'locale': 'zh_CN',
    'debug': False,  # Optional, default: False
    'custom_tasks': True,
    "gui": {
        "type": "qt",
    },
    'task_category_icons': {
        'all': task_icon('category-all'),
        'onetime': task_icon('category-onetime'),
        'trigger': task_icon('category-trigger'),
    },
    'task_category_colors': {
        'all': {'light': '#526174', 'dark': '#B5BECF'},
        'onetime': {'light': '#087C70', 'dark': '#72D9CC'},
        'trigger': {'light': '#AC3652', 'dark': '#F09AA8'},
        'group:Daily Activities': {'light': '#2668AA', 'dark': '#8ABCF0'},
        'group:Echo Management': {'light': '#8C651A', 'dark': '#E8C27C'},
        'group:Multi-account': {'light': '#7650A5', 'dark': '#C2A3EA'},
    },
    'config_folder': Config.config_folder,
    'blur_area': blur_area,
    'gui_icon': 'icons/icon.png',
    'global_configs': [basic_config_option, key_config_option, char_config_option, monthly_card_config_option, cloud_config_option],
    'custom_tabs': [
        ["src.coco.gui.HomeTab", "HomeTab"],
        ["src.gui.CharacterCodeTab", "CharacterCodeTab"],
        ["src.coco.gui.GuideTab", "GuideTab"],
        ["src.coco.gui.EndgameTab", "EndgameTab"],
        ["src.coco.gui.CombatAnalysisTab", "CombatAnalysisTab"],
        ["src.coco.gui.GachaTab", "GachaTab"],
        ["src.coco.gui.MapTab", "MapTab"],
    ],
    'ocr': {
        'lib': 'onnxocr',
        'auto_simplify': True,
        'params': {
            'use_openvino': True,
            'use_npu': False,
        }
    },
    'plugin': False,
    'my_app': ['src.globals', 'Globals'],
    'start_timeout': 120,  # default 60
    'wait_until_settle_time': 0,
    # required if using feature detection
    'template_matching': {
        'template_folder': os.path.join('assets', 'templates'),
        'default_horizontal_variance': 0.002,
        'default_vertical_variance': 0.002,
        'default_threshold': 0.8,
        'feature_processor': process_feature,
        'vcenter_features': ['monthly_card', 'skip_dialog_check'],
        'hcenter_features': ['monthly_card', 'suisui_forte3', 'message_dialog', 'claim_stamina_sign',
                             'skip_dialog_check', 'skip_quest_confirm', 'skip_quest_confirm_new',
                             'login_close', 'garden_confirm', 'garden_continue_game',
                             'garden_unpause', 'garden_get_gold', 'garden_get_purple', 'garden_get_skip',
                             'garden_not_interested_confirm', 'garden_not_interested', 'a_garden_back',
                             'garden_get_confirm_gray', 'the_garden_max', 'garden_shop_close', 'garden_new_stage',
                             'a_garden_restart', 'suisui_forte2', 'e_forte', 'f_break_full']
    },
    'windows': {  # required  when supporting windows game
        'start_exe': False,
        'top_hwnd_class': [re.compile('CAgreementDlg'), re.compile('CLoginDlg_P_'),
                           'CefBrowserWindow', 'Chrome_RenderWidgetHostHWND', '#32770',
                           re.compile('CNativeLoginDlg'), 'Static', 'ComboBox', 'ComboLBox', 'Button'
                           ],
        'calculate_pc_exe_path': calculate_pc_exe_path,
        'launch_arguments': get_game_launch_arguments,
        'exe': 'Client-Win64-Shipping.exe',
        'hwnd_class': 'UnrealWindow',
        'interaction': ['PostMessage', 'Pynput', SendInput],
        'capture_method': ['WGC', 'WGC_HDR','BitBlt_RenderFull'],  # Windows版本支持的话, 优先使用WGC, 否则使用BitBlt_Full
        'check_hdr': False,
        'force_no_hdr': False,
        'check_auto_hdr': True,
        'check_night_light': True,
        'force_no_night_light': False,
    },
    # Optional: run the PC game in a Windows child session so tasks never move the
    # user's own mouse or keyboard. Uses the 'windows' settings above to find the game.
    'child_session': {
        'resolution': (1920, 1080),
        'nick': 'Wuthering Waves (Child Session)',
    },
    'browser': {
        'url': 'https://mc.kurogames.com/cloud/#/',
        'resolution': (1920, 1080),
        # Chrome first: Edge ships with every Windows install, so listing it first would never pick
        # the Chrome a user installed on purpose. Edge stays as the fallback.
        'channels': ['chrome', 'msedge', 'chromium'],
        'capture': 'webrtc',
        # Keep SDR video in the compositor; direct video overlays clip WGC colors on HDR displays.
        'args': ['--webrtc-ip-handling-policy=default', '--force-color-profile=srgb',
                 '--disable-direct-composition'],
        'nick': '云游戏(需要Win11并安装Chrome或Edge)',
    },
    'window_size': {
        'width': 1200,
        'height': 800,
        'min_width': 960,
        'min_height': 680,
    },
    'supported_resolution': {
        'ratio': '16:9',
        'resize_to': [(3840, 2160), (2560, 1440), (1920, 1080), (1600, 900), (1280, 720)],
        'min_size': (1280, 720)
    },
    'links': {},
    'about': (
        'EchoDesk 是为《鸣潮》定制的桌面助手，支持自动战斗、日常任务和声骸强化。\n'
        '你可以从工坊导入队伍代码，在战斗复盘中查看按键顺序和切人耗时。'
    ),
    'screenshots_folder': "screenshots",
    'gui_title': DISPLAY_NAME,
    'game_name': 'Wuthering Waves',
    # 'coco_feature_folder': get_path(__file__, 'assets/coco_feature'),  # required if using feature detection
    'log_file': f'logs/{LOG_NAME}.log',
    'version': version,
    'onetime_tasks': [  # tasks to execute
        ["src.task.DailyTask", "DailyTask"],
        ["src.task.SquareUpTask", "SquareUpTask"],
        ["src.task.MainQuestTask", "MainQuestTask"],
        # Listed only until the hard-coded codes expire.
        *([["src.task.RedeemCodeTask", "RedeemCodeTask"]] if codes_active() else []),
        ["src.task.FarmEchoTask", "FarmEchoTask"],
        ["src.coco.endgame.TowerTask", "TowerTask"],
        ["src.coco.endgame.MatrixTask", "MatrixTask"],
        ["src.coco.endgame.WastesTask", "WastesTask"],
        ["src.task.NightmareNestTask", "NightmareNestTask"],
        ["src.task.TacetTask", "TacetTask"],
        ["src.task.ForgeryTask", "ForgeryTask"],
        ["src.task.SimulationTask", "SimulationTask"],
        ["src.task.CultivationTask", "CultivationTask"],
        ["src.task.MultiAccountDailyTask", "MultiAccountDailyTask"],
        ["src.task.MultiAccountConfigTask", "MultiAccountConfigTask"],
        ["src.task.MergeEchoTask", "MergeEchoTask"],
        ["src.task.EnhanceEchoTask", "EnhanceEchoTask"],
        ["src.task.ChangeEchoTask", "ChangeEchoTask"],
        ["src.task.GardenTask", "GardenTask"],
        # ["src.task.DiagnosisTask", "DiagnosisTask"],
    ], 'trigger_tasks': [
        ["src.coco.recorder.AxisRecorder", "AxisRecorderTask"],
        ["src.task.AutoCombatTask", "AutoCombatTask"],
        ["src.coco.f_key_start", "FStartCombatTask"],
        ["src.task.AutoPickTask", "AutoPickTask"],
        ["src.task.AutoLoginTask", "AutoLoginTask"],
        ["src.task.SkipDialogTask", "AutoDialogTask"],
        ["src.task.FastTravelTask", "FastTravelTask"],
        ["src.task.MouseResetTask", "MouseResetTask"],
    ], 'scene': ["src.scene.WWScene", "WWScene"],
}
