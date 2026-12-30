"""把游戏配置表里「大世界的怪刷在哪」整理成 assets/map_overlay/heights.npz, 给悬浮大地图的光标查高度(见 src/coco/mapoverlay/heights.py)。

用法: python tools/map_heights.py <实体表 JSON>。表是一条条 [地图, 名字, 编号, 组件 JSON], 位置是组件里第一项的 X、Y、Z, 除以一万是米。
出了新地图、新版本要拿新的表重跑一次。
"""
import json
import sys
from pathlib import Path

import numpy as np

ASSETS = Path(__file__).resolve().parents[1] / 'assets' / 'map_overlay'


def main(source):
    maps = {row['id'] for row in json.loads((ASSETS / 'maps.json').read_text(encoding='utf-8'))}
    found = {}
    for map_id, name, _, parts in json.loads(Path(source).read_text(encoding='utf-8')):
        if map_id in maps and 'monster' in name.lower():
            place = json.loads(parts)[0]
            found.setdefault(map_id, set()).add(tuple(round(place[axis] / 1000) for axis in 'XYZ'))
    np.savez_compressed(ASSETS / 'heights.npz', **{str(map_id): np.array(sorted(spots), np.int32)
                                                   for map_id, spots in sorted(found.items())})
    print({map_id: len(spots) for map_id, spots in found.items()})


if __name__ == '__main__':
    main(sys.argv[1])
