"""Run sigrok's protocol decoders on a recorded trace without sigrok.

libsigrokdecode's decoders are Python classes that call into a C library.
This module is that library for a finished recording: wait(), put(),
register(), has_channel() and stacking, with the semantics of libsigrokdecode
0.5.3.  The playground needs it because there is no sigrok-cli in a browser;
`python3 test/sigrok/xcheck_srd.py` compares it with sigrok-cli on every
recording that the test suite makes.

The decoders are not part of this repository: set SIGROKDECODE_DIR, or have
libsigrokdecode installed.

SPDX-License-Identifier: Apache-2.0
"""
import bisect
import importlib
import os
import re
import sys
import types

OUTPUT_ANN, OUTPUT_PYTHON, OUTPUT_BINARY, OUTPUT_LOGIC, OUTPUT_META = range(5)
SRD_CONF_SAMPLERATE = 10000
DIRS = ["/usr/share/libsigrokdecode/decoders", "/usr/local/share/libsigrokdecode/decoders",
        "/opt/homebrew/share/libsigrokdecode/decoders"]


def runs_of(trace, width=1):
    """[(first sample, value)] of a recording with `width` bytes per sample."""
    rx = re.compile(rb"(.)\1*" if width == 1 else rb"(..)\1*", re.S)
    return ([m.start() // width for m in rx.finditer(trace)],
            [int.from_bytes(m.group(1), "little") for m in rx.finditer(trace)], len(trace) // width)


class Decoder:
    """What a decoder sees of libsigrokdecode."""
    _host = None

    def register(self, output_type, proto_id=None, meta=None):
        self._outs.append((output_type, proto_id))
        return len(self._outs) - 1

    def has_channel(self, i):
        return self._map[i] is not None

    def put(self, ss, es, out, data):
        kind = self._outs[out][0]
        if kind == OUTPUT_ANN:
            self._host.anns.append((self._idx, data[0], ss, es, [str(x) for x in data[1]]))
        elif kind == OUTPUT_PYTHON:
            for d in self._next:
                d.decode(ss, es, data)

    def wait(self, conds=None):
        starts, vals, end = self._host.starts, self._host.vals, self._host.end
        cur, i, fresh = self._cur, self._run, self._fresh
        self._fresh = False
        if conds is None or conds == {} or conds == []:
            conds = [{"skip": 0 if fresh and not cur else 1}]
        elif isinstance(conds, dict):
            conds = [conds]
        best, hits = end, []
        for k, cond in enumerate(conds):
            p = self._first(cond, starts, vals, end, cur, i, best)
            if p is not None and p <= best and p < end:
                if p < best:
                    best, hits = p, []
                hits.append(k)
        if not hits:
            self.samplenum = self._cur = end
            raise EOFError("samples exhausted")
        if best != cur:
            self._run = i = bisect.bisect_right(starts, best, i) - 1
            self._cur = best
        self.samplenum = best
        self.matched = tuple(k in hits for k in range(len(conds)))
        v = vals[i]
        return tuple(255 if b is None else v >> b & 1 for b in self._map)

    def _first(self, cond, starts, vals, end, cur, i, limit):
        """First sample from `cur` on, not after `limit`, where every term of
        the condition holds.  Edges are seen on the first sample of a run; the
        sample a decoder stands on has already been compared with itself."""
        skip, terms, edge, still = None, [], False, False
        for key, t in cond.items():
            if isinstance(key, str):
                skip = t
                if t < 0:
                    return None
            else:
                b = self._map[key]
                if b is None:
                    return None
                terms.append((1 << b, t))
                edge |= t in "rfe"
                still |= t == "s"
        if not terms:
            return cur + (skip or 0)

        def holds(v, old):
            for m, t in terms:
                x, o = v & m, old & m
                if (t == "h" and not x or t == "l" and x or t == "r" and not (x and not o) or t == "f" and not (o and not x)
                        or t == "e" and x == o or t == "s" and x != o):
                    return False
            return True

        if skip is not None:                                   # both kinds in one condition: sample by sample
            left = skip
            p = cur
            while p <= limit and p < end:
                j = bisect.bisect_right(starts, p) - 1
                old = vals[j - 1] if p == starts[j] and p > cur else vals[j]
                good = True
                for key, t in cond.items():
                    if isinstance(key, str):
                        if left:
                            left -= 1
                            good = False
                            break
                    elif not self._term(1 << self._map[key], t, vals[j], old):
                        good = False
                        break
                if good:
                    return p
                p += 1
            return None
        if not edge and holds(vals[i], vals[i]):
            return cur
        for j in range(i + 1, len(starts)):
            p = starts[j]
            if p > limit:
                return None
            if holds(vals[j], vals[j - 1]):
                return p
            if still and p + 1 < (starts[j + 1] if j + 1 < len(starts) else end) and holds(vals[j], vals[j]):
                return p + 1
        return None

    @staticmethod
    def _term(m, t, v, old):
        x, o = v & m, old & m
        return {"h": x, "l": not x, "r": x and not o, "f": o and not x, "e": x != o, "s": x == o}[t]


def _module():
    m = types.ModuleType("sigrokdecode")
    m.Decoder = Decoder
    for n in ("OUTPUT_ANN", "OUTPUT_PYTHON", "OUTPUT_BINARY", "OUTPUT_LOGIC", "OUTPUT_META", "SRD_CONF_SAMPLERATE"):
        setattr(m, n, globals()[n])
    return m


def load(name):
    """The decoder class `name` from the libsigrokdecode installation."""
    sys.modules.setdefault("sigrokdecode", _module())
    dirs = os.environ.get("SIGROKDECODE_DIR", "").split(":") + DIRS
    path = next((d for d in dirs if d and os.path.isdir(os.path.join(d, name))), None)
    if path is None:
        raise RuntimeError(f"no sigrok decoder {name!r}")
    if path not in sys.path:
        sys.path.append(path)
    return importlib.import_module(name).Decoder


class Session:
    """One stack of decoders over one recording."""

    def __init__(self, starts, vals, end, rate):
        self.starts, self.vals, self.end, self.rate = starts, vals, end, rate
        self.anns, self.decs = [], []

    def add(self, spec, names):
        """spec: 'uart:rx=TX:baudrate=115200' as for sigrok-cli -P; names: the recorded channels."""
        name, *kv = spec.split(":")
        cls = load(name)
        chans = list(getattr(cls, "channels", ())) + list(getattr(cls, "optional_channels", ()))
        opts = {o["id"]: o["default"] for o in getattr(cls, "options", ())}
        maps = [None] * len(chans)
        for item in kv:
            k, v = item.split("=", 1)
            at = [n for n, c in enumerate(chans) if c["id"] == k]
            if at:
                maps[at[0]] = names.index(v) if v in names else int(v)
            elif k in opts:
                opts[k] = type(opts[k])(v) if not isinstance(opts[k], str) else v
            else:
                raise RuntimeError(f"{name}: no channel or option {k!r}")
        d = cls.__new__(cls)
        d._host, d._outs, d._next, d._map, d._idx = self, [], [], maps, len(self.decs)
        d._cur, d._run, d._fresh = 0, 0, True
        d.samplenum, d.matched = 0, None
        d.options = opts
        d.__init__()
        d.options = opts
        self.decs.append(d)
        return d

    def run(self, stack, names):
        """Decoders separated by commas sit on top of each other."""
        first = None
        below = None
        for spec in stack.split(","):
            d = self.add(spec, names)
            if below is not None:
                below._next.append(d)
            first = first or d
            below = d
        for d in self.decs:
            if hasattr(d, "metadata"):
                d.metadata(SRD_CONF_SAMPLERATE, self.rate)
        for d in self.decs:
            d.start()
        try:
            first.decode()
        except EOFError:
            pass

    def shown(self, which):
        """Annotations selected as by sigrok-cli -A ('uart=rx-data', 'ir_nec', ...): (decoder, class, first, last, texts)."""
        want = {}
        for item in which.split(","):
            name, _, classes = item.partition("=")
            for k, d in enumerate(self.decs):
                if type(d).id != name:                 # some decoders keep a value of their own in self.id
                    continue
                ids = [a[0] for a in d.annotations]
                rows = {r[0]: r[2] for r in getattr(d, "annotation_rows", ())}
                sel = set() if classes else set(range(len(ids)))
                for c in classes.split(":") if classes else ():
                    sel |= {ids.index(c)} if c in ids else set(rows[c])
                want[k] = sel
        return [a for a in self.anns if a[1] in want.get(a[0], ())]


def decode(trace, width, rate, channels, stack, which):
    """What `sigrok-cli -P stack -A which` prints for this recording, and the session behind it."""
    s = Session(*runs_of(bytes(trace), width), rate)
    s.run(stack, channels)
    return [a[4][0] for a in s.shown(which)], s
