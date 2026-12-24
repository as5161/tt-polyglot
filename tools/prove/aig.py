"""A small and-inverter graph library: read the chip, specialise it, ask a SAT solver.

`Chip` holds the RTL of the whole chip (chip_aig.sh).  `Ctx` rebuilds parts of
it over fresh variables: a cone is evaluated with constants folded and equal
nodes shared, so a question about one instruction of one program is left with
a few hundred gates.  Literals are integers, 2 * node + inverted; 0 is false,
1 is true.

SPDX-License-Identifier: Apache-2.0
"""
import re

from pysat.solvers import Cadical153

FALSE, TRUE = 0, 1


class Chip:
    def __init__(self, path):
        self.inputs, self.next, self.ands = {}, {}, {}
        self.nets = {}                                   # name -> {bit: literal}
        with open(path) as f:
            _, _, ni, nl, no, na = f.readline().split()
            ins = [int(f.readline()) for _ in range(int(ni))]
            lat = [f.readline().split() for _ in range(int(nl))]
            outs = [int(f.readline()) for _ in range(int(no))]
            for _ in range(int(na)):
                a, b, c = f.readline().split()
                self.ands[int(a) >> 1] = (int(b), int(c))
            for x in lat:
                self.next[int(x[0]) >> 1] = int(x[1])
            table = {"i": ins, "o": outs, "l": [int(x[0]) for x in lat]}
            for line in f:                               # symbols: every alias of the net
                m = re.match(r"([ilo])(\d+) (.*)$", line)
                if not m:
                    continue
                lit = table[m.group(1)][int(m.group(2))]
                for alias in m.group(3).split():
                    name, bit = re.fullmatch(r"(?:chip\.)?(.*?)(?:\[(\d+)\])?", alias).groups()
                    self.nets.setdefault(name, {})[int(bit or 0)] = lit
        for x in ins:
            self.inputs[x >> 1] = None
        for name, bits in self.nets.items():
            for b, lit in bits.items():
                if self.inputs.get(lit >> 1, 0) is None and not lit & 1:
                    self.inputs[lit >> 1] = (name, b)

    def bits(self, name):
        n = self.nets[name]
        return [n[i] for i in range(len(n))]

    def core(self, c, name):
        return self.bits(f"u_cluster.g_core[{c}].{name}")

    def state_names(self):
        """Register literal -> name, for the registers that have one."""
        out = {}
        for name, bits in self.nets.items():
            for b, lit in bits.items():
                v = lit >> 1
                if v in self.next and (v not in out or len(name) < len(out[v][0])):
                    out[v] = (name, b)
        return out

    def support(self, lits):
        """Registers and inputs that a set of literals depends on."""
        seen, st, sup = set(), [x >> 1 for x in lits], set()
        while st:
            v = st.pop()
            if v in seen or v == 0:
                continue
            seen.add(v)
            if v in self.ands:
                a, b = self.ands[v]
                st += [a >> 1, b >> 1]
            else:
                sup.add(v)
        return sup


class Ctx:
    """New nodes over the chip's: constants folded, equal nodes shared."""

    def __init__(self, chip):
        self.chip = chip
        self.n = 1
        self.nodes = {}                                  # node -> (a, b)
        self.hash = {}
        self.name = {}
        self.cnf = set()
        self.solver = None

    # --- building -----------------------------------------------------------
    def var(self, name=None):
        v = self.n
        self.n += 1
        self.name[v] = name
        return 2 * v

    def vars(self, name, n):
        return [self.var((name, i)) for i in range(n)]

    def AND(self, a, b):
        if a > b:
            a, b = b, a
        if a == 0 or a == b ^ 1:
            return 0
        if a == 1 or a == b:
            return b
        k = (a, b)
        r = self.hash.get(k)
        if r is None:
            v = self.n
            self.n += 1
            self.nodes[v] = k
            r = self.hash[k] = 2 * v
        return r

    def OR(self, a, b):
        return self.AND(a ^ 1, b ^ 1) ^ 1

    def XOR(self, a, b):
        return self.OR(self.AND(a, b ^ 1), self.AND(a ^ 1, b))

    def ITE(self, c, a, b):
        return self.OR(self.AND(c, a), self.AND(c ^ 1, b))

    def all(self, xs):
        r = 1
        for x in xs:
            r = self.AND(r, x)
        return r

    def any(self, xs):
        return self.all(x ^ 1 for x in xs) ^ 1

    def eq(self, a, b):
        """a, b: lists of literals, or b an integer."""
        if isinstance(b, int):
            b = [(b >> i) & 1 for i in range(len(a))]
        return self.all(self.XOR(x, y) ^ 1 for x, y in zip(a, b))

    def add(self, a, b, carry=0):
        out = []
        for x, y in zip(a, b):
            out.append(self.XOR(self.XOR(x, y), carry))
            carry = self.OR(self.AND(x, y), self.AND(carry, self.OR(x, y)))
        return out, carry

    # --- the chip's logic over given values -----------------------------------
    def load(self, lits, env):
        """Evaluate chip literals; `env` maps chip nodes (registers, inputs) to
        literals here and collects the results, so calls can share it."""
        ands = self.chip.ands
        for lit in lits:
            st = [lit >> 1]
            while st:
                v = st[-1]
                if v in env or v == 0:
                    st.pop()
                    continue
                if v not in ands:
                    env[v] = self.var(("free", v))
                    st.pop()
                    continue
                a, b = ands[v]
                va, vb = a >> 1, b >> 1
                todo = [x for x in (va, vb) if x and x not in env]
                # a false input decides the gate: do not build the other side
                if va in env or va == 0:
                    if (env[va] if va else 0) ^ (a & 1) == 0:
                        env[v] = 0
                        st.pop()
                        continue
                if vb in env or vb == 0:
                    if (env[vb] if vb else 0) ^ (b & 1) == 0:
                        env[v] = 0
                        st.pop()
                        continue
                if todo:
                    st.append(todo[0])
                    continue
                env[v] = self.AND((env[va] if va else 0) ^ (a & 1), (env[vb] if vb else 0) ^ (b & 1))
                st.pop()
        return [(env[x >> 1] if x >> 1 else 0) ^ (x & 1) for x in lits]

    # --- questions --------------------------------------------------------------
    def _clauses(self, lit):
        st = [lit >> 1]
        while st:
            v = st.pop()
            if v in self.cnf or v not in self.nodes:
                continue
            self.cnf.add(v)
            a, b = self.nodes[v]
            x, la, lb = v, self._l(a), self._l(b)
            self.solver.add_clause([-x, la])
            self.solver.add_clause([-x, lb])
            self.solver.add_clause([x, -la, -lb])
            st += [a >> 1, b >> 1]

    @staticmethod
    def _l(lit):
        return -(lit >> 1) if lit & 1 else lit >> 1

    def sat(self, lits):
        """A model {node: 0/1} making every literal true, or None."""
        lits = [x for x in lits if x != 1]
        if 0 in lits:
            return None
        if self.solver is None:
            self.solver = Cadical153()
        for x in lits:
            self._clauses(x)
        if not self.solver.solve(assumptions=[self._l(x) for x in lits]):
            return None
        m = self.solver.get_model() or []
        return {abs(x): int(x > 0) for x in m}

    def value(self, model, lit):
        if lit < 2:
            return lit
        memo = {}

        def ev(v):
            st = [v]
            while st:
                u = st[-1]
                if u in memo:
                    st.pop()
                    continue
                if u not in self.nodes:
                    memo[u] = model.get(u, 0)
                    st.pop()
                    continue
                a, b = self.nodes[u]
                todo = [x >> 1 for x in (a, b) if x > 1 and x >> 1 not in memo]
                if todo:
                    st += todo
                    continue
                f = [(memo[x >> 1] if x > 1 else 0) ^ (x & 1) for x in (a, b)]
                memo[u] = f[0] & f[1]
                st.pop()
            return memo[v]
        return ev(lit >> 1) ^ (lit & 1)

    def close(self):
        if self.solver is not None:
            self.solver.delete()
            self.solver = None
