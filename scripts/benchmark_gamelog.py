"""Read-only benchmark comparing legacy vs pure-Python ciphertext vs C AVX2+GFNI Client.log scanning.

Never modifies game logs and never prints raw log lines or sensitive values.
"""
import argparse
import os
import re
import statistics
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.coco import gamelog_accel
from src.coco.gacha import source as gacha_source
from src.coco.recorder import gamelog as g
from src.coco.thread_priority import ecore_topology, pin_background_thread_to_ecores


def legacy_scan(raw, pattern, is_xor):
    dec = raw.translate(g._XOR) if is_xor else raw
    out = []
    for line in dec.split(b'\n'):
        if len(line) < 26 or line[0] != 0x5B or line[24] != 0x5D:
            continue
        stamp = line[1:24]
        if b'[C#]' in line and pattern.search(line) and gamelog_accel.valid_stamp(stamp):
            out.append((stamp.decode('ascii'), line.decode('utf-8', 'replace').removesuffix('\r')))
    return out


def legacy_gacha_scan(raw, is_xor):
    data = raw.translate(g._XOR) if is_xor else raw
    return data.rfind(gacha_source.LINK_NEEDLE)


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


def benchmark_hub(plain, samples=5):
    """Exercise the real watcher, parser, snapshot and two queues without accessing game files."""
    from src.coco.gamelog_hub import GameLogHub

    def wait_for(check):
        deadline = time.monotonic() + 2
        while not check():
            if time.monotonic() >= deadline:
                raise TimeoutError('No Hub progress for two seconds')
            time.sleep(0.0005)

    def encode(text):
        data = text.encode('utf-8')
        return data if plain else data.translate(g._XOR_ENC)

    print(f'\n--- Hub synthetic latency ({samples} writes per delay, milliseconds) ---')
    with tempfile.TemporaryDirectory(prefix='echodesk-hub-') as folder:
        path = Path(folder) / g.LOG_NAME
        path.write_bytes(encode('Log file open\r\n'))
        hub = GameLogHub(folder)
        keybar = hub.subscribe()
        recorder = hub.subscribe(include_lines=True, include_events=False, replay_only=True)
        hub.set_combat_active(True, ttl=60)
        hub.start()
        try:
            wait_for(lambda: hub.status()['ready'])
            expected = 0
            with path.open('ab') as writer:
                for delay in (50, 200, 500):
                    total, flush, publish = [], [], []
                    for _ in range(samples):
                        expected += 1
                        started = time.monotonic()
                        data = encode(f'[{g.epoch_stamp(time.time())}][C#] 开始切换角色 [CreatureDataId: {expected}]\r\n')
                        time.sleep(delay / 1000)
                        writer.write(data)
                        writer.flush()
                        sent = time.monotonic()
                        wait_for(lambda: hub.snapshot().last_swap_to_eid == expected)
                        arrived = time.monotonic()
                        event = hub.snapshot().history[-1]
                        total.append(1000 * (arrived - started))
                        flush.append(1000 * (arrived - sent))
                        publish.append(1000 * (event['published'] - event['seen']))
                    print(f'{delay:3d} ms: total median={statistics.median(total):.2f}, '
                          f'flush → snapshot median={statistics.median(flush):.2f}, max={max(flush):.2f}, '
                          f'read → publish median={statistics.median(publish):.3f}')
            # Snapshot publication can precede delivery to the last subscriber.
            end = time.monotonic() + 1
            events, rows = [], []
            while time.monotonic() < end:
                events.extend(keybar.drain()[0])
                rows.extend(recorder.drain_lines())
                if len(events) >= expected and len(rows) >= expected:
                    break
                time.sleep(.001)
            assert [event['w'] for event in events] == list(range(1, expected + 1))
            assert len(rows) == expected and not (recorder.dropped or recorder.gap)
            print(f"Delivered {len(events)} events, {len(rows)} replay lines. E-Core pin: {hub.status()['ecore_pinned']}")
        finally:
            keybar.close()
            recorder.close()
            hub.stop()


def benchmark_backlog():
    """Measure retained Python memory with two deliberately stalled consumers."""
    import tracemalloc
    from src.coco.gamelog_hub import GameLogHub, HISTORY_LIMIT

    hub = GameLogHub()
    keybar = hub.subscribe()
    replay = hub.subscribe(include_events=False, include_lines=True, replay_only=True, maxlen=65536)
    parser = g._Parser(0, live_signals=True)
    stamp = g.epoch_stamp(time.time())
    hub._state.apply([], time.time(), {1: dict(kind='Player', bp='Anna')}, time.monotonic())
    tracemalloc.start()
    try:
        for batch in range(1200):
            lines = []
            for eid in range(100 * batch + 10, 100 * batch + 110):
                text = (f'[Skill][EntityId:{eid}:Monster:BP_MB1TestBossMd10011_C_{2000000000 + eid}] '
                        'BaseSkillComponent.BeginSkill [技能Id: 90][技能名: 测试][技能目标: null][原因: AI]')
                parser.feed(stamp, text)
                lines.append((stamp, text))
            hub._state.apply(parser.events, time.time(), parser.actor_updates, time.monotonic())
            hub._snapshot = hub._state.copy_snapshot()
            hub._publish(parser.events, time.time(), lines)
            parser.events, parser.actor_updates = [], {}
            parser.trim_history()
            if batch in (99, 699, 1199):
                current, peak = tracemalloc.get_traced_memory()
                print(f'{(batch + 1) * 100} entities: parser={len(parser.actors)}, '
                      f'snapshot={len(hub.snapshot().actors)}, history={len(hub.snapshot().history)}, '
                      f'queued={len(keybar._events)}/{len(replay._lines)}, dropped={keybar.dropped}/{replay.dropped}, '
                      f'Python heap current/peak={current / 2**20:.1f}/{peak / 2**20:.1f} MiB')
        assert len(hub.snapshot().actors) == 1 and len(hub.snapshot().history) == HISTORY_LIMIT
        assert max(len(parser.actors), len(parser._full_names)) <= g.LIVE_HISTORY_LIMIT
        assert keybar.dropped == 120000 - 4096 and replay.dropped == 120000 - 65536
    finally:
        tracemalloc.stop()
        keybar.close()
        replay.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--synthetic', action='store_true', help='Do not look up or access game files')
    parser.add_argument('--plain', action='store_true', help='Use synthetic plaintext')
    parser.add_argument('--latency', action='store_true', help='Test the live Hub using temporary synthetic logs only')
    parser.add_argument('--stress', action='store_true', help='Simulate 120,000 entities and stalled subscribers')
    args = parser.parse_args()
    if args.stress:
        return benchmark_backlog()
    if args.latency:
        return benchmark_hub(args.plain)
    info = gamelog_accel.engine_info()
    label = info['name']
    topo = ecore_topology()
    print(f"Engine: {info['label']} (native={info['native']}, avx2={info['avx2']}, gfni={info['gfni']})")
    print(f"CPU Topology: total={topo['total_cores']}, hybrid={topo['hybrid']}, ecores={topo['ecore_count']}")

    sample_path = None if args.synthetic or args.plain else find_real_sample()
    if sample_path:
        with g._open_shared(sample_path) as f:
            raw = f.read()
        mode = g.log_format(raw[:64])
        source_label = f'Real log ({os.path.basename(sample_path)}, {len(raw) / 1048576:.2f} MiB, mode={mode})'
    else:
        noise = b'[2026.12.28-18.00.00:123][120][GameThread]LogTemp: Display: typical ue4 line padding 0123456789abcdef\r\n'
        hit = '[2026.12.28-18.00.00:456][120][GameThread]Sharphereal: Display: [C#][7][Info][CombatInfo][WCL][7] [Skill][EntityId:101:Player:BP_Alpha_C_1] BaseSkillComponent.BeginSkillAsync [技能Id: 11][技能名: 普攻1][原因: PostProcessInput]\r\n'.encode('utf-8')
        live = b'[2026.12.28-18.00.00:789][120][GameThread]Sharphereal: Display: [C#] NotifyInFight: True\r\n'
        raw = (noise * 120 + hit + live) * 1000
        mode = 'plain' if args.plain else 'xor'
        if mode == 'xor':
            raw = raw.translate(g._XOR_ENC)
        source_label = f'Synthetic log ({len(raw) / 1048576:.2f} MiB, mode={mode})'

    print(f'Sample: {source_label}')
    is_xor = mode == 'xor'
    size_mb = len(raw) / 1048576.0

    if is_xor:
        print('\n--- 1. Full-Buffer Decrypt Throughput ---')
        m_py, _, _ = bench(lambda: raw.translate(g._XOR))
        print(f'  Python bytes.translate : {m_py:6.2f} ms ({size_mb / (m_py / 1000):6.1f} MiB/s)')
        if info['native']:
            for name, fm in (('C Scalar', 1), ('C AVX2', 2), ('C GFNI', 3)):
                if (fm == 2 and not info['avx2']) or (fm == 3 and not info['gfni']):
                    continue
                m_c, _, _ = bench(lambda fm=fm: gamelog_accel.decrypt_bytes(raw, force_mode=fm))
                print(f'  {name:22s} : {m_c:6.2f} ms ({size_mb / (m_c / 1000):6.1f} MiB/s)')

    print(f'\n--- 2. Replay Filter ({len(g._WANTED_NEEDLES)} needles) ---')
    m_leg, p95_leg, r_leg = bench(lambda: legacy_scan(raw, g._WANTED, is_xor))
    m_pyc, p95_pyc, r_pyc = bench(lambda: gamelog_accel.filter_chunk(raw, g._WANTED_NEEDLES, is_xor=is_xor, use_native=False))
    m_nat, p95_nat, r_nat = bench(lambda: gamelog_accel.filter_chunk(raw, g._WANTED_NEEDLES, is_xor=is_xor, use_native=True))
    print(f'  Legacy translate+split : median={m_leg:6.2f} ms, p95={p95_leg:6.2f} ms (hits={len(r_leg)})')
    print(f'  Pure-Py cipher-regex   : median={m_pyc:6.2f} ms, p95={p95_pyc:6.2f} ms (hits={len(r_pyc[0])})')
    print(f'  {label:22s} : median={m_nat:6.2f} ms, p95={p95_nat:6.2f} ms (hits={len(r_nat[0])}, speedup={m_leg / m_nat:.1f}x)')
    assert r_nat == r_pyc and r_nat[0] == r_leg, 'Replay filter parity mismatch'

    print(f'\n--- 3. Live Filter ({len(g._LIVE_NEEDLES)} needles, 64 KiB incremental tick) ---')
    live_pattern = re.compile(b'|'.join(map(re.escape, g._LIVE_NEEDLES)))
    chunk_64k = raw[-65536:]
    m_l20, _, r_l20 = bench(lambda: gamelog_accel.filter_chunk(raw, g._LIVE_NEEDLES, is_xor=is_xor, use_native=True))
    m_l64_leg, _, r_l64_leg = bench(lambda: legacy_scan(chunk_64k, live_pattern, is_xor), rounds=31)
    m_l64_nat, p95_l64_nat, r_l64 = bench(lambda: gamelog_accel.filter_chunk(chunk_64k, g._LIVE_NEEDLES, is_xor=is_xor, use_native=True), rounds=31)
    assert r_l64[0] == r_l64_leg, 'Live filter parity mismatch'
    print(f'  Full live filter       : median={m_l20:6.2f} ms (hits={len(r_l20[0])})')
    print(f'  64 KiB legacy scan     : median={m_l64_leg * 1000:6.1f} us')
    print(f'  64 KiB {label:14s}  : median={m_l64_nat * 1000:6.1f} us, p95={p95_l64_nat * 1000:6.1f} us (hits={len(r_l64[0])}, speedup={m_l64_leg / m_l64_nat:.1f}x)')

    # 4. Gacha reverse search
    print('\n--- 4. Gacha Reverse Search ---')
    m_g_leg, _, legacy_pos = bench(lambda: legacy_gacha_scan(raw, is_xor))
    m_g_nat, _, pos = bench(lambda: gamelog_accel.rfind_ciphertext(raw, gacha_source.LINK_NEEDLE, is_xor=is_xor, use_native=True))
    assert pos == legacy_pos, 'Reverse lookup mismatch'
    print(f'  Reference rfind        : median={m_g_leg:6.2f} ms')
    print(f'  {label:22s} : median={m_g_nat:6.2f} ms (speedup={m_g_leg / max(m_g_nat, 1e-6):.1f}x, found={pos >= 0})')

    print('\n--- 5. Two concurrent readers (same total work, includes Python parsing) ---')

    def worker():
        return len(gamelog_accel.filter_chunk(raw, g._LIVE_NEEDLES, is_xor=is_xor)[0])

    with ThreadPoolExecutor(2, initializer=pin_background_thread_to_ecores) as executor:
        def serial():
            return [executor.submit(worker).result() for _ in range(2)]

        def concurrent():
            jobs = [executor.submit(worker) for _ in range(2)]
            return [job.result() for job in jobs]

        sequential, _, seq_hits = bench(serial)
        parallel, _, par_hits = bench(concurrent)
        assert seq_hits == par_hits == [len(r_l20[0])] * 2
        print(f'  Pair median: serial={sequential:.2f} ms, concurrent={parallel:.2f} ms ({sequential / parallel:.2f}x)')


if __name__ == '__main__':
    main()
