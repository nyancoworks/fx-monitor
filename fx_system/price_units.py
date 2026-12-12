"""Price units for float-valued FX plans and observations."""


def pip_size(pair):
    return .01 if pair.endswith('JPY') else .0001
