"""Server local pentru vizualizarea inregistrarilor Dahua/HCVR (.dav).

Nu modifica si nu sterge nimic din folderul cu inregistrari: doar citeste .dav-urile
si le reimpacheteaza in memorie ca MP4 (fara recodare), ca sa le poata reda browserul.
"""
import array
import bisect
import collections
import datetime as dt
import hmac
import html
import http.cookies
import http.server
import ipaddress
import itertools
import json
import mmap
import os
import re
import secrets
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.dirname(HERE)  # folderul in care sta playerul
ROOT = HOME  # folderul cu inregistrari, ales din pagina
FOLDER_FILE = os.path.join(HERE, 'folder.txt')
PORTS = range(18473, 18483)
NAME = re.compile(r'ch(\d+)_\w+?_(\d{14})_(\d{14})\.dav$', re.I)
HEAD = struct.Struct('<4sBBBBIIIHBB')  # antet DHAV, 24 bytes
VIDEO = (0xFD, 0xFC, 0xFE)
EPOCH = dt.datetime(1970, 1, 1)

clips = {}  # id -> (camera, sursa, inceput, sfarsit), in ordinea orei pe fiecare camera
clips_lock = threading.Lock()


def ms(d):
    return int((d - EPOCH).total_seconds() * 1000)


def dav_date(x):
    return dt.datetime(2000 + (x >> 26), x >> 22 & 15, x >> 17 & 31, x >> 12 & 31, x >> 6 & 63, x & 63)


# ---------- index ----------
start_cache = {}


def real_start(path, size, fallback):
    """Ora primului cadru (DVR-ul inregistreaza cateva secunde inainte de eveniment)."""
    key = (path, size)
    if key not in start_cache:
        value = fallback
        try:
            with open(path, 'rb') as f:
                head = f.read(4096)
            p = head.find(b'DHAV')
            if p >= 0:
                d = dav_date(HEAD.unpack_from(head, p)[7])
                if abs((d - fallback).total_seconds()) < 60:
                    value = d
        except (OSError, ValueError, struct.error):
            pass
        start_cache[key] = value
    return start_cache[key]


def read_source(src):
    """Sursa e un fisier intreg (calea) sau o bucata din el: (cale, primul octet, ultimul)."""
    path, begin, end = src if isinstance(src, tuple) else (src, 0, None)
    with open(path, 'rb') as f:
        f.seek(begin)
        return f.read() if end is None else f.read(end - begin)


piece_cache = {}
PIECE_FILE = os.path.join(HERE, 'fisiere-citite.json')  # ca sa nu recitim tot la fiecare pornire


def load_pieces():
    try:
        with open(PIECE_FILE, encoding='utf-8') as f:
            for path, size, channel, parts in json.load(f):
                piece_cache[path, size] = channel, [tuple(p) for p in parts]
    except (OSError, ValueError, TypeError):
        piece_cache.clear()


def save_pieces():
    try:
        with open(PIECE_FILE + '.tmp', 'w', encoding='utf-8') as f:
            json.dump([[*k, *v] for k, v in list(piece_cache.items())], f)
        os.replace(PIECE_FILE + '.tmp', PIECE_FILE)
    except OSError:
        pass  # doar o economie de timp


def pieces(path, size):
    """Un .dav fara ora in nume poate avea pauze in el: (canalul, [(inceput, sfarsit, primul octet, ultimul)]).
    Orele vin din cadre; bucatile lungi se taie la 5 minute, ca sa se incarce repede."""
    key = path, size
    if key not in piece_cache:
        out, last, channel = [], None, 0
        with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            p = data.find(b'DHAV')
            while 0 <= p and p + 24 <= len(data):
                magic, typ, _, chan, _, _, length, date, stamp, _, _ = HEAD.unpack_from(data, p)
                if magic != b'DHAV' or length < 32 or p + length > len(data):
                    p = data.find(b'DHAV', p + 4)
                    continue
                if typ in VIDEO:
                    now = ms(dav_date(date))
                    # contorul de milisecunde o ia de la capat la 65 s, deci pauzele se vad si dupa ora
                    if last is None or typ == 0xFD and (now - last[0] > 3000 or now < last[0]):
                        out.append([now, now, p, p])
                    else:
                        step = (stamp - last[1]) & 0xFFFF
                        out[-1][1] += step if step < 60000 else 0
                        if typ == 0xFD and out[-1][1] - out[-1][0] >= 300000:
                            out.append([out[-1][1], out[-1][1], p, p])
                    last = now, stamp
                    channel = chan
                if out:
                    out[-1][3] = p + length
                p += length
        # o bucata lipita de urmatoarea se termina exact unde incepe aceea
        ends = [b[0] if b[0] == a[1] else max(a[1] + 67, a[0] + 1000) for a, b in zip(out, out[1:] + [[None]])]
        piece_cache[key] = channel, [(s, e, i, j) for (s, _, i, j), e in zip(out, ends)]
    return piece_cache[key]


def build_index(root=None):
    """Camerele din folder. Cu root: incearca alt folder si trece pe el doar daca are inregistrari."""
    global ROOT
    root = root or ROOT
    best = {}
    loose = []  # fisiere fara camera si ora in nume
    names = {}
    total = 0
    known = len(piece_cache)
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if os.path.join(folder, d) != HERE]
        for name in files:
            m = NAME.search(name)
            path = os.path.join(folder, name)
            if not m:
                if name.lower().endswith('.dav'):
                    try:
                        loose.append((folder, path, *pieces(path, os.path.getsize(path))))
                    except (OSError, ValueError):
                        pass
                continue
            try:
                size = os.path.getsize(path)
                s = dt.datetime.strptime(m[2], '%Y%m%d%H%M%S')
                e = dt.datetime.strptime(m[3], '%Y%m%d%H%M%S')
            except (OSError, ValueError):
                continue
            total += 1
            key = (m[1], m[2])
            # acelasi clip in mai multe foldere: pastram varianta cea mai completa
            if key not in best or size > best[key][0]:
                best[key] = (size, path, s, e)
    if len(piece_cache) > known:
        save_pieces()
    # camera fisierelor fara nume: folderul in care stau, altfel canalul scris de DVR in fisier
    numbered = {ch for ch, _ in best}
    channels = collections.defaultdict(set)
    for folder, _, channel, _ in loose:
        channels[folder].add(channel)
    for folder, path, channel, parts in loose:
        title = os.path.basename(folder)
        if folder == root or len(channels[folder]) > 1:
            title = f'Camera {channel + 1}' + ('' if folder == root else ' ' + title)
            if folder == root and str(channel + 1) in numbered:
                title += ' (alt DVR)'
        elif title.isdigit():
            title = 'Camera ' + title
        plain = title[7:] if title.lower().startswith('camera ') else title
        ch = re.sub(r'[^A-Za-z0-9]+', '-', unicodedata.normalize('NFKD', plain).encode('ascii', 'ignore').decode()).strip('-') or 'x'
        names[ch] = title
        for s, e, i, j in parts:
            total += 1
            key = ch, (EPOCH + dt.timedelta(milliseconds=s)).strftime('%Y%m%d%H%M%S')
            if key not in best or j - i > best[key][0]:
                best[key] = (j - i, (path, i, j), s, e)
    cams = collections.defaultdict(list)
    found = {}
    for (ch, start), (size, src, s, e) in sorted(best.items(), key=lambda x: x[0]):
        cid = f'{ch}_{start}'
        path = src
        if isinstance(src, tuple):
            path = src[0]
        else:
            s = ms(real_start(path, size, s))
            e = max(ms(e), s + 1000)
        found[cid] = ch, src, s, e
        cams[ch].append({'id': cid, 's': s, 'e': e, 'size': size,
                         'file': os.path.relpath(path, root)})
    if not found and root != ROOT:
        return None
    ROOT = root
    with clips_lock:
        clips.clear()
        clips.update(found)
    return {'cams': [{'ch': int(ch) if ch.isdigit() else ch, 'name': names.get(ch, 'Camera ' + ch), 'clips': c}
                     for ch, c in sorted(cams.items(), key=lambda x: (int((re.match(r'\d+', x[0]) or ['999'])[0]), x[0]))],
            'files': total, 'unique': len(best), 'root': ROOT, 'home': ROOT == HOME}


# ---------- alegerea folderului ----------
folder_lock = threading.Lock()
PICKER = """
import sys, tkinter, tkinter.filedialog as d
r = tkinter.Tk(); r.withdraw(); r.attributes('-topmost', True); r.focus_force()
p = d.askdirectory(parent=r, initialdir=sys.argv[1], title='Alege folderul cu inregistrari (.dav)', mustexist=True)
sys.stdout.buffer.write((p or '').encode('utf-8'))
"""


def pick_folder():
    """Fereastra Windows de ales folder, in alt proces ca sa nu blocheze playerul."""
    r = subprocess.run([sys.executable, '-c', PICKER, ROOT], capture_output=True,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if r.returncode:
        raise OSError('nu am putut deschide fereastra de ales folder')
    return r.stdout.decode('utf-8')


def choose_folder():
    if not folder_lock.acquire(blocking=False):
        return {'error': 'Fereastra de ales folder e deja deschisa.'}
    try:
        path = pick_folder()
        if not path:
            return {'cancelled': True}
        path = os.path.normpath(path)
        if build_index(path) is None:
            return {'error': f'Nu am gasit inregistrari .dav in {path}'}
        with open(FOLDER_FILE, 'w', encoding='utf-8') as f:
            f.write(path + '\n')
        return {'root': path}
    finally:
        folder_lock.release()


# ---------- DAV -> MP4 ----------
def frames(data):
    p = data.find(b'DHAV')
    n = len(data)
    while 0 <= p and p + 24 <= n:
        magic, typ, _, _, _, _, length, date, stamp, ext, _ = HEAD.unpack_from(data, p)
        if magic != b'DHAV' or length < 32 or p + length > n:
            p = data.find(b'DHAV', p + 4)
            continue
        if typ in VIDEO:
            yield typ, stamp, data[p + 24 + ext:p + length - 8]
        p += length


def nals(payload):
    for part in payload.split(b'\0\0\1')[1:]:
        part = part.rstrip(b'\0')
        if part:
            yield part


def box(kind, *parts):
    body = b''.join(parts)
    return struct.pack('>I4s', len(body) + 8, kind) + body


def full(kind, *parts, flags=0):
    return box(kind, struct.pack('>I', flags), *parts)


class Bits:
    def __init__(self, data):
        data = data.replace(b'\0\0\3', b'\0\0')
        self.v = int.from_bytes(data, 'big')
        self.n = len(data) * 8
        self.p = 0

    def u(self, k):
        self.p += k
        return self.v >> (self.n - self.p) & ((1 << k) - 1)

    def ue(self):
        z = 0
        while not self.u(1):
            z += 1
        return (1 << z) - 1 + (self.u(z) if z else 0)

    def se(self):
        k = self.ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)


def sps_size(sps):
    b = Bits(sps[1:])
    profile = b.u(8)
    b.u(16)
    b.ue()
    chroma = 1
    if profile in (100, 110, 122, 244, 44, 83, 86, 118, 128):
        chroma = b.ue()
        if chroma == 3:
            b.u(1)
        b.ue(), b.ue(), b.u(1)
        if b.u(1):
            for i in range(8 if chroma != 3 else 12):
                if b.u(1):
                    last = nxt = 8
                    for _ in range(16 if i < 6 else 64):
                        if nxt:
                            nxt = (last + b.se()) % 256
                        last = nxt or last
    b.ue()
    poc = b.ue()
    if poc == 0:
        b.ue()
    elif poc == 1:
        b.u(1), b.se(), b.se()
        for _ in range(b.ue()):
            b.se()
    b.ue(), b.u(1)
    w = (b.ue() + 1) * 16
    h = b.ue() + 1
    frame_only = b.u(1)
    h *= 16 * (2 - frame_only)
    if not frame_only:
        b.u(1)
    b.u(1)
    if b.u(1):
        left, right, top, bottom = b.ue(), b.ue(), b.ue(), b.ue()
        cx, cy = {0: (1, 1), 1: (2, 2), 2: (2, 1), 3: (1, 1)}[chroma]
        w -= (left + right) * cx
        h -= (top + bottom) * cy * (2 - frame_only)
    return w, h


def wide_sps(sps, b, sublayers):
    """SPS-ul H.265 cu proportia pixelilor 16:11 (b e dupa adancimea de culoare). Unele playere o citesc doar de aici."""
    poc = b.ue() + 4
    for _ in range(1 if not b.u(1) else sublayers + 1):
        b.ue(), b.ue(), b.ue()
    for _ in range(6):
        b.ue()
    if b.u(1):
        return sps  # liste de scalare proprii: nu le descifram, ramane doar indicatia din MP4
    b.u(2)
    if b.u(1):
        b.u(8), b.ue(), b.ue(), b.u(1)
    count = []
    for i in range(b.ue()):
        if i and b.u(1):
            b.u(1), b.ue()
            used = 0
            for _ in range(count[-1] + 1):
                if b.u(1) or b.u(1):
                    used += 1
            count.append(used)
        else:
            count.append(b.ue() + b.ue())
            for _ in range(count[-1]):
                b.ue(), b.u(1)
    if b.u(1):
        for _ in range(b.ue()):
            b.u(poc), b.u(1)
    b.u(2)
    bits = f'{b.v:0{b.n}b}'
    at = b.p
    if b.u(1):
        if b.u(1) and b.u(8) == 255:
            b.u(32)
        rest = bits[b.p:]
    else:
        rest = '0' * 9 + bits[b.p:]
    bits = (bits[:at] + '11' + f'{4:08b}' + rest).rstrip('0')  # 4 = 16:11
    bits += '0' * (-len(bits) % 8)
    raw = int(bits, 2).to_bytes(len(bits) // 8, 'big')
    return sps[:2] + re.sub(rb'\0\0(?=[\0-\3])', b'\0\0\3', raw)


def hevc_entry(vps, sps, pps):
    """Descrierea hvc1 (H.265)."""
    raw = sps[2:].replace(b'\0\0\3', b'\0\0')
    b = Bits(raw)
    b.u(4)
    layers, nested = b.u(3), b.u(1)
    b.u(96)
    if layers:
        flags = [b.u(2) for _ in range(8)][:layers]
        b.u(sum(88 * (f >> 1) + 8 * (f & 1) for f in flags))
    b.ue()
    chroma = b.ue()
    if chroma == 3:
        b.u(1)
    w, h = b.ue(), b.ue()
    if b.u(1):
        left, right, top, bottom = b.ue(), b.ue(), b.ue(), b.ue()
        w -= (left + right) * (2 if chroma in (1, 2) else 1)
        h -= (top + bottom) * (2 if chroma == 1 else 1)
    luma, color = b.ue(), b.ue()
    if w * 9 == h * 11:
        sps = wide_sps(sps, b, layers)
    hvcc = box(b'hvcC', b'\1' + raw[1:13] + b'\xf0\0\xfc' + bytes([0xFC | chroma, 0xF8 | luma, 0xF8 | color, 0, 0,
                                                                  layers + 1 << 3 | nested << 2 | 3, 3]),
               *(struct.pack('>BHH', 0x80 | t, 1, len(n)) + n for t, n in ((32, vps), (33, sps), (34, pps))))
    return visual(b'hvc1', w, h, hvcc)


def visual(kind, w, h, config):
    if w * 9 == h * 11:  # fluxul secundar (352x288) e o imagine 16:9 turtita: spunem playerelor cum o arata
        config += box(b'pasp', struct.pack('>II', 16, 11))
    return box(kind, bytes(6), struct.pack('>H', 1), bytes(16), struct.pack('>HH', w, h),
               struct.pack('>IIIH', 0x480000, 0x480000, 0, 1), bytes(32), struct.pack('>Hh', 24, -1), config)


def read_video(data):
    """Imaginile dintr-un .dav: (descrierea avc1/hvc1, cadrele, durata fiecaruia in ms, pozitiile cadrelor-cheie)."""
    vps = sps = pps = hevc = None
    samples, stamps, keys = [], [], []
    for _, stamp, payload in frames(data):
        out, key = [], False
        for nal in nals(payload):
            if hevc is None:
                hevc = nal[0] in (0x40, 0x42) and nal[1:2] == b'\1'  # H.265 incepe cu VPS
            t = nal[0] >> 1 & 63 if hevc else nal[0] & 31
            if t == (33 if hevc else 7):
                sps = sps or nal
            elif t == (34 if hevc else 8):
                pps = pps or nal
            elif hevc and t == 32:
                vps = vps or nal
            elif t < 32 if hevc else 1 <= t <= 5:
                key = key or (16 <= t <= 21 if hevc else t == 5)
                out.append(struct.pack('>I', len(nal)))
                out.append(nal)
        if not out or not sps or not pps or (not samples and not key):
            continue
        if key:
            keys.append(len(samples))
        samples.append(b''.join(out))
        stamps.append(stamp)
    if not samples:
        raise ValueError('fisierul nu contine video H.264 sau H.265')
    deltas = [(b - a) & 0xFFFF for a, b in zip(stamps, stamps[1:])]
    usual = int(statistics.median(deltas)) if deltas else 67
    deltas = [d if d < 60000 else usual for d in deltas] + [usual]

    if hevc:
        return hevc_entry(vps, sps, pps), samples, deltas, keys
    w, h = sps_size(sps)
    avcc = box(b'avcC', b'\1' + sps[1:4] + b'\xff\xe1' + struct.pack('>H', len(sps)) + sps
               + b'\1' + struct.pack('>H', len(pps)) + pps)
    avc1 = visual(b'avc1', w, h, avcc)
    return avc1, samples, deltas, keys


def mp4_head(avc1, sizes, deltas, keys, chunks):
    """Tot ce sta inaintea imaginilor intr-un MP4; chunks = cate cadre are fiecare bucata lipita."""
    w, h = struct.unpack_from('>HH', avc1, 32)
    if w * 9 == h * 11:
        w = h * 16 // 9
    total, data = sum(deltas), sum(sizes)
    runs = [(len(list(group)), d) for d, group in itertools.groupby(deltas)]
    ends = list(itertools.accumulate(sizes, initial=0))
    starts = [ends[i] for i in itertools.accumulate(chunks[:-1], initial=0)]
    matrix = struct.pack('>9I', 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
    ftyp = box(b'ftyp', b'isom\0\0\2\0isomiso2avc1mp41')

    def head(offset, big):
        stbl = box(
            b'stbl',
            full(b'stsd', struct.pack('>I', 1), avc1),
            full(b'stts', struct.pack('>I', len(runs)), *(struct.pack('>II', *r) for r in runs)),
            full(b'stss', struct.pack(f'>I{len(keys)}I', len(keys), *(k + 1 for k in keys))),
            full(b'stsc', struct.pack('>I', len(chunks)), *(struct.pack('>III', i, n, 1) for i, n in enumerate(chunks, 1))),
            full(b'stsz', struct.pack(f'>II{len(sizes)}I', 0, len(sizes), *sizes)),
            full(b'co64' if big else b'stco', struct.pack(f'>I{len(starts)}{"Q" if big else "I"}', len(starts),
                                                          *(offset + p for p in starts))))
        minf = box(b'minf', full(b'vmhd', bytes(8), flags=1),
                   box(b'dinf', full(b'dref', struct.pack('>I', 1), full(b'url ', flags=1))), stbl)
        mdia = box(b'mdia', full(b'mdhd', struct.pack('>IIIIHH', 0, 0, 1000, total, 0x55C4, 0)),
                   full(b'hdlr', bytes(4), b'vide', bytes(12), b'video\0'), minf)
        tkhd = full(b'tkhd', struct.pack('>IIIII', 0, 0, 1, 0, total), bytes(16), matrix,
                    struct.pack('>II', w << 16, h << 16), flags=3)
        mvhd = full(b'mvhd', struct.pack('>IIIIIH', 0, 0, 1000, total, 0x10000, 0x100), bytes(10),
                    matrix, bytes(24), struct.pack('>I', 2))
        mdat = struct.pack('>I4sQ', 1, b'mdat', data + 16) if big else struct.pack('>I4s', data + 8, b'mdat')
        return ftyp + box(b'moov', mvhd, box(b'trak', tkhd, mdia)) + mdat

    big = data + len(head(0, True)) > 0xFFFFFFFF  # peste 4 GB pozitiile nu mai incap pe 32 de biti
    return head(len(head(0, big)), big)


def to_mp4(data):
    avc1, samples, deltas, keys = read_video(data)
    return mp4_head(avc1, [*map(len, samples)], deltas, keys, [len(samples)]) + b''.join(samples)


# ---------- salvarea unei selectii ----------
probes = {}


def probe(path):
    """Ce trebuie stiut despre un .dav ca sa fie lipit intr-un MP4, fara imaginile propriu-zise."""
    key = path, os.path.getsize(path[0] if isinstance(path, tuple) else path)
    if key not in probes:
        avc1, samples, deltas, keys = read_video(read_source(path))
        probes[key] = avc1, array.array('I', map(len, samples)), array.array('I', deltas), array.array('I', keys)
    return probes[key]


def plan(chosen, a, b, skip):
    """Antetul MP4 pentru [a, b) si bucatile de copiat dupa el: (cale, primul cadru, ultimul, octeti)."""
    sizes, times, keys, chunks, cuts = [], [], [], [], []
    end, avc1 = 0, None
    for path, s, e in chosen:
        kind, clip_sizes, deltas, clip_keys = probe(path)
        if avc1 not in (None, kind):
            raise ValueError('inregistrarile au formate diferite, salveaza-le separat')
        avc1 = kind
        begin = max(s, a)
        base = end if skip else begin - a
        at = list(itertools.accumulate(deltas, initial=s))
        n = len(clip_sizes)
        first = max((i for i in clip_keys if at[i] <= begin), default=0)
        last = n if e <= b else bisect.bisect_left(at, b, 0, n)
        if last <= first:
            continue
        # taierea porneste de la cadrul-cheie dinainte; cadrele de dinaintea selectiei trec in cate 1 ms
        parts = [(first, last, [base + t - begin if t >= begin else 0 for t in at[first:last]])]
        if not times and base > 0:
            parts.insert(0, (first, first + 1, [0]))  # pauza la inceput: sta primul cadru
        for i, j, when in parts:
            keys += [len(sizes) + k - i for k in clip_keys if i <= k < j]
            sizes += clip_sizes[i:j]
            chunks.append(j - i)
            cuts.append((path, i, j, sum(clip_sizes[i:j])))
            for t in when:
                times.append(max(times[-1] + 1 if times else 0, t))
        end = times[-1] + at[last] - at[last - 1]
    if not sizes:
        raise ValueError('nu exista imagini in interval')
    if not skip:
        end = max(end, b - a)
    deltas = [y - x for x, y in zip(times, times[1:] + [end])]
    return mp4_head(avc1, sizes, deltas, keys, chunks), cuts


# ---------- miniaturi ----------
thumbs = {}
thumb_slots = threading.Semaphore(4)
try:
    import cv2
except ImportError:
    cv2 = None


def thumbnail(cid, path):
    """Cadrul-cheie de la mijlocul clipului, 320px. Necesita opencv; fara el, lista ramane fara poze."""
    if cid in thumbs:
        return thumbs[cid]
    if cv2 is None:
        return None
    with thumb_slots:
        data = read_source(path)
        keys = [p for t, _, p in frames(data) if t == 0xFD]
        if not keys:
            return None
        fd, tmp = tempfile.mkstemp(suffix='.h264')
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(keys[len(keys) // 2])
            cap = cv2.VideoCapture(tmp, cv2.CAP_FFMPEG)
            ok, img = cap.read()
            cap.release()
        finally:
            os.unlink(tmp)
        if not ok:
            return None
        img = cv2.resize(img, (320, 180), interpolation=cv2.INTER_AREA)
        thumbs[cid] = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 78])[1].tobytes()
        return thumbs[cid]


# ---------- acces din retea ----------
CODE_FILE = os.path.join(HERE, 'cod-acces.txt')
COOKIE = 'camere'
session = secrets.token_urlsafe(32)  # se schimba la fiecare pornire
login_lock = threading.Lock()
TAILSCALE = ipaddress.ip_network('100.64.0.0/10')


def access_code():
    """Codul cerut celorlalte calculatoare. Sterge fisierul si reporneste playerul ca sa primesti altul."""
    try:
        with open(CODE_FILE, encoding='ascii') as f:
            code = f.read().strip()
        if re.fullmatch(r'\d{8,}', code):
            return code
    except (OSError, ValueError):
        pass
    code = f'{secrets.randbelow(10 ** 8):08d}'
    with open(CODE_FILE, 'w', encoding='ascii') as f:
        f.write(code + '\n')
    return code


def lan_ip():
    """Adresa din reteaua locala (connect pe UDP doar alege ruta, nu trimite nimic)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(('192.0.2.1', 9))
            return s.getsockname()[0]
        except OSError:
            return None


LOGIN = """<!DOCTYPE html><html lang="ro"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Player camere</title><style>body{{background:#1b1d21;color:#dfe3e8;font:16px "Segoe UI",system-ui,sans-serif;display:grid;place-items:center;height:90vh;margin:0}}
form{{display:grid;gap:12px;width:260px}}input,button{{font:inherit;padding:10px;border-radius:5px;border:1px solid #3a3f47;background:#2e3238;color:inherit}}
button{{background:#2f9bff;border:0;color:#fff;cursor:pointer}}p{{margin:0;color:#ff7d7d;min-height:1.4em}}</style>
<form method="post" action="/login"><label for="c">Codul de acces</label>
<input id="c" name="cod" inputmode="numeric" autocomplete="off" autofocus required><button>Intra</button><p>{}</p></form></html>"""


# ---------- HTTP ----------
class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def send(self, body, kind, code=200, **headers):
        self.send_response(code)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        for k, v in headers.items():
            self.send_header(k.replace('_', '-'), v)
        self.end_headers()
        self.wfile.write(body)

    def export(self, query):
        """O camera pe un interval, ca un singur MP4, trimis pe masura ce e citit (oricat de mare)."""
        ch, a, b = query['ch'], int(query['a']), int(query['b'])
        with clips_lock:
            chosen = [(path, s, e) for c, path, s, e in clips.values() if c == ch and e > a and s < b]
        head, cuts = plan(chosen, a, b, query.get('skip') == '1')
        size = len(head) + sum(n for *_, n in cuts)
        if 'check' in query:
            return self.send(json.dumps({'size': size}).encode(), 'application/json', Cache_Control='no-store')
        day, start, stop = [(EPOCH + dt.timedelta(milliseconds=t)).strftime(f) for t, f in
                            ((a, '%d.%m.%Y'), (a, '%H-%M-%S'), (b, '%H-%M-%S'))]
        self.send_response(200)
        for k, v in (('Content-Type', 'video/mp4'), ('Content-Length', str(size)), ('Cache-Control', 'no-store'),
                     ('Content-Disposition', f'attachment; filename="camera{ch}_{day}_{start}_{stop}.mp4"')):
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(head)
            for path, i, j, n in cuts:
                part = b''.join(read_video(read_source(path))[1][i:j])
                if len(part) != n:
                    raise ValueError('fisierul s-a schimbat in timpul salvarii: ' + str(path))
                self.wfile.write(part)
        except Exception as err:  # antetul a plecat deja: inchidem legatura, ca browserul sa anunte descarcare esuata
            self.close_connection = True
            if not isinstance(err, (ConnectionError, TimeoutError)):
                print('EROARE', self.path, repr(err), file=sys.stderr)

    def local(self):
        return self.client_address[0] == '127.0.0.1'

    def allowed(self):
        """Doar acest calculator sau reteaua privata, si doar prin adresa IP (nu prin alt site)."""
        host = self.headers.get('Host', '').rsplit(':', 1)[0]
        if self.local():
            return host in ('127.0.0.1', 'localhost')
        ip = ipaddress.ip_address(self.client_address[0])
        return (ip.is_private or ip in TAILSCALE) and host == self.connection.getsockname()[0]

    def logged_in(self):
        if self.local():
            return True
        try:
            value = http.cookies.SimpleCookie(self.headers.get('Cookie', ''))[COOKIE].value
        except (KeyError, http.cookies.CookieError):
            return False
        return hmac.compare_digest(value.encode(), session.encode())

    def login_page(self, message='', code=200):
        self.send(LOGIN.format(html.escape(message)).encode(), 'text/html; charset=utf-8', code, Cache_Control='no-store')

    def do_POST(self):
        self.close_connection = True
        if self.path == '/api/folder' and self.local() and self.allowed():
            # doar pagina playerului, de pe acest calculator, poate deschide fereastra
            if self.headers.get('Origin') != 'http://' + self.headers.get('Host', ''):
                return self.send(b'interzis', 'text/plain', 403)
            try:
                return self.send(json.dumps(choose_folder()).encode(), 'application/json', Cache_Control='no-store')
            except Exception as err:
                print('EROARE', self.path, repr(err), file=sys.stderr)
                return self.send(str(err).encode(), 'text/plain; charset=utf-8', 500)
        if not self.allowed() or self.path != '/login':
            return self.send(b'interzis', 'text/plain', 403)
        try:
            size = min(int(self.headers.get('Content-Length', 0)), 1000)
        except ValueError:
            size = 0
        form = urllib.parse.parse_qs(self.rfile.read(max(size, 0)).decode('utf-8', 'replace'))
        given = form.get('cod', [''])[0].strip()
        with login_lock:  # o incercare gresita pe secunda, oricate conexiuni s-ar deschide
            ok = hmac.compare_digest(given.encode(), access_code().encode())
            if not ok:
                time.sleep(1)
        if not ok:
            return self.login_page('Cod gresit. Mai incearca.', 401)
        self.send(b'', 'text/plain', 303, Location='/', Set_Cookie=f'{COOKIE}={session}; HttpOnly; SameSite=Strict; Path=/')

    def do_GET(self):
        if not self.allowed():
            return self.send(b'interzis', 'text/plain', 403)
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        if not self.logged_in():
            return self.login_page() if url.path == '/' else self.send(b'cod necesar', 'text/plain', 401)
        try:
            if url.path == '/':
                with open(os.path.join(HERE, 'index.html'), 'rb') as f:
                    return self.send(f.read(), 'text/html; charset=utf-8', Cache_Control='no-store')
            if url.path == '/api/lan' and self.local():
                ip = lan_ip()
                info = {'url': f'http://{ip}:{self.server.server_port}' if ip else None, 'code': access_code()}
                return self.send(json.dumps(info).encode(), 'application/json', Cache_Control='no-store')
            if url.path == '/api/ping' and self.local():
                return self.send(HOME.encode(), 'text/plain; charset=utf-8')
            if url.path == '/api/index':
                return self.send(json.dumps(build_index()).encode(), 'application/json', Cache_Control='no-store')
            if url.path == '/export.mp4':
                return self.export(query)
            with clips_lock:
                path = clips.get(query.get('id'), (None, None))[1]
            if path and url.path == '/api/probe':  # pregateste salvarea, clip cu clip, ca pagina sa arate cat mai e
                probe(path)
                return self.send(b'ok', 'text/plain', Cache_Control='no-store')
            if path and url.path == '/clip.mp4':
                body = to_mp4(read_source(path))
                extra = {}
                if 'dl' in query:
                    name = (f'camera{query["id"]}' if isinstance(path, tuple) else os.path.splitext(os.path.basename(path))[0]) + '.mp4'
                    extra['Content_Disposition'] = f'attachment; filename="{name}"'
                return self.send(body, 'video/mp4', Cache_Control='no-store', **extra)
            if path and url.path == '/thumb.jpg':
                body = thumbnail(query['id'], path)
                if body:
                    return self.send(body, 'image/jpeg', Cache_Control='private, max-age=86400')
            self.send(b'negasit', 'text/plain', 404)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as err:  # un fisier stricat nu trebuie sa opreasca playerul
            print('EROARE', self.path, repr(err), file=sys.stderr)
            self.send(str(err).encode(), 'text/plain; charset=utf-8', 500)


class Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        # pe Windows, altfel am putea porni peste un port folosit deja de alt program
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def already_running(url):
    """Adevarat doar daca pe port raspunde chiar acest player, pentru acelasi folder."""
    try:
        with urllib.request.urlopen(url + 'api/ping', timeout=2) as r:
            return r.read(2000) == HOME.encode()
    except (OSError, ValueError):
        return False


def main():
    global ROOT
    load_pieces()
    try:
        with open(FOLDER_FILE, encoding='utf-8') as f:
            saved = f.read().strip()
        if os.path.isdir(saved):
            ROOT = saved
        else:
            print('Folderul ales data trecuta nu mai e disponibil:', ascii(saved))
    except (OSError, ValueError):
        pass
    quiet = '--no-browser' in sys.argv
    for port in PORTS:
        url = f'http://127.0.0.1:{port}/'
        try:
            server = Server(('0.0.0.0', port), Handler)
            break
        except OSError:
            if already_running(url):
                print('Playerul ruleaza deja:', url)
                if not quiet:
                    webbrowser.open(url)
                return
    else:
        sys.exit('Nu am gasit niciun port liber pentru player.')
    print('Player camere pornit:', url)
    ip = lan_ip()
    if ip:
        print(f'De pe alt calculator din retea: http://{ip}:{port}/   cod: {access_code()}')
    print('Inchide aceasta fereastra ca sa opresti playerul.', flush=True)
    if not quiet:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
