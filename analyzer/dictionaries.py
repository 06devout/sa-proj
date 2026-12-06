"""Read-only integer dictionary inputs as presence/value arrays.

Iteration, length and mutation of arbitrary input dictionaries remain unsupported.
Finite CPython witnesses preserve every observed key and finite-map equality test.
"""
from dataclasses import dataclass, field
import z3


@dataclass
class DictionaryInput:
    present: object
    values: object
    observed: list = field(default_factory=list)

    def contains(self, key):
        self.observed.append(key)
        return z3.Select(self.present, key)

    def lookup(self, key):
        self.observed.append(key)
        return z3.Select(self.values, key)

    def equals(self, finite):
        presence = z3.K(z3.IntSort(), z3.BoolVal(False))
        checks = []
        for key, value in finite.items:
            presence = z3.Store(presence, key, True)
            checks.append(self.lookup(key) == value)
        return z3.And(self.present == presence, *checks)

    def concrete(self, model):
        keys = {model.eval(key, model_completion=True).as_long() for key in self.observed}
        array = model.eval(self.present, model_completion=True)
        stores = 0
        while z3.is_store(array):
            keys.add(model.eval(array.arg(1), model_completion=True).as_long())
            array = array.arg(0)
            stores += 1
        if not z3.is_const_array(array):
            raise ValueError('Cannot materialize this dictionary model as a finite replay witness')
        # A default-true array can encode infinitely many keys. Keep one fresh key too,
        # preserving inequality with every finite dictionary observed by the program.
        if z3.is_true(model.eval(array.arg(0), model_completion=True)):
            fresh = 0
            while fresh in keys:
                fresh += 1
            keys.add(fresh)
        return {key: model.eval(z3.Select(self.values, key), model_completion=True).as_long()
                for key in sorted(keys) if z3.is_true(model.eval(z3.Select(self.present, key), model_completion=True))}


def symbolic(name):
    return DictionaryInput(z3.FreshConst(z3.ArraySort(z3.IntSort(), z3.BoolSort()), prefix=name + '_present'),
                           z3.FreshConst(z3.ArraySort(z3.IntSort(), z3.IntSort()), prefix=name + '_values'))
