"""Nitrate and nitrite as the heterotroph and PAO growth N source on the mASM2d family, the default form
(HOUSE-ASM-NOX-AS-N-SOURCE-DEFAULT-20261206, owner 2026-12-06).

Stock QSDsan ``mASM2d`` and the house two-step ``ModifiedASM2d`` (``mASM2d2N``) as written let heterotrophs and PAOs
take growth nitrogen only from S_NH4: every growth rate carries Monod(S_NH4, K_NH4) and the S_NH4 column is its only N
sink, so growth stops where ammonium runs out although real sludge then assimilates nitrate. The house ModifiedASM2d
builds the branches below by default (``growth_n_source`` ``nh4_then_nox``; ``nh4_only``, the form as written, is a
stated study variant); `with_nox_n_source` gives a stock mASM2d the same, the model it is given never changed.

Form (the same as watertap-engine-mcp ``core/modified_asm2d_reaction_config.py`` ``growth_n_source`` ``nh4_then_no3``):

* Each growth process p (a biomass X_H or X_PAO formed, a substrate S_F, S_A or X_PHA consumed) gains a parallel
  N-source process per oxidised-N species x (S_NO3, and S_NO2 where the component set carries it), appended after the
  model's own processes, whatever the sign of its net ammonium demand n = -nu_NH4 when built; its rate is open only
  while n at the model's CURRENT stoichiometry (its parameters and component contents) is positive (`DemandGate`,
  exactly 0 otherwise, so a branch never makes oxidised N):
    rho_{p,x} = rho_p / Monod(S_NH4, K_NH4) x K_NH4/(K_NH4 + S_NH4) x Monod(NOx, K_NOx) x S_x/NOx,
  i.e. rho_p with its ammonium Monod replaced by the ammonium-repressed oxidised-N switch (NOx = S_NO3 + S_NO2), the
  two N factors summing to at most 1. K_NOx is the model's own nitrate half-saturation of the organism (K_NO3_H,
  K_NO3_PAO) unless stated. At S_NH4 below `EPS_NH4` the ratio is taken at S_NH4 = `EPS_NH4` (its limit).
* The branch row is the process's own row plus Delta, symbolic in the model's stoichiometric parameters (so
  ``set_parameters`` moves both alike): the net N demand comes from S_x (nu_NH4 -> 0), and its reduction to cell N (8
  e- per N for nitrate, 6 for nitrite: -i_COD of S_x, about 4.57 / 3.43 g COD per g N, the components' own values) is
  paid by the substrate alone, x_sub = c n / (i_COD,sub + c i_N,sub) more substrate per unit of extent, its own N, C
  and P released (to the N demand, S_IC and S_PO4), the terminal acceptor unchanged. Every Delta closes COD, N, C and P
  on the components' own contents; charge closes through the model's pH balance.
* The assimilated oxidised N is cell N, never N2 (`assimilated_nox_n`).
* ``refresh_stoichiometry`` after a component content changes rebuilds each branch row from its refreshed parent and
  the components' current contents (`refresh_branches`); a stock model's own refresh (minerals assumed last) and its
  ``electron_acceptor_dependent_decay`` setter (which re-binds the bare rates, dropping the kinetic parameters and
  pH) are overridden on the wrapped model's class (`_wrapped_class`), so neither drops nor desynchronises the
  branches.

Sources: the general model's NH3-source / NOx-source growth pair (Barker & Dold 1997, doi:10.2175/106143097x125669) as
corrected for COD closure in Hauduc 2011 (AgroParisTech thesis, HAL tel-02594543, Table 4-24 p.106); assimilatory
nitrate reduction repressed by ammonium through Ntr and running beside respiratory denitrification, its electrons from
NADH / ferredoxin (Moreno-Vivian et al. 1999, doi:10.1128/jb.181.21.6573-6584.1999); lower yields on nitrate (Zhang et
al. 2020, doi:10.15244/pjoes/109219); nitrite before nitrate in BioWin's assimilative process (EnviroSim, Models used
in BioWin), here split in proportion to S_NO2/NOx.
"""
from __future__ import annotations
import math
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence
import numpy as np
NOX_N_SOURCE_RULING_ID = 'HOUSE-ASM-NOX-AS-N-SOURCE-DEFAULT-20261206'
NOX_N_SOURCE_RULE = f'{NOX_N_SOURCE_RULING_ID}: heterotroph and PAO growth take N from nitrate / nitrite when ammonium is depleted, the substrate paying the reduction; the default of the house ModifiedASM2d (growth_n_source nh4_then_nox; nh4_only, the form as written, a stated study variant) and of a stock mASM2d through models.nox_n_source.with_nox_n_source'
NH4_THEN_NOX = 'nh4_then_nox'
NH4_ONLY = 'nh4_only'
GROWTH_N_SOURCES = (NH4_THEN_NOX, NH4_ONLY)
EPS_NH4 = 1e-09
SUBSTRATES = ('S_F', 'S_A', 'X_PHA')
BIOMASS_PARAMS = {'X_H': ('K_NH4_H', 'K_NO3_H'), 'X_PAO': ('K_NH4_PAO', 'K_NO3_PAO')}
OXIDISED_N = ('S_NO3', 'S_NO2')
SUFFIX = '_NOxN_'
DERIVED_PARAM_KEYS = ('ks', 'Ks_o2', 'Ks_no3', 'Ks_nh4', 'Ks_po4', 'eta_decay', 'mass2mol')

class NOxNSourceRefused(ValueError):
    """The model cannot carry the nitrate N-source branch; refused by name, never dropped."""

def check_k_nox(k_nox_n_source_mg_n_l: Optional[float]) -> None:
    """A stated half-saturation is a finite positive mg N/L (a flag or a non-number refuses)."""
    if k_nox_n_source_mg_n_l is not None and (isinstance(k_nox_n_source_mg_n_l, bool) or not isinstance(k_nox_n_source_mg_n_l, (int, float)) or (not math.isfinite(k_nox_n_source_mg_n_l)) or (k_nox_n_source_mg_n_l <= 0.0)):
        raise NOxNSourceRefused(f'k_nox_n_source_mg_n_l must be a finite positive mg N/L, not {k_nox_n_source_mg_n_l!r}')

def _content(cmps, cid: str, element: str) -> float:
    return float(getattr(getattr(cmps, cid), f'i_{element}') or 0.0)

def _branch_row(row: Sequence[Any], ids: Sequence[str], sub: str, x: str, cmps) -> List[Any]:
    """The branch row of a parent ``row`` (symbolic): the parent's own row plus Delta (`NOX_N_SOURCE_RULE`)."""
    import sympy
    j_nh4 = ids.index('S_NH4')
    n = -row[j_nh4]
    c = -_content(cmps, x, 'COD') / _content(cmps, x, 'N')
    extra = c * n / (_content(cmps, sub, 'COD') + c * _content(cmps, sub, 'N'))
    new = list(row)
    new[ids.index(sub)] = row[ids.index(sub)] - extra
    new[j_nh4] = sympy.Integer(0)
    new[ids.index(x)] = row[ids.index(x)] - (n - extra * _content(cmps, sub, 'N')) / _content(cmps, x, 'N')
    new[ids.index('S_IC')] = row[ids.index('S_IC')] + extra * _content(cmps, sub, 'C') / _content(cmps, 'S_IC', 'C')
    new[ids.index('S_PO4')] = row[ids.index('S_PO4')] + extra * _content(cmps, sub, 'P') / _content(cmps, 'S_PO4', 'P')
    return new

def _symbolic_row(process) -> List[Any]:
    import sympy
    return [sympy.sympify(v) for v in process._stoichiometry]

def branch_processes(processes: Iterable[Any], cmps, values: Mapping[str, float], parameters: Sequence[str]) -> Dict[str, Any]:
    """`NOX_N_SOURCE_RULE`: the branch processes of ``processes`` (each a QSDsan Process, its stoichiometry symbolic in
    ``parameters``), their rows the parent's own symbolic row plus Delta, one per growth process and oxidised-N species
    whatever the sign of the parent's net ammonium demand (`DemandGate` opens a branch only while it is positive). A row
    is a growth row at the stoichiometric parameter ``values``. Returns {"processes": [Process], "rows": {new_id:
    (parent id, x, biomass, substrate)}, "without_demand": {parent id: n} at ``values``}; no growth row refuses by
    name, and so does a demand that is not a finite number."""
    import sympy
    from qsdsan import Process
    ids = list(cmps.IDs)
    species = [x for x in OXIDISED_N if x in ids]
    for need in ('S_NH4', 'S_IC', 'S_PO4', *species):
        if need not in ids:
            raise NOxNSourceRefused(f'the component set carries no {need} ({NOX_N_SOURCE_RULE})')
    subs = {sympy.Symbol(k): float(v) for k, v in values.items() if isinstance(v, (int, float))}
    j_nh4 = ids.index('S_NH4')
    added, rows, without = ([], {}, {})
    for process in processes:
        row = _symbolic_row(process)
        num = [float(v.evalf(subs=subs)) if v.free_symbols else float(v) for v in row]
        biomass = [b for b in BIOMASS_PARAMS if b in ids and num[ids.index(b)] > 0]
        consumed = [s for s in SUBSTRATES if s in ids and num[ids.index(s)] < 0]
        if len(biomass) != 1 or len(consumed) != 1:
            continue
        sub, pid = (consumed[0], process.ID)
        n_num = -num[j_nh4]
        if not math.isfinite(n_num):
            raise NOxNSourceRefused(f'{pid}: net ammonium demand {n_num!r} ({NOX_N_SOURCE_RULE})')
        if n_num <= 0.0:
            without[pid] = n_num
        for x in species:
            new = _branch_row(row, ids, sub, x, cmps)
            new_id = f'{pid}{SUFFIX}{x}'
            added.append(Process(new_id, reaction={cid: v for cid, v in zip(ids, new) if v != 0}, ref_component=biomass[0], components=cmps, conserved_for=(), parameters=tuple(parameters)))
            rows[new_id] = (pid, x, biomass[0], sub)
    if not rows:
        raise NOxNSourceRefused(f'no growth process (one biomass formed, one substrate consumed) to give the oxidised-N branch ({NOX_N_SOURCE_RULE})')
    return {'processes': added, 'rows': rows, 'without_demand': without}

class DemandGate:
    """`NOX_N_SOURCE_RULE`: per branch (``parents``, the parent's process index per branch, in branch order), open while
    the parent's net ammonium demand at the model's current stoichiometry is a positive finite number. Read again when
    the stoichiometric parameters change (``set_parameters``) or a refresh `invalidate`s it."""

    def __init__(self, model, parents: Sequence[int], i_nh4: int):
        self.model, self.parents, self.i_nh4 = (model, np.asarray(parents, dtype=int), int(i_nh4))
        self.version, self._key, self._open = (0, None, None)

    def invalidate(self) -> None:
        self.version += 1

    def demand(self) -> np.ndarray:
        """Each branch's parent net ammonium demand (per unit of extent) at the model's current stoichiometry."""
        return -np.asarray(self.model.stoichio_eval(), dtype=float)[self.parents, self.i_nh4]

    def __call__(self) -> np.ndarray:
        params = self.model.__dict__.get('_parameters') or {}
        key = (self.version, tuple(params.items()))
        if key != self._key:
            n = self.demand()
            self._open, self._key = (np.isfinite(n) & (n > 0.0), key)
        return self._open

def nox_rate_function(base_fn: Callable, spec: Sequence[tuple], i_nh4: int, i_nox: Sequence[int], n_base: int, k_nox_n_source_mg_n_l: Optional[float], gate: Optional[Callable]=None) -> Callable:
    """The model's rate function ``base_fn`` with the branches' rates appended: spec rows (parent index, oxidised-N
    index, its K_NH4 name, its K_NO3 name). Reads its kinetic parameters from the params it is called with; a branch
    ``gate`` closes (its `DemandGate`) is exactly 0."""

    def rate(state_arr, params):
        base = np.array(base_fn(state_arr, params), dtype=float)
        s_nh4 = max(float(state_arr[i_nh4]), 0.0)
        ratio_base = base
        if s_nh4 < EPS_NH4:
            floored = np.array(state_arr, dtype=float)
            floored[i_nh4] = EPS_NH4
            ratio_base = np.array(base_fn(floored, params), dtype=float)
            s_nh4 = EPS_NH4
        nox = sum((max(float(state_arr[j]), 0.0) for j in i_nox))
        extra = np.zeros(len(spec))
        if nox > 0.0:
            is_open = gate() if gate is not None else None
            for k, (ip, ix, k_nh4_name, k_no3_name) in enumerate(spec):
                if is_open is not None and (not is_open[k]):
                    continue
                k_nh4 = params[k_nh4_name]
                k_n = params[k_no3_name] if k_nox_n_source_mg_n_l is None else k_nox_n_source_mg_n_l
                share = max(float(state_arr[ix]), 0.0) / nox
                extra[k] = ratio_base[ip] * k_nh4 / s_nh4 * nox / (k_n + nox) * share
        return np.concatenate([base[:n_base], extra])
    return rate

def rate_spec(model_ids: Sequence[str], cmps, rows: Mapping[str, tuple]) -> Dict[str, Any]:
    """The arguments `nox_rate_function` needs for a model of process ``model_ids`` (branches last) and ``rows``."""
    ids = list(cmps.IDs)
    ids_ = list(model_ids)
    return {'spec': [(ids_.index(pid), ids.index(x), *BIOMASS_PARAMS[bio]) for pid, x, bio, *_ in rows.values()], 'i_nh4': ids.index('S_NH4'), 'i_nox': [ids.index(x) for x in OXIDISED_N if x in ids], 'n_base': len(ids_) - len(rows)}

def growth_n_source_record(plan: Optional[Mapping[str, Any]], k_nox_n_source_mg_n_l: Optional[float], params: Mapping[str, Any], source: Optional[str]=None) -> Dict[str, Any]:
    """What a model carries: the form, the ruling, and with the branch its rows, the rows without demand and the
    half-saturation read (stated, or the model's own K_NO3_H / K_NO3_PAO)."""
    if not plan:
        return {'form': NH4_ONLY, 'ruling': NOX_N_SOURCE_RULING_ID, 'source': source}
    return {'form': NH4_THEN_NOX, 'ruling': NOX_N_SOURCE_RULING_ID, 'rule': NOX_N_SOURCE_RULE, 'source': source, 'rows': {new_id: {'parent': pid, 'n_source': x} for new_id, (pid, x, *_r) in plan['rows'].items()}, 'rows_without_demand': dict(plan['without_demand']), 'k_nox_n_source_mg_n_l': {'stated': k_nox_n_source_mg_n_l} if k_nox_n_source_mg_n_l is not None else {'model': {k: params[k] for k in ('K_NO3_H', 'K_NO3_PAO') if k in params}}}

def _clone(process):
    """A shallow clone a compile can re-point (its ``_parameters``) without touching ``process``."""
    clone = object.__new__(type(process))
    clone.__dict__.update(process.__dict__)
    return clone

def _copied_params(params: Mapping[str, Any]) -> Dict[str, Any]:
    """The kinetic params for another model: arrays copied, the stock rate function's cached derivations dropped."""
    return {k: v.copy() if isinstance(v, np.ndarray) else v for k, v in params.items() if k not in DERIVED_PARAM_KEYS}

def with_nox_n_source(model, *, source: str, k_nox_n_source_mg_n_l: Optional[float]=None):
    """`NOX_N_SOURCE_RULE` for a stock mASM2d (the house ModifiedASM2d builds it itself): a new compiled model of the
    model's class (`_wrapped_class`) carrying the nitrate / nitrite N-source branches of every growth process, each
    held at 0 while its parent has no net ammonium demand (`DemandGate`), its own processes first. The model given is
    never changed: its processes are compiled as clones, its stoichiometric and kinetic parameters copied (so either's
    ``set_parameters`` or kinetics leave the other alone). A stated half-saturation is a finite positive mg N/L; the
    variant names its source."""
    from qsdsan import Processes
    if not (source or '').strip():
        raise NOxNSourceRefused(f'the nitrate N-source variant names its source ({NOX_N_SOURCE_RULE})')
    check_k_nox(k_nox_n_source_mg_n_l)
    held = getattr(model, 'growth_n_source', None)
    if held and held.get('form') == NH4_THEN_NOX:
        raise NOxNSourceRefused(f'{type(model).__name__} already carries the nitrate N-source branch')
    cmps = model._components
    plan = branch_processes(model.tuple, cmps, model._parameters, tuple(model._parameters))
    n_mmp = len(getattr(model, 'mmp_stoichio', None) or ())
    new = Processes([*(_clone(p) for p in model.tuple), *plan['processes']])
    new.compile(to_class=_wrapped_class(type(model)))
    dct = new.__dict__
    for key, value in model.__dict__.items():
        dct.setdefault(key, value)
    dct['_parameters'] = dict(model._parameters)
    dct['_nox_minerals'] = tuple((p.ID for p in model.tuple[len(model.tuple) - n_mmp:])) if n_mmp else ()
    attach_branches(new, plan, k_nox_n_source_mg_n_l)
    bind_nox_rate(new, model.rate_function.function, _copied_params(model.rate_function._params))
    dct['growth_n_source'] = growth_n_source_record(plan, k_nox_n_source_mg_n_l, new.rate_function._params, source)
    return new

def attach_branches(model, plan: Mapping[str, Any], k_nox_n_source_mg_n_l: Optional[float]) -> None:
    """What a compiled model carrying ``plan``'s branches holds: its rate spec, the branch rows' parents and substrates
    (for `refresh_branches`) and its `DemandGate`."""
    spec = rate_spec(model.IDs, model._components, plan['rows'])
    dct = model.__dict__
    dct['_nox_spec'] = {**spec, 'k_nox_n_source_mg_n_l': k_nox_n_source_mg_n_l}
    dct['_nox_rows'] = dict(plan['rows'])
    dct['_nox_gate'] = DemandGate(model, [row[0] for row in spec['spec']], spec['i_nh4'])

def bind_nox_rate(model, base_fn: Callable, params: Optional[Dict[str, Any]]=None) -> None:
    """Bind ``base_fn`` (the model's own rates) with the branches' rates appended, gated, keeping ``params`` (the
    kinetic parameters; the bound function's own when None)."""
    nox = model.__dict__['_nox_spec']
    spec = {k: v for k, v in nox.items() if k != 'k_nox_n_source_mg_n_l'}
    held = model.rate_function._params if params is None else params
    model.set_rate_function(nox_rate_function(base_fn, k_nox_n_source_mg_n_l=nox['k_nox_n_source_mg_n_l'], gate=model.__dict__['_nox_gate'], **spec))
    model.rate_function._params = held

def refresh_branches(model) -> None:
    """`NOX_N_SOURCE_RULE` after the model's own rows are refreshed (``refresh_stoichiometry``, a component content
    changed): each branch row rebuilt from its parent's refreshed row and the components' current contents, the
    lambdified stoichiometry dropped and the demand gate read again."""
    rows = model.__dict__.get('_nox_rows') or {}
    cmps, index = (model._components, model._index)
    ids = list(cmps.IDs)
    for new_id, (pid, x, _bio, sub) in rows.items():
        branch = model.tuple[index[new_id]]
        new = _branch_row(_symbolic_row(model.tuple[index[pid]]), ids, sub, x, cmps)
        branch.reaction = {cid: v for cid, v in zip(ids, new) if v != 0}
        model._stoichiometry[index[new_id]][:] = branch._stoichiometry
    model.__dict__['_stoichio_lambdified'] = None
    gate = model.__dict__.get('_nox_gate')
    if gate is not None:
        gate.invalidate()

def refresh_own_rows(model, skip: Iterable[str]=()) -> None:
    """The model's own rows refreshed as QSDsan's refresh does (``proc.reaction = proc.reaction``), the branch rows and
    ``skip`` left out, then the branches rebuilt on them (`refresh_branches`)."""
    leave = set(model.__dict__.get('_nox_rows') or ()) | set(skip)
    for proc, stch in zip(model.tuple, model._stoichiometry):
        if proc.ID not in leave:
            proc.reaction = proc.reaction
            stch[:] = proc._stoichiometry
    refresh_branches(model)

def open_branches(model) -> Dict[str, bool]:
    """Each branch open (True) or held at 0 at the model's current stoichiometry (`DemandGate`)."""
    gate = model.__dict__.get('_nox_gate')
    rows = model.__dict__.get('_nox_rows') or {}
    return dict(zip(rows, (bool(v) for v in gate()))) if gate is not None else {}
_WRAPPED: Dict[type, type] = {}

def _wrapped_class(cls: type) -> type:
    """A stock model class with the branches kept through its own refresh (minerals named, not assumed last) and its
    ``electron_acceptor_dependent_decay`` setter (re-bound with the branches, the kinetic parameters kept); registered
    in this module under its name so a pickle finds it."""
    if cls in _WRAPPED:
        return _WRAPPED[cls]

    def refresh_stoichiometry(self):
        refresh_own_rows(self, skip=self.__dict__.get('_nox_minerals') or ())
    namespace = {'__module__': __name__, '__doc__': f'{cls.__name__} carrying the oxidised-N growth branches ({NOX_N_SOURCE_RULE})', 'refresh_stoichiometry': refresh_stoichiometry}
    from qsdsan import process_models as pc
    decay = getattr(cls, 'electron_acceptor_dependent_decay', None)
    if issubclass(cls, pc.mASM2d) and isinstance(decay, property):

        def _set_decay(self, dependent):
            from qsdsan.process_models._asm2d import _rhos_masm2d
            edecay = bool(dependent)
            params = self.rate_function._params
            self.__dict__['_edecay'] = edecay
            ph = self.__dict__.get('pH_ctrl')
            h = 10 ** (-ph) if ph else None
            bind_nox_rate(self, lambda state_arr, kinetic: _rhos_masm2d(state_arr, kinetic, edecay, h), params)
        namespace['electron_acceptor_dependent_decay'] = property(decay.fget, _set_decay, doc=decay.__doc__)
    wrapped = type(f'{cls.__name__}NOxN', (cls,), namespace)
    wrapped.__qualname__ = wrapped.__name__
    globals()[wrapped.__name__] = wrapped
    _WRAPPED[cls] = wrapped
    return wrapped

def assimilated_nox_n(model, rhos) -> Dict[str, float]:
    """Per oxidised-N species, the N the branches take into cells at the rates ``rhos`` (per unit volume and time of the
    rates): cell N, never N2."""
    rec = getattr(model, 'growth_n_source', None) or {}
    ids, stoich = (list(model._components.IDs), np.asarray(model.stoichio_eval(), dtype=float))
    out = {x: 0.0 for x in OXIDISED_N if x in ids}
    for new_id, row in (rec.get('rows') or {}).items():
        k, p = (model.IDs.index(new_id), model.IDs.index(row['parent']))
        x = row['n_source']
        out[x] += -(stoich[k, ids.index(x)] - stoich[p, ids.index(x)]) * float(rhos[k])
    return out
