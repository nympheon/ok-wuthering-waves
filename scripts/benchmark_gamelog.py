"""Read-only benchmark comparing legacy vs pure-Python ciphertext vs C AVX2+GFNI Client.log scanning.

Never modifies game logs and never prints raw log lines or sensitive values.
"""
import mmap
import os
import re
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.coco import gamelog_accel
from src.coco.gacha import source as gacha_source
from src.coco.recorder import gamelog as g
from src.coco.thread_priority import ecore_topology, pin_background_thread_to_ecores


def legacy_scan_xor(raw, start_b=b'0', end_b=b'9'):
    dec = raw.translate(g._XOR)
    out = []
    for line in dec.split(b'\n'):
        if len(line) < 26 or line[0] != 0x5B or line[24] != 0x5D:
            continue
        stamp = line[1:24]
        if start_b <= stamp <= end_b and b'[C#]' in line and g._WANTED.search(line):
            out.append((stamp.decode('ascii'), line.decode('utf-8', 'replace').rstrip('\r')))
    return out


def legacy_gacha_scan(raw):
    data = raw.translate(g._XOR)
    return gacha_source.RECORD_LINK.findall(data)


def find_real_sample():
    candidates = []
    folder = g.find_log_dir()
    if not folder:
        try:
            import json
            dev = json.loads((ROOT / 'configs' / 'devices.json').read_text(encoding='utf-8'))
            folder = g.log_dir_from_exe(dev.get('pc_full_path'))
        except Exception:
            folder = None
    if folder and os.path.isdir(folder):
        for e in os.scandir(folder):
            if e.name == g.LOG_NAME or g.BACKUP_RE.match(e.name):
                st = e.stat()
                candidates.append((st.st_size, st.st_mtime, e.path))
    if not candidates:
        return None
    # Pick largest (typically 20.00 MB) real log
    candidates.sort(reverse=True)
    return candidates[0][2]


def bench(fn, rounds=7):
    # Warmup
    res = fn()
    times = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        res = fn()
        times.append((time.perf_counter() - t0) * 1000.0)
    times.sort()
    return statistics.median(times), times[int(len(times) * 0.95)], res


def main():
    info = gamelog_accel.engine_info()
    topo = ecore_topology()
    print(f"Engine: {info['label']} (native={info['native']}, avx2={info['avx2']}, gfni={info['gfni']})")
    print(f"CPU Topology: total={topo['total_cores']}, hybrid={topo['hybrid']}, ecores={topo['ecore_count']}")

    sample_path = find_real_sample()
    if sample_path:
        with g._open_shared(sample_path) as f:
            raw = f.read()
        mode = g.log_format(raw[:64])
        source_label = f'Real log ({os.path.basename(sample_path)}, {len(raw) / 1048576:.2f} MB, mode={mode})'
    else:
        noise = b'[2026.12.28-18.00.00:123][120][GameThread]LogTemp: Display: typical ue4 line padding 0123456789abcdef\r\n'
        hit = '[2026.12.28-18.00.00:456][120][GameThread]Sharphereal: Display: [C#][7][Info][CombatInfo][WCL][7] [Skill][EntityId:101:Player:BP_Alpha_C_1] BaseSkillComponent.BeginSkillAsync [技能Id: 11][技能名: 普攻1][原因: PostProcessInput]\r\n'.encode('utf-8')
        raw = gamelog_accel.encrypt_bytes((noise * 120 + hit) * 1000)
        mode = 'xor'
        source_label = f'Synthetic log ({len(raw) / 1048576:.2f} MB, mode=xor)'

    print(f'Sample: {source_label}')
    is_xor = mode == 'xor'
    size_mb = len(raw) / 1048576.0

    # 1. Full 20MB decrypt throughput (bytes.translate vs Scalar vs AVX2 vs GFNI)
    if is_xor:
        print('\n--- 1. Full-Buffer Decrypt Throughput ---')
        m_py, _, _ = bench(lambda: raw.translate(g._XOR))
        print(f'  Python bytes.translate : {m_py:6.2f} ms ({size_mb / (m_py / 1000):6.1f} MB/s)')
        if info['native']:
            for name, fm in (('C Scalar', 1), ('C AVX2', 2), ('C GFNI', 3)):
                m_c, _, _ = bench(lambda fm=fm: gamelog_accel.decrypt_bytes(raw, force_mode=fm))
                print(f'  {name:22s} : {m_c:6.2f} ms ({size_mb / (m_c / 1000):6.1f} MB/s)')

    # 2. Full 20MB replay filter (9 needles)
    print('\n--- 2. Full-Log Replay Filter (9 needles) ---')
    m_leg, p95_leg, r_leg = bench(lambda: legacy_scan_xor(raw) if is_xor else legacy_scan_xor(raw.translate(g._XOR_ENC)))
    m_pyc, p95_pyc, r_pyc = bench(lambda: gamelog_accel.filter_chunk(raw, g._WANTED_NEEDLES, is_xor=is_xor, use_native=False))
    m_nat, p95_nat, r_nat = bench(lambda: gamelog_accel.filter_chunk(raw, g._WANTED_NEEDLES, is_xor=is_xor, use_native=True))
    print(f'  Legacy translate+split : median={m_leg:6.2f} ms, p95={p95_leg:6.2f} ms (hits={len(r_leg)})')
    print(f'  Pure-Py cipher-regex   : median={m_pyc:6.2f} ms, p95={p95_pyc:6.2f} ms (hits={len(r_pyc[0])})')
    print(f'  Native AVX2+GFNI Teddy : median={m_nat:6.2f} ms, p95={p95_nat:6.2f} ms (hits={len(r_nat[0])}, speedup={m_leg / m_nat:.1f}x)')
    assert r_nat[0] == r_pyc[0], 'Native vs Python filter parity mismatch!'

    # 3. Full 20MB live-signals filter (37 needles) & 64KB incremental live tick
    print('\n--- 3. Live-Signals Filter (37 needles, 64KB incremental tick) ---')
    chunk_64k = raw[-65536:]
    m_l20, _, r_l20 = bench(lambda: gamelog_accel.filter_chunk(raw, g._LIVE_NEEDLES, is_xor=is_xor, use_native=True))
    m_l64_leg, _, _ = bench(lambda: legacy_scan_xor(chunk_64k), rounds=31)
    m_l64_nat, p95_l64_nat, r_l64 = bench(lambda: gamelog_accel.filter_chunk(chunk_64k, g._LIVE_NEEDLES, is_xor=is_xor, use_native=True), rounds=31)
    print(f'  20MB all-live-signals  : median={m_l20:6.2f} ms (hits={len(r_l20[0])})')
    print(f'  64KB legacy scan       : median={m_l64_leg * 1000:6.1f} us')
    print(f'  64KB native live scan  : median={m_l64_nat * 1000:6.1f} us, p95={p95_l64_nat * 1000:6.1f} us (hits={len(r_l64[0])}, speedup={m_l64_leg / m_l64_nat:.1f}x)')

    # 4. Gacha reverse search
    print('\n--- 4. Gacha Reverse Search (20MB) ---')
    m_g_leg, _, _ = bench(lambda: legacy_gacha_scan(raw))
    m_g_nat, _, pos = bench(lambda: gamelog_accel.rfind_ciphertext(raw, gacha_source.LINK_NEEDLE, is_xor=is_xor, use_native=True))
    print(f'  Legacy decrypt+findall : median={m_g_leg:6.2f} ms')
    print(f'  Native cipher rfind    : median={m_g_nat:6.2f} ms (speedup={m_g_leg / max(m_g_nat, 1e-6):.1f}x, found={pos >= 0})')

    # 5. E-Core thread GIL-free concurrency check
    print('\n--- 5. E-Core Background Pin & GIL-Free Check ---')
    pin_result = {}
    def worker():
        pin_result.update(pin_background_thread_to_ecores())
        for _ in range(10):
            gamelog_accel.filter_chunk(raw, g._LIVE_NEEDLES, is_xor=is_xor, use_native=True)
    t = threading.Thread(target=worker)
    t.start()
    t.join()
    print(f'  Worker E-Core pin      : {pin_result}')


if __name__ == '__main__':
    main()
