"""The QSDsan mADM1 twin's binding of the OPT-IN LCFA extension.

Rulings: HOUSE-MADM1-LCFA-INHIBITION-EXTENSION-20261120 (an opt-in extension of the shared kernel AND this twin; the
base kernels and every running twin do not move) and HOUSE-MADM1-DAVIES-BOTH-ENGINES-20261007 (one Davies speciation).
The kinetics are written once, in ``process_model_schema.madm1_lcfa.MADM1_LCFA_EXTENSION`` (the M1 acetoclast form,
the kernel's default extension): its states (two LCFA pools, C18:1-type and C16-type, each liquid / biomass-adsorbed /
bentonite-adsorbed / calcium soap; the C16 precipitate; the C16 degraders; the damaged acetoclasts, zero under M1;
bentonite), its processes (86-100 on the full stack), the LCFA inhibition factors on base processes 0/1/2/9/10, base
process 5 (uptake_LCFA from the liquid) REPLACED, and named inhibition bases. Nothing here restates a rate law, a
coefficient or a constant: every rate and factor is the extension's own ``Expression``, compiled by the shared
arithmetic (``process_chemistry_reference.compiled.compile_expression``, op for op the reference evaluator) and
evaluated at symbols this module binds from the twin's OWN state, speciation and live parameters.
``tests/test_madm1_lcfa_parity.py`` holds the twin to ``process_chemistry_reference.evaluator.evaluate``.

Compiled ONLY when asked (``create_madm1_cmps(..., lcfa=True)`` + ``ModifiedADM1(..., lcfa=True, lcfa_u_unsat=...)``),
on any stack (base only, + organic sulfur, + micro-aeration): the default model carries none of it, so every running
twin is unchanged.

What the variant adds to the twin
---------------------------------
* the extension's components immediately BEFORE H2O (after S_O2 when micro-aeration is on), in its order, so every core
  index stays put. Each COD state is a copy of the twin component the kernel built its contents from
  (:data:`TWIN_TEMPLATES`: the LCFA pools S_fa, the C16 degraders X_fa, the damaged acetoclasts X_ac), checked to carry
  the extension's contents; bentonite is an inert aluminosilicate solid with no element the kernel tracks, its state its
  own mass (kg TS/m3), COD 0. The kernel states no phase: the sorbed pools, the soaps, the precipitate, the biomass and
  bentonite are PARTICULATE here (they ride the solids they sit on, or are solids; an AnMBR retains them), the liquid
  C16 pool soluble (:data:`LCFA_PARTICLE_SIZE`);
* the extension's processes appended after the model's last row, in the extension's order, whatever stack they sit on:
  mapped by process id, never by the printed index (86-100 is the full stack's numbering);
* the extension's factors on exactly the base rows it names, and the replaced row's RATE set to zero (the kernel's
  statement for ``REPLACED_PROCESS_INDICES``: "an engine sets their rate to zero"); its stoichiometry is left as the
  base table states it, so the compiled matrix of every base row is the base model's;
* the derived symbols the kernel asks each engine for (``LCFA_DERIVED_SYMBOLS``) plus ``H_ion``
  (:data:`TWIN_BOUND_SYMBOLS`; a kernel that asks for one more is refused at build):
  ``H_ion`` = 10^-pH and ``gamma_1`` = the monovalent Davies coefficient of the SAME speciation pcm() solves
  (``models.madm1.pcm_speciation``; rhos_madm1 hands its own solve over), ``a_Ca`` = that solve's FREE Ca2+ (after its
  ion pairs) x its molal basis x the divalent Davies coefficient, exactly the Ca2+ activity the twin's saturation
  indices read (``models.thermodynamics.activities_from_shared_speciation``); ``u_unsat`` = the unsaturated share of
  the FEED lipid COD, a caller statement never defaulted (a build without one is refused, as micro-aeration refuses a
  rate call without a wetted area); ``soap_smoothing`` = 1e-3 and ``X_dec_sorbent`` = 0, the values the kernel states
  for this twin (the full mADM1 merges decayed biomass into X_ch/X_pr/X_li, which do not sorb); each statement is
  checked against the kernel's text at every build.
  On a caller-fixed pH (the pH-control diagnostic, ``rhos_madm1(..., h=...)``) the base model drops to the ideal limit
  for every activity; the binding does the same (gamma_1 = 1, a_Ca = the total dissolved Ca molarity).

Rate INPUTS are zero-clamped (the twin's convention for every inventory a rate is read from, ``rhos_madm1``); on any
non-negative trajectory the clamp changes nothing.
"""
from __future__ import annotations
import math
from typing import Any, Mapping, Optional
import numpy as np
from puran_mcp_support.chemistry.compiled import compile_expression
from puran_mcp_support.chemistry.evaluator import evaluate
from puran_mcp_support.schema.expression import FACTOR_NAMES
from puran_mcp_support.schema.madm1_lcfa import COD_PER_MOL_16, COD_PER_MOL_18, LCFA_FORMS, MADM1_LCFA_EXTENSION, MW_CA, X_CS16, X_ACD, X_CS18, X_FA16, _symbols, lcfa_parameter_values
from puran_mcp_support.schema.madm1_sfe_kinetics import MADM1_SFE_KERNEL
from . import madm1_microaeration as _microaeration
__all__ = ['EXT', 'EXT_PROCESS_IDS', 'LCFA_PARTICLE_SIZE', 'LcfaFeedError', 'TWIN_BASE_PARAMETER_BINDINGS', 'TWIN_BIOMASS_IDS', 'TWIN_BOUND_SYMBOLS', 'TWIN_DERIVED_SYMBOLS', 'TWIN_SOAP_SMOOTHING', 'TWIN_TEMPLATES', 'TWIN_X_DEC_SORBENT', 'apply_lcfa_factors', 'bind_lcfa_u_unsat', 'lcfa_components', 'lcfa_extension', 'lcfa_flag', 'lcfa_particulate_ids', 'lcfa_processes', 'lcfa_rate_parameters', 'lcfa_rates', 'lcfa_soap_calcium_per_cod', 'lcfa_symbols', 'lcfa_u_unsat', 'lcfa_values']
EXT = MADM1_LCFA_EXTENSION
EXT_PROCESS_IDS = tuple((p.process_id for p in EXT.processes))
TWIN_SOAP_SMOOTHING = 0.001
TWIN_X_DEC_SORBENT = 0.0
_KERNEL_STATEMENTS = {'soap_smoothing': 'twin: 1e-3', 'X_dec_sorbent': 'binds 0'}
TWIN_DERIVED_SYMBOLS = ('H_ion', *EXT.derived_symbols)
TWIN_BOUND_SYMBOLS = ('H_ion', 'a_Ca', 'gamma_1', 'u_unsat', 'soap_smoothing', 'X_dec_sorbent')
TWIN_TEMPLATES = {'S_fa16': 'S_fa', 'S_ab18': 'S_fa', 'S_ab16': 'S_fa', 'S_bn18': 'S_fa', 'S_bn16': 'S_fa', 'X_cs18': 'S_fa', 'X_cs16': 'S_fa', 'X_ps16': 'S_fa', 'X_fa16': 'X_fa', 'X_acd': 'X_ac'}
TWIN_BIOMASS_IDS = (X_FA16, X_ACD)
LCFA_PARTICLE_SIZE = {'S_fa16': 'Soluble', 'S_ab18': 'Particulate', 'S_ab16': 'Particulate', 'S_bn18': 'Particulate', 'S_bn16': 'Particulate', 'X_cs18': 'Particulate', 'X_cs16': 'Particulate', 'X_ps16': 'Particulate', 'X_fa16': 'Particulate', 'X_acd': 'Particulate', 'X_ben': 'Particulate'}

def lcfa_particulate_ids(cmps: Any=None) -> tuple:
    """The extension's PARTICULATE component ids (:data:`LCFA_PARTICLE_SIZE`; no phase restated): the sorbed pools,
    the soaps, the C16 precipitate, the C16 degraders, the damaged acetoclasts and bentonite. A membrane or retention
    caller retains these beside the base particulates; an ``X_*`` name filter misses the sorbed pools, which are
    ``S_``-named (S_ab18, S_ab16, S_bn18, S_bn16) but ride the solids they sit on.

    Without ``cmps``: the extension's order. With a component set: those it carries, in the set's order (``()`` for a
    set without the extension). A component of the extension the twin gives no phase is refused by name, as
    :func:`lcfa_components` refuses it."""
    missing = [cid for cid in EXT.component_ids if cid not in LCFA_PARTICLE_SIZE]
    if missing:
        raise RuntimeError(f'the twin gives no phase to the LCFA components {missing} (LCFA_PARTICLE_SIZE)')
    particulate = tuple((cid for cid in EXT.component_ids if LCFA_PARTICLE_SIZE[cid] == 'Particulate'))
    if cmps is None:
        return particulate
    wanted = set(particulate)
    return tuple((cid for cid in cmps.IDs if cid in wanted))
BENTONITE_FORMULA = 'Al2Si4O12H2'
_EXT_PARAMETER_NAMES = frozenset((p.name for p in EXT.parameters))
_KERNEL_PARAMETER_NAMES = frozenset((p.name for p in MADM1_SFE_KERNEL.parameters))
_SOAP_CALCIUM = {X_CS18: ('nu_cs18', COD_PER_MOL_18), X_CS16: ('nu_cs16', COD_PER_MOL_16)}
TWIN_BASE_PARAMETER_BINDINGS = {**_microaeration.TWIN_BASE_PARAMETER_BINDINGS, 'q_li_hyd': lambda params, kernel: float(params['rate_constants'][2]), 'b_fa': lambda params, kernel: float(params['rate_constants'][13]), 'K_fa': lambda params, kernel: float(params['half_sat_coeffs'][2]), 'b_ac': lambda params, kernel: float(params['rate_constants'][16])}

class LcfaFeedError(ValueError):
    """An LCFA build or rate call states no unsaturated share of the feed lipid (``u_unsat``)."""

def lcfa_flag(value: Any) -> bool:
    """The LCFA opt-in, fail-closed: only ``True`` compiles the extension, ``None``/``False`` leave the model as it was;
    anything else (a string, a 1) is refused rather than guessed."""
    if value is None or value is False:
        return False
    if value is True:
        return True
    raise TypeError(f'lcfa must be True or False, got {value!r}')

def lcfa_extension(form: Any=None):
    """The extension of an acetoclast form (HOUSE-MADM1-LCFA-ACETOCLAST-FORMS-M1-M2-HELDOUT-DECIDES-20261120): None is
    the kernel's default (``MADM1_LCFA_EXTENSION``, M1); a form the kernel does not name is refused by name. A form
    whose states, parameters or derived symbols differ from the default's is refused (one component set serves all)."""
    if form is None:
        return EXT
    if not isinstance(form, str) or form not in LCFA_FORMS:
        raise ValueError(f'lcfa_form {form!r} is not an LCFA acetoclast form; the kernel names {sorted(LCFA_FORMS)}')
    ext = LCFA_FORMS[form]
    if ext.contents != EXT.contents or ext.parameters != EXT.parameters or dict(ext.derived_symbols) != dict(EXT.derived_symbols) or (dict(ext.bases) != dict(EXT.bases)):
        raise RuntimeError(f"the LCFA form {form!r} does not share the default extension's states, parameters, derived symbols and bases: the twin builds one component set for every form")
    return ext

def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (not math.isfinite(value)):
        raise ValueError(f'{name} must be a finite number, got {value!r}')
    return float(value)

def lcfa_u_unsat(value: Any) -> float:
    """The caller's statement of ``u_unsat`` (the unsaturated, C18:1-type share of the lipid COD entering hydrolysis):
    a FEED property, blend-weighted by lipid COD, NEVER defaulted (``LCFA_DERIVED_SYMBOLS['u_unsat']``)."""
    if value is None:
        raise LcfaFeedError(f'the LCFA extension states no u_unsat: the unsaturated (C18:1-type) share of the feed lipid COD is a FEED property the caller states (ModifiedADM1(lcfa=True, lcfa_u_unsat=...)); it is never defaulted ({EXT.derived_symbols['u_unsat']})')
    u = _finite(value, 'lcfa_u_unsat')
    if not 0.0 <= u <= 1.0:
        raise ValueError(f'lcfa_u_unsat is a share of the lipid COD, 0..1, not {u!r}')
    return u

def _kernel_contents() -> dict:
    return {c.component_id: c for c in MADM1_SFE_KERNEL.components}

def _same_content(a, b) -> bool:
    return a.measured_as == b.measured_as and all((a.content(e) == b.content(e) for e in ('C', 'N', 'P', 'K', 'Mg')))

def lcfa_components(templates: Mapping[str, Any], *, contents: Optional[tuple]=None) -> list:
    """The extension's components as QSDsan components, in the extension's order, built from its own contents.

    A COD state is a copy of the twin component :data:`TWIN_TEMPLATES` names for it (``templates``: the twin's own
    S_fa, X_fa and X_ac by id, so it keeps that component's formula and COD basis), refused unless the extension's
    contents ARE that template's kernel contents; it takes :data:`LCFA_PARTICLE_SIZE`. The zero-element TS solid is
    bentonite (:data:`BENTONITE_FORMULA`, its own mass, COD 0). Any other content is refused by name, never guessed."""
    from qsdsan import Component
    kernel = _kernel_contents()
    built = []
    for content in EXT.contents if contents is None else contents:
        cid = content.component_id
        size = LCFA_PARTICLE_SIZE.get(cid)
        if size is None:
            raise RuntimeError(f'the twin gives no phase to the LCFA component {cid!r} (LCFA_PARTICLE_SIZE)')
        if content.measured_as == 'COD':
            source = TWIN_TEMPLATES.get(cid)
            if source is None or source not in templates:
                raise RuntimeError(f'{cid}: the twin names no template component for this COD state (TWIN_TEMPLATES)')
            if not _same_content(kernel[source], content):
                raise RuntimeError(f'{cid}: the extension states {content!r}, not the contents of {source}, the twin component it copies')
            template = templates[source]
            cmp = template.copy(cid)
            cmp._CAS = cid
            cmp.particle_size = size
            if size == 'Particulate' and source == 'S_fa':
                cmp.f_Vmass_Totmass = 1.0
            cmp.description = f'{cid} (madm1_lcfa extension, contents of {template.ID})'
            cmp.i_NOD = None
        elif content.measured_as == 'TS' and all((content.content(e) == 0.0 for e in ('C', 'N', 'P', 'K', 'Mg'))):
            cmp = Component(cid, formula=BENTONITE_FORMULA, description='Bentonite, an inert sorbent dosed as TS (madm1_lcfa extension)', particle_size=size, degradability='Undegradable', organic=False)
            cmp.i_COD = 0.0
        else:
            raise RuntimeError(f'{cid}: the twin builds no component measured as {content.measured_as!r} with contents {content!r}')
        for element in ('C', 'N', 'P', 'K', 'Mg'):
            want = content.content(element)
            if cmp.formula:
                got = float(getattr(cmp, f'i_{element}') or 0.0)
                if not math.isclose(got, want, rel_tol=1e-12, abs_tol=1e-15):
                    raise RuntimeError(f'{cid}: i_{element} {got!r} from the formula {cmp.formula!r}, the extension states {want!r}')
            else:
                setattr(cmp, f'i_{element}', want)
        built.append(cmp)
    return built

def check_lcfa_component_positions(cmps: Any) -> None:
    """The extension's components sit together, in its order, immediately before H2O (create_madm1_cmps's placement:
    every core index the rate function reads stays put); the engine components it moves (S_Ca) are present."""
    ids = tuple(cmps.IDs)
    n = len(EXT.component_ids)
    if ids[-1] != 'H2O' or ids[-1 - n:-1] != EXT.component_ids:
        raise ValueError(f"the LCFA components must sit immediately before H2O in the extension's order {EXT.component_ids}; the set ends {ids[-1 - n:]}")
    missing = sorted(set(EXT.engine_components) - set(ids))
    if missing:
        raise ValueError(f'the LCFA extension moves {missing}, which the component set does not carry')

def lcfa_values(overrides: Optional[Mapping[str, float]]=None, *, basis: Optional[str]=None, base_values: Optional[Mapping[str, float]]=None, ext: Any=None) -> dict:
    """The S/Fe kernel's and the extension's values, with the model's own base-kernel values (``base_values``: the
    ModifiedADM1 arguments the extension reads), a NAMED inhibition basis (None: the extension's default) and
    ``overrides`` of the EXTENSION's own parameters only. A base-kernel parameter is the model's own argument, so
    naming one in ``overrides`` is refused (the base rows would not have moved with it); an unknown basis is refused by
    name."""
    overrides = dict(overrides or {})
    foreign = sorted(set(overrides) - _EXT_PARAMETER_NAMES)
    if foreign:
        raise ValueError(f"lcfa_parameters may set only the LCFA extension's own parameters; {foreign} are not (a base-kernel parameter is ModifiedADM1's own argument)")
    for name, value in overrides.items():
        _finite(value, f'lcfa_parameters[{name!r}]')
    if basis is not None and (not isinstance(basis, str) or basis not in EXT.bases):
        raise ValueError(f'lcfa_basis {basis!r} is not a named LCFA inhibition basis; the extension names {sorted(EXT.bases)}')
    base = {name: _finite(value, f'base value {name!r}') for name, value in (base_values or {}).items()}
    stray = sorted(set(base) - _KERNEL_PARAMETER_NAMES)
    if stray:
        raise RuntimeError(f'base values {stray} are not parameters of the S/Fe kernel')
    return lcfa_parameter_values({**base, **overrides}, basis=basis, extension=ext or EXT)

def lcfa_soap_calcium_per_cod(values: Mapping[str, float]) -> dict:
    """kg Ca per kg LCFA COD in each soap at ``values`` (nu MW_Ca / COD per mol, the kernel's own arithmetic): the
    calcium a soap state holds, which the QSDsan component (an LCFA COD pool) does not carry as i_Ca."""
    return {soap: float(values[nu]) * MW_CA * 0.001 / cod_per_mol for soap, (nu, cod_per_mol) in _SOAP_CALCIUM.items()}

def _read_symbols(ext: Any=None) -> tuple[set, set, set]:
    ext = ext or EXT
    rates = set().union(*(_symbols(p.rate) for p in ext.processes))
    factors = set().union(*(_symbols(f) for f in ext.factors.values()))
    stoich = set().union(*(_symbols(c) for p in ext.processes for c in p.stoichiometry.values()))
    return (rates, factors, stoich)

def lcfa_base_parameters_read(ext: Any=None) -> tuple:
    """The base-kernel parameters the extension reads (rates, factors, stoichiometry), the derived stoichiometric
    parameters (computed from them) excluded: the model must hand each its own value."""
    rates, factors, stoich = _read_symbols(ext)
    return tuple(sorted((rates | factors | stoich) & _KERNEL_PARAMETER_NAMES))

def lcfa_processes(cmps: Any, values: Mapping[str, float], *, processes: Optional[tuple]=None, ext: Any=None) -> list:
    """The extension's processes as QSDsan processes, in the extension's order: each LIQUID coefficient is the
    extension's own expression evaluated at ``values``; the conserved carriers (S_IC, S_IN, S_IP) are closed by QSDsan
    from the component contents (``conserved_for``), as the core table's and micro-aeration's are, for exactly the
    elements a row moves (the kernel's validator refuses a row that states a carrier). S_Ca, the engine component the
    soap rows move, is stated by the kernel and carries no carrier element. ``processes`` defaults to the extension's
    (``ext``: the model's form, None the default)."""
    from qsdsan import Process
    carriers = dict(MADM1_SFE_KERNEL.conserved_carriers)
    contents = {**_kernel_contents(), **{c.component_id: c for c in EXT.contents}}

    def content(cid, element):
        if cid in contents:
            return contents[cid].content(element)
        if cid in EXT.engine_components:
            return float(getattr(cmps[cid], f'i_{element}') or 0.0)
        raise RuntimeError(f'{cid} is neither a kernel, an extension nor an engine component')
    built = []
    for p in (ext or EXT).processes if processes is None else processes:
        reaction: dict = {cid: float(evaluate(coef, values)) for cid, coef in p.stoichiometry.items()}
        reference = p.reference_component
        if reaction.get(reference) != -1.0:
            raise RuntimeError(f'{p.process_id}: the reference {reference} carries {reaction.get(reference)!r}, not -1')
        moved = tuple((element for element in carriers if any((content(cid, element) != 0.0 for cid in reaction))))
        for element in moved:
            reaction[carriers[element]] = '?'
        built.append(Process(p.process_id, reaction=reaction, ref_component=reference, components=cmps, conserved_for=moved, parameters=()))
    return built

def lcfa_rate_parameters(cmps: Any, values: Mapping[str, float], *, u_unsat: float, live_params: Mapping[str, Any], expected_base: Mapping[str, float], process_ids: tuple, preceding_rate_count: int, ext: Any=None) -> dict:
    """What ``rhos_madm1`` needs to evaluate the extension (stored as ``params['lcfa']``).

    Fail-closed on a kernel the twin does not bind: every symbol a rate or factor reads must be the extension's own
    parameter, a liquid component of this set, a derived symbol in :data:`TWIN_DERIVED_SYMBOLS`, or a base parameter
    the model states (``expected_base``; live-bound where :data:`TWIN_BASE_PARAMETER_BINDINGS` binds it, and each live
    binding must read back the value the model was built with); the model's rows at every factor target and replaced
    index must be the kernel's processes there; and the extension's rows must follow ``preceding_rate_count`` rates
    directly, in its order, by process id. ``ext`` is the model's acetoclast form (:func:`lcfa_extension`; None: M1)."""
    ext = ext or EXT
    if ext.contents != EXT.contents:
        raise RuntimeError(f'{ext.extension_id} does not carry the component set the twin builds')
    for name, said in _KERNEL_STATEMENTS.items():
        statement = ext.derived_symbols.get(name, '')
        if said not in statement:
            bound = {'soap_smoothing': TWIN_SOAP_SMOOTHING, 'X_dec_sorbent': TWIN_X_DEC_SORBENT}[name]
            raise RuntimeError(f'the twin binds {name} = {bound!r}, the value the kernel stated for it ({said!r}); the kernel now states {statement!r}')
    if set(TWIN_DERIVED_SYMBOLS) != set(TWIN_BOUND_SYMBOLS):
        raise RuntimeError(f'the LCFA extension asks for derived symbols {sorted(set(TWIN_DERIVED_SYMBOLS))}; the twin binds {sorted(TWIN_BOUND_SYMBOLS)}')
    rates_read, factors_read, _ = _read_symbols(ext)
    liquid = set(cmps.IDs)
    base_read = sorted((rates_read | factors_read) - _EXT_PARAMETER_NAMES - liquid - set(TWIN_DERIVED_SYMBOLS))
    unbound = [name for name in base_read if name not in expected_base]
    if unbound:
        raise RuntimeError(f'the LCFA extension reads {unbound}, which the twin does not bind')
    kernel = {'MW_N': float(values['MW_N']), 'MW_P': float(values['MW_P'])}
    live = tuple((name for name in base_read if name in TWIN_BASE_PARAMETER_BINDINGS))
    for name in base_read:
        want = float(expected_base[name])
        if not math.isclose(float(values[name]), want, rel_tol=1e-12, abs_tol=0.0):
            raise RuntimeError(f'the LCFA values carry {name} = {values[name]!r}, the model was built with {want!r}')
        if name in live:
            got = TWIN_BASE_PARAMETER_BINDINGS[name](live_params, kernel)
            if not math.isclose(got, want, rel_tol=1e-12, abs_tol=0.0):
                raise RuntimeError(f"the twin's live binding of {name} reads {got!r}, the model was built with {want!r}")
    kernel_rows = {p.index: p.process_id for p in MADM1_SFE_KERNEL.processes}
    for index in (*ext.factors, *ext.replaced_process_indices):
        if process_ids[index] != kernel_rows[index]:
            raise RuntimeError(f"the model's row {index} is {process_ids[index]!r}, the kernel's is {kernel_rows[index]!r}: an LCFA factor or replacement would land on the wrong row")
    if len(process_ids) != preceding_rate_count + len(ext.processes):
        raise RuntimeError(f'{len(process_ids)} processes compiled; {preceding_rate_count} + {len(ext.processes)} expected')
    for offset, p in enumerate(ext.processes):
        if process_ids[preceding_rate_count + offset] != p.process_id:
            at = process_ids.index(p.process_id) if p.process_id in process_ids else None
            raise RuntimeError(f'{p.process_id} compiled at {at}, expected {preceding_rate_count + offset} (after the {preceding_rate_count} rates before it)')
    state_read = sorted((rates_read | factors_read) & liquid)
    factors: dict = {}
    for index, factor in sorted(ext.factors.items()):
        key = factor.sha256
        if key not in factors:
            factors[key] = {'name': FACTOR_NAMES.get(key, f'factor_{index}'), 'function': compile_expression(factor), 'rows': []}
        factors[key]['rows'].append(int(index))
    ca = cmps.index('S_Ca')
    return {'extension_id': ext.extension_id, 'sha256': ext.sha256, 'form': ext.acetoclast_form, 'process_ids': tuple((p.process_id for p in ext.processes)), 'values': {name: float(v) for name, v in values.items()}, 'kernel': kernel, 'live_parameters': live, 'state_symbols': tuple(((cid, int(cmps.index(cid))) for cid in state_read)), 'factors': tuple(((f['name'], f['function'], np.asarray(f['rows'], dtype=int)) for f in factors.values())), 'replaced_indices': np.asarray(ext.replaced_process_indices, dtype=int), 'rates': tuple((compile_expression(p.rate) for p in ext.processes)), 'rate_offset': int(preceding_rate_count), 'u_unsat': lcfa_u_unsat(u_unsat), 'ca_index': int(ca), 'ca_mol_L_per_kg_m3': 1.0 / float(cmps.S_Ca.chem_MW)}

def bind_lcfa_u_unsat(params: dict, *, u_unsat: float) -> float:
    """Restate ``u_unsat`` on a built model (a feed whose lipid blend changed): the caller's statement, never a
    default. Returns the bound value."""
    block = params.get('lcfa') if isinstance(params, dict) else None
    if block is None:
        raise ValueError('the model does not compile the LCFA extension: there is no u_unsat to bind')
    block['u_unsat'] = lcfa_u_unsat(u_unsat)
    return block['u_unsat']

def lcfa_symbols(state_arr: Any, params: Mapping[str, Any], pH: float, speciation: Optional[Mapping]=None):
    """The symbols the extension's rates and factors read at the twin's own state: its values, the LIVE base
    parameters, the zero-clamped state inventories and the derived symbols (returned second, the twin's diagnostics).
    ``speciation`` is the Davies solve rhos_madm1 made for this state (``pcm_speciation``); None is the caller-fixed pH
    path, where the base model's own convention is the ideal limit."""
    block = params['lcfa']
    if block['u_unsat'] is None:
        raise LcfaFeedError('the LCFA extension states no u_unsat (bind_lcfa_u_unsat); it is never defaulted')
    symbols = dict(block['values'])
    kernel = block['kernel']
    for name in block['live_parameters']:
        symbols[name] = TWIN_BASE_PARAMETER_BINDINGS[name](params, kernel)
    for cid, index in block['state_symbols']:
        symbols[cid] = max(float(state_arr[index]), 0.0)
    if speciation is not None:
        log_gamma = speciation['log_gamma']
        gamma_1 = 10.0 ** float(log_gamma[1])
        a_ca = max(float(speciation['species_M']['Ca']), 0.0) * float(speciation['molar_to_molal']) * 10.0 ** float(log_gamma[2])
    else:
        gamma_1 = 1.0
        a_ca = max(float(state_arr[block['ca_index']]), 0.0) * block['ca_mol_L_per_kg_m3']
    derived = {'H_ion': 10.0 ** (-float(pH)), 'a_Ca': a_ca, 'gamma_1': gamma_1, 'u_unsat': float(block['u_unsat']), 'soap_smoothing': TWIN_SOAP_SMOOTHING, 'X_dec_sorbent': TWIN_X_DEC_SORBENT}
    symbols.update(derived)
    return (symbols, derived)

def apply_lcfa_factors(rhos: Any, symbols: Mapping[str, float], block: Mapping[str, Any]) -> dict:
    """Multiply the extension's factors onto exactly the base rows it names and set each REPLACED row's rate to zero
    (in place). Returns the factor values by their kernel names."""
    out = {}
    for name, function, rows in block['factors']:
        value = function(symbols)
        rhos[rows] *= value
        out[name] = value
    rhos[block['replaced_indices']] = 0.0
    return out

def lcfa_rates(symbols: Mapping[str, float], block: Mapping[str, Any]) -> np.ndarray:
    """The extension's rates (kg reference component per m3 of liquid per day; sorption and soap rows are NET
    rates whose sign is the direction), in its order, at ``symbols`` (:func:`lcfa_symbols`)."""
    return np.fromiter((f(symbols) for f in block['rates']), dtype=float, count=len(block['rates']))
