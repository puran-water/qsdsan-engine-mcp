"""
mASM2d - Modified Activated Sludge Model 2d defaults and component creation.

mASM2d extends ASM2d (19 components) with:
  - S_IC (inorganic carbon, replaces S_ALK)
  - S_K, S_Mg, S_Ca, S_Na, S_Cl (major ions)
  - S_N2 (dissolved nitrogen from denitrification)
  - 9 precipitate species (CaCO3, struvite, newberyite, ACP, MgCO3,
    AlOH, AlPO4, FeOH, FePO4)

Total: 31 components.

The underlying QSDsan process model is still ASM2d — mASM2d is an extended
component set that tracks ions and precipitates alongside the biological
kinetics. The extra species are inert w.r.t. ASM2d kinetics but participate
in chemical precipitation equilibria (handled externally).

Usage:
    from models.masm2d import DEFAULT_MASM2D_KWARGS, DEFAULT_MASM2D_DOMESTIC_WW
    from models.masm2d import create_masm2d_components
"""
import logging
from typing import Dict, Any
logger = logging.getLogger(__name__)
DEFAULT_MASM2D_KWARGS: Dict[str, float] = {'iN_SI': 0.01, 'iN_SF': 0.03, 'iN_XI': 0.02, 'iN_XS': 0.04, 'iN_BM': 0.07, 'iP_SI': 0.0, 'iP_SF': 0.01, 'iP_XI': 0.01, 'iP_XS': 0.01, 'iP_BM': 0.02, 'iTSS_XI': 0.75, 'iTSS_XS': 0.75, 'iTSS_BM': 0.9, 'f_SI': 0.0, 'Y_H': 0.625, 'f_XI_H': 0.1, 'Y_PAO': 0.625, 'Y_PO4': 0.4, 'Y_PHA': 0.2, 'f_XI_PAO': 0.1, 'Y_A': 0.24, 'f_XI_AUT': 0.1, 'K_h': 3.0, 'eta_fe': 0.4, 'K_O2': 0.2, 'K_X': 0.1, 'mu_H': 6.0, 'q_fe': 3.0, 'b_H': 0.4, 'K_O2_H': 0.05, 'K_F': 4.0, 'K_fe': 4.0, 'K_A_H': 4.0, 'K_NH4_H': 0.05, 'K_P_H': 0.01, 'K_ALK_H': 0.1, 'q_PHA': 3.0, 'q_PP': 1.5, 'mu_PAO': 1.0, 'b_PAO': 0.2, 'b_PP': 0.2, 'b_PHA': 0.2, 'K_O2_PAO': 0.2, 'K_A_PAO': 4.0, 'K_NH4_PAO': 0.05, 'K_PS': 0.2, 'K_P_PAO': 0.01, 'K_ALK_PAO': 0.1, 'K_PP': 0.01, 'K_MAX': 0.34, 'K_IPP': 0.02, 'K_PHA': 0.01, 'mu_AUT': 1.0, 'b_AUT': 0.15, 'K_O2_AUT': 0.5, 'K_NH4_AUT': 1.0, 'K_ALK_AUT': 0.5, 'K_P_AUT': 0.01, 'k_PRE': 1.0, 'k_RED': 0.6, 'K_ALK_PRE': 0.5, 'eta_NO3': 0.5, 'eta_NO3_H': 0.5, 'eta_NO3_PAO': 0.5, 'K_NO3_H': 0.8, 'K_NO3': 0.8, 'K_NO3_PAO': 0.8}
DEFAULT_MASM2D_DOMESTIC_WW: Dict[str, float] = {'S_O2': 0.0, 'S_I': 10, 'X_I': 120, 'S_F': 75, 'S_A': 20, 'S_NH4': 17, 'S_NO3': 0.5, 'S_PO4': 9, 'X_S': 100, 'X_H': 5, 'X_PAO': 5, 'X_PP': 0, 'X_PHA': 10, 'X_AUT': 5, 'H2O': 1000000.0, 'S_IC': 48, 'S_K': 15, 'S_Mg': 10, 'S_Ca': 50, 'S_Na': 80, 'S_Cl': 100, 'S_N2': 0, 'X_CaCO3': 0, 'X_struv': 0, 'X_newb': 0, 'X_ACP': 0, 'X_MgCO3': 0, 'X_AlOH': 0, 'X_AlPO4': 0, 'X_FeOH': 0, 'X_FePO4': 0}

def create_masm2d_components(set_thermo: bool=True):
    """Return upstream QSDsan's native 31-component ``mASM2d`` package."""
    from qsdsan import process_models as pc
    return pc.create_masm2d_cmps(set_thermo=set_thermo)

def create_masm2d_2n_components(set_thermo: bool=True):
    """Return the 33-component TWO-STEP nitrification (``mASM2d2N``) package.

    Extends the stock 31-component mASM2d set by (a) inserting a distinct nitrite state ``S_NO2``
    right after ``S_NO3`` and (b) splitting the lumped autotroph ``X_AUT`` into ammonia-oxidising
    ``X_AOB`` (NH4->NO2) and nitrite-oxidising ``X_NOB`` (NO2->NO3). Component order (state_arr):

        S_O2 S_N2 S_NH4 S_NO3 S_NO2 S_PO4 S_F S_A S_I S_IC S_K S_Mg
        X_I X_S X_H X_PAO X_PP X_PHA X_AOB X_NOB
        S_Ca X_CaCO3 X_struv X_newb X_ACP X_MgCO3 X_AlOH X_AlPO4 X_FeOH X_FePO4 S_Na S_Cl H2O

    QSDsan auto-derives ``S_NO2`` i_COD = -48/14 (so the Petersen COD-conservation ``?`` solver
    yields the correct per-step O2) and i_charge = -1/14 (so nitrite enters ``solve_pH`` correctly).
    ``X_AOB``/``X_NOB`` inherit the mASM2d ``X_AUT`` composition (i_N 0.08615, i_P 0.02154, i_mass 0.9).
    This is additive: it does NOT touch the stock ``create_masm2d_components`` / ``mASM2d`` model.
    """
    import qsdsan as qs
    from qsdsan import Component, Components, process_models as pc
    base = pc.create_masm2d_cmps(set_thermo=False)
    ion_kwargs = dict(particle_size='Soluble', degradability='Undegradable', organic=False)
    S_NO2 = Component.from_chemical('S_NO2', chemical='NO2-', measured_as='N', description='Nitrite nitrogen', **ion_kwargs)
    S_NO2.i_NOD = None
    X_AUT = base.X_AUT
    X_AOB = X_AUT.copy('X_AOB')
    X_AOB.description = 'Ammonia-oxidizing bacteria (NH4->NO2)'
    X_NOB = X_AUT.copy('X_NOB')
    X_NOB.description = 'Nitrite-oxidizing bacteria (NO2->NO3)'
    new = []
    for c in base:
        if c.ID == 'X_AUT':
            new.extend([X_AOB, X_NOB])
            continue
        new.append(c)
        if c.ID == 'S_NO3':
            new.append(S_NO2)
    cmps = Components(new)
    cmps.default_compile(ignore_inaccurate_molar_weight=True, adjust_MW_to_measured_as=True)
    if set_thermo:
        qs.set_thermo(cmps)
    return cmps
import os as _os
import numpy as _np
from qsdsan import Processes as _Processes, CompiledProcesses as _CompiledProcesses
from math import exp as _exp
from math import isfinite as _isfinite
from collections.abc import Mapping as _Mapping
from importlib import import_module as _import_module
from inspect import signature as _signature
from qsdsan.process_models import Monod as _Monod, ion_speciation as _ion_speciation
from qsdsan.process_models._asm2d import acid_base_rxn as _acid_base_rxn
from qsdsan.utils import ospath as _ospath, data_path as _qs_data_path, load_data as _load_data
from scipy.optimize import brenth as _brenth
from thermosteam import settings as _tmo_settings
from . import nox_n_source as _NOX
from .physicality import ph_solve_failures as _shared_ph_solve_failures, record_ph_solve_failure as _record_ph_solve_failure, reset_ph_solve_failures as _shared_reset_ph_solve_failures
_MASM2D_2N_TSV = _os.path.join(_os.path.dirname(__file__), 'process_data', '_masm2d_2n.tsv')
_MMP_TSV = _ospath.join(_qs_data_path, 'process_data/_mmp.tsv')
_S_O2, _S_N2, _S_NH4, _S_NO3, _S_NO2, _S_PO4, _S_F, _S_A, _S_I, _S_IC, _S_K, _S_Mg, _X_I, _X_S, _X_H, _X_PAO, _X_PP, _X_PHA, _X_AOB, _X_NOB, _S_Ca, _X_CaCO3, _X_struv, _X_newb, _X_ACP, _X_MgCO3, _X_AlOH, _X_AlPO4, _X_FeOH, _X_FePO4, _S_Na, _S_Cl = range(32)
_N_BIO = 25
_N_PRECIP = 7

def solve_pH_2n(state_arr, Ka, unit_conversion):
    """pH solve for the 33-component two-step set; NOx charge = S_NO3 + S_NO2."""
    m = state_arr[:32] * unit_conversion[:32] * 0.001
    ions = _np.array([m[_S_K], m[_S_Mg], m[_S_Ca], m[_S_Na], m[_S_Cl], m[_S_NO3] + m[_S_NO2], m[_S_NH4], m[_S_IC], m[_S_PO4], m[_S_A]])
    try:
        return _brenth(_acid_base_rxn, 1e-14, 1.0, args=(ions, Ka), xtol=1e-12, maxiter=100)
    except (ValueError, RuntimeError, FloatingPointError):
        _record_ph_solve_failure('masm2d_2n')
        return 1e-07

def ph_solve_failures() -> int:
    """Number of pH-solve fallbacks recorded since :func:`reset_ph_solve_failures`."""
    return _shared_ph_solve_failures('masm2d_2n')

def reset_ph_solve_failures() -> None:
    """Zero the pH-solve failure counter, typically at the start of a replay segment."""
    _shared_reset_ph_solve_failures('masm2d_2n')

def _M(S, K):
    S = S if S > 0 else 0.0
    d = K + S
    return S / d if d > 0 else 0.0

def _inhib(S_free, KI):
    """Non-competitive Anthonisen inhibition KI/(KI+S_free), bounded [0,1]."""
    if KI is None or KI <= 0:
        return 1.0
    v = KI / (KI + (S_free if S_free > 0 else 0.0))
    return 1.0 if v > 1.0 else 0.0 if v < 0.0 else v

def _aob_ic_limitation(p, S_IC, h, Kc1, Kc2):
    """Inorganic-carbon limitation factor of the ammonia oxidisers, 1.0 when the term is off (the default).

    One definition for both two-step models: ``rhos_masm2d_2n`` (where the sources, the species question and the
    origin correction are discussed) multiplies the nitritation rate by it, the N2O variant its ammonia-oxidation
    (AMO) step. ``ic_basis`` selects the origin-corrected Guisasola et al. 2007 sigmoid; ``K_HCO3_AOB`` > 0 the older
    Monod / Hill form on bicarbonate.
    """
    ic_basis = p.get('ic_basis', None)
    if ic_basis:
        _co2, _hco3, _co3 = S_IC * _ion_speciation(h, Kc1, Kc2)
        _a = p.get('ic_sigmoid_a', 0.0)
        _k = p.get('ic_sigmoid_k', 1.0)
        _x = max(_co2 if ic_basis == 'co2' else S_IC, 0.0)
        _z = (_x - _a) / _k
        _f = 1.0 / (1.0 + _exp(-_z)) if _z > -700.0 else 0.0
        _f0 = 1.0 / (1.0 + _exp(_a / _k)) if _a / _k < 700.0 else 0.0
        return min(max((_f - _f0) / (1.0 - _f0), 0.0), 1.0) if _f0 < 1.0 else 1.0
    if p.get('K_HCO3_AOB', 0.0) > 0:
        K_hco3 = p['K_HCO3_AOB']
        _co2, _hco3, _co3 = S_IC * _ion_speciation(h, Kc1, Kc2)
        n = p.get('n_HCO3_AOB', 1.0)
        if n == 1.0:
            return _M(max(_hco3, 0.0), K_hco3)
        _b = max(_hco3, 0.0) ** n
        return _b / (K_hco3 ** n + _b) if _b > 0 else 0.0
    return 1.0

def _aob_low_ph_limitation(p, h):
    """Low-pH cessation factor of the ammonia oxidisers (Fumasoli et al. 2015 Model 3), 1.0 when the term is off
    (``pH_min_AOB`` None, the default). One definition for both two-step models; discussed in ``rhos_masm2d_2n``."""
    ph_min = p.get('pH_min_AOB')
    if ph_min is None:
        return 1.0
    pH_now = -_np.log10(max(h, 1e-14))
    if pH_now <= ph_min:
        return 0.0
    return 1.0 - 10.0 ** (p.get('K_pH_AOB', 2.3) * (ph_min - pH_now))

def rhos_masm2d_2n(state_arr, params, acceptor_dependent_decay=True, h=None):
    """Process rates for two-step nitrification/denitrification mASM2d with FA/FNA inhibition.

    Layout: 25 biological processes then 7 precipitation. pH is solved BEFORE the nitrifier rates
    so free NH3 (FA) and free HNO2 (FNA) — derived from the model's own equilibrium constants —
    modulate AOB/NOB via non-competitive inhibition. Temperature enters only through the (fixed)
    equilibrium constants, so no per-RHS temperature argument is needed.
    """
    p = params
    cmps = p['cmps']
    if 'mass2mol' not in p:
        p['mass2mol'] = cmps.i_mass / cmps.chem_MW
    m2m = p['mass2mol']
    s = _np.maximum(state_arr, 0.0)
    S_O2, S_NH4, S_NO3, S_NO2, S_PO4, S_F, S_A = (s[_S_O2], s[_S_NH4], s[_S_NO3], s[_S_NO2], s[_S_PO4], s[_S_F], s[_S_A])
    S_IC = s[_S_IC]
    X_H, X_PAO, X_PP, X_PHA, X_AOB, X_NOB, X_S = (s[_X_H], s[_X_PAO], s[_X_PP], s[_X_PHA], s[_X_AOB], s[_X_NOB], s[_X_S])
    rhos = _np.zeros(_N_BIO + _N_PRECIP)
    Ka = p['Ka']
    Kw, Knh, Kc1, Kc2, Kp1, Kp2, Kp3, Kac = Ka
    if h is None:
        h = solve_pH_2n(s, Ka, m2m)
    FA = S_NH4 * Knh / (Knh + h)
    Ka_hno2 = p['Ka_hno2']
    FNA = S_NO2 * h / (Ka_hno2 + h)
    NOx = S_NO3 + S_NO2
    aero_h = _M(S_O2, p['K_O2'])
    if X_H > 0:
        hyd = p['k_h'] * _M(X_S / X_H, p['K_X']) * X_H
    else:
        hyd = 0.0
    rhos[0] = hyd * aero_h
    rhos[1] = hyd * p['eta_NO3'] * (1 - aero_h) * _M(NOx, p['K_NO3'])
    rhos[2] = hyd * p['eta_fe'] * (1 - aero_h) * (1 - _M(NOx, p['K_NO3']))
    if S_F + S_A > 0 and X_H > 0:
        nut_H = _M(S_NH4, p['K_NH4_H']) * _M(S_PO4, p['K_P_H'])
        base_F = p['mu_H'] * nut_H * _M(S_F, p['K_F']) * S_F / (S_F + S_A) * X_H
        base_A = p['mu_H'] * nut_H * _M(S_A, p['K_A_H']) * S_A / (S_F + S_A) * X_H
        o2_H = _M(S_O2, p['K_O2_H'])
        anox_H = 1 - o2_H
        rhos[3] = base_F * o2_H
        rhos[4] = base_A * o2_H
        rhos[5] = base_F * p['eta_NO3_H'] * anox_H * _M(S_NO3, p['K_NO3_H'])
        rhos[6] = base_F * p['eta_NO2_H'] * anox_H * _M(S_NO2, p['K_NO2_H'])
        rhos[7] = base_A * p['eta_NO3_H'] * anox_H * _M(S_NO3, p['K_NO3_H'])
        rhos[8] = base_A * p['eta_NO2_H'] * anox_H * _M(S_NO2, p['K_NO2_H'])
        rhos[9] = p['q_fe'] * (1 - o2_H) * (1 - _M(NOx, p['K_NO3_H'])) * _M(S_F, p['K_fe']) * X_H
    hlys = p['b_H'] * X_H
    if acceptor_dependent_decay:
        o2_H = _M(S_O2, p['K_O2_H'])
        hlys *= o2_H + p['eta_NO3_Hl'] * (1 - o2_H) * _M(NOx, p['K_NO3_H'])
    rhos[10] = hlys
    if X_PAO > 0:
        pp_pao = X_PP / X_PAO
        pha_pao = X_PHA / X_PAO
        rhos[11] = p['q_PHA'] * _M(S_A, p['K_A_PAO']) * _M(pp_pao, p['K_PP']) * X_PAO
        stor = p['q_PP'] * _M(pha_pao, p['K_PHA']) * _M(p['K_MAX'] - pp_pao, p['K_IPP']) * _M(S_PO4, p['K_P_S']) * X_PAO
        o2_PAO = _M(S_O2, p['K_O2_PAO'])
        rhos[12] = stor * o2_PAO
        rhos[13] = stor * p['eta_NO3_PAO'] * (1 - o2_PAO) * _M(S_NO3, p['K_NO3_PAO'])
        rhos[14] = stor * p['eta_NO2_PAO'] * (1 - o2_PAO) * _M(S_NO2, p['K_NO2_PAO'])
        grow = p['mu_PAO'] * _M(S_NH4, p['K_NH4_PAO']) * _M(S_PO4, p['K_P_PAO']) * _M(pha_pao, p['K_PHA']) * X_PAO
        rhos[15] = grow * o2_PAO
        rhos[16] = grow * p['eta_NO3_PAO'] * (1 - o2_PAO) * _M(S_NO3, p['K_NO3_PAO'])
        rhos[17] = grow * p['eta_NO2_PAO'] * (1 - o2_PAO) * _M(S_NO2, p['K_NO2_PAO'])
        plys = p['b_PAO'] * X_PAO
        pplys = p['b_PP'] * X_PP
        phalys = p['b_PHA'] * X_PHA
        if acceptor_dependent_decay:
            sw = o2_PAO + p['eta_NO3_PAOl'] * (1 - o2_PAO) * _M(NOx, p['K_NO3_PAO'])
            plys *= sw
            pplys *= o2_PAO + p['eta_NO3_PPl'] * (1 - o2_PAO) * _M(NOx, p['K_NO3_PAO'])
            phalys *= o2_PAO + p['eta_NO3_PHAl'] * (1 - o2_PAO) * _M(NOx, p['K_NO3_PAO'])
        rhos[18] = plys
        rhos[19] = pplys
        rhos[20] = phalys
    nut_P = _M(S_PO4, p['K_P_AUT'])
    ic_lim = _aob_ic_limitation(p, S_IC, h, Kc1, Kc2)
    ph_lim = _aob_low_ph_limitation(p, h)
    rhos[21] = p['mu_AOB'] * X_AOB * _M(S_O2, p['K_O2_AOB']) * _M(S_NH4, p['K_NH4_AOB']) * nut_P * ic_lim * ph_lim * _inhib(FA, p['KI_FA_AOB']) * _inhib(FNA, p['KI_FNA_AOB'])
    rhos[22] = p['mu_NOB'] * X_NOB * _M(S_O2, p['K_O2_NOB']) * _M(S_NO2, p['K_NO2_NOB']) * nut_P * _inhib(FA, p['KI_FA_NOB']) * _inhib(FNA, p['KI_FNA_NOB'])
    aob_dec = p['b_AOB'] * X_AOB
    nob_dec = p['b_NOB'] * X_NOB
    if acceptor_dependent_decay:
        o2_A = _M(S_O2, p['K_O2_AOB'])
        o2_N = _M(S_O2, p['K_O2_NOB'])
        aob_dec *= o2_A + p['eta_NO3_AUTl'] * (1 - o2_A) * _M(NOx, p['K_NO3_AUT'])
        nob_dec *= o2_N + p['eta_NO3_AUTl'] * (1 - o2_N) * _M(NOx, p['K_NO3_AUT'])
    rhos[23] = aob_dec
    rhos[24] = nob_dec
    S_Ca, S_Mg = (s[_S_Ca], s[_S_Mg])
    X_CaCO3, X_struv, X_newb, X_ACP, X_MgCO3, X_AlOH, X_FeOH = (s[_X_CaCO3], s[_X_struv], s[_X_newb], s[_X_ACP], s[_X_MgCO3], s[_X_AlOH], s[_X_FeOH])
    nh4 = S_NH4 * h / (Knh + h)
    co2, hco3, co3 = S_IC * _ion_speciation(h, Kc1, Kc2)
    h3po4, h2po4, hpo4, po4 = S_PO4 * _ion_speciation(h, Kp1, Kp2, Kp3)
    Ksp = p['Ksp']
    SI = (S_Ca * co3 / Ksp[0]) ** (1 / 2)
    if SI > 1:
        rhos[25] = X_CaCO3 * (SI - 1) ** 2
    SI = (S_Mg * nh4 * po4 / Ksp[1]) ** (1 / 3)
    if SI > 1:
        rhos[26] = X_struv * (SI - 1) ** 3
    SI = (S_Mg * hpo4 / Ksp[2]) ** (1 / 2)
    if SI > 1:
        rhos[27] = X_newb * (SI - 1) ** 2
    SI = (S_Ca ** 3 * po4 ** 2 / Ksp[3]) ** (1 / 5)
    if SI > 1:
        rhos[28] = X_ACP * (SI - 1) ** 2
    SI = (S_Mg * co3 / Ksp[4]) ** (1 / 2)
    if SI > 1:
        rhos[29] = X_MgCO3 * (SI - 1) ** 2
    rhos[30] = X_AlOH * po4 * _M(X_AlOH, p['K_AlOH'])
    rhos[31] = s[_X_FeOH] * po4 * _M(s[_X_FeOH], p['K_FeOH'])
    rhos[25:32] *= p['k_mmp']
    return rhos

def generate_masm2d_inoculum(target_mlvss_mg_L: float=3500.0, x_aut_fraction: float=0.05, x_pao_fraction: float=0.1, x_h_fraction: float=0.8, include_substrate: bool=True, include_nutrients: bool=True) -> Dict[str, float]:
    """Generate reactor initial concentrations for mASM2d systems.

    Extends the ASM2d inoculum generator with mASM2d-specific fields:
    S_IC (instead of S_ALK), ions, and precipitates.

    Args:
        target_mlvss_mg_L: Target MLVSS (mg VSS/L). Default 3500.
        x_aut_fraction: Fraction of MLVSS as nitrifiers.
        x_pao_fraction: Fraction of MLVSS as PAOs.
        x_h_fraction: Fraction of MLVSS as heterotrophs.
        include_substrate: Include background substrate.
        include_nutrients: Include background nutrients.

    Returns:
        Dict of component concentrations suitable for
        ``reactor.set_init_conc(**inoculum)``.
    """
    from qsdsan_engine_mcp.utils.aerobic_inoculum_generator import generate_aerobic_inoculum
    base = generate_aerobic_inoculum(target_mlvss_mg_L=target_mlvss_mg_L, x_aut_fraction=x_aut_fraction, x_pao_fraction=x_pao_fraction, x_h_fraction=x_h_fraction, include_substrate=include_substrate, include_nutrients=include_nutrients)
    s_alk = base.pop('S_ALK', 200.0)
    base['S_IC'] = s_alk * 12.0 / 50.0
    base['S_K'] = 15.0
    base['S_Mg'] = 10.0
    base['S_Ca'] = 50.0
    base['S_Na'] = 80.0
    base['S_Cl'] = 100.0
    for precip in ('X_CaCO3', 'X_struv', 'X_newb', 'X_ACP', 'X_MgCO3', 'X_AlOH', 'X_AlPO4', 'X_FeOH', 'X_FePO4'):
        base[precip] = 0.0
    logger.info('Generated mASM2d inoculum: MLVSS=%.0f mg/L, S_IC=%.1f mg-C/L, X_AUT=%.0f mg COD/L', target_mlvss_mg_L, base['S_IC'], base.get('X_AUT', 0))
    return base
_R_L_ATM = 0.0820573
NITRIFIER_RATES_RULE = "a two-step nitrification model built at a stated temperature takes its nitrifier growth and decay at that temperature from the house nitrification temperature basis (its nitrifier_rates_at, the above-optimum growth term opt-in), the one the nitrification twin uses, written by models.masm2d.set_nitrifier_rates and recorded on the model as nitrifier_rates; a rate the caller states is written as given and named in that record; a model built with no temperature keeps its constructor values. mASM2d2N takes mu_AOB, mu_NOB, b_AOB and b_NOB as the basis gives them; mASM2d2N_N2O takes mu_NOB, b_AOB and b_NOB as given and carries ammonia-oxidiser growth as the basis's temperature factor mu_AOB(T) / mu_AOB(20 C) on its own 20 C q_AOB_AMO and q_AOB_HAO, the two rates its source file gives the growth-rate temperature dependency (the N2O pathway rates carry none there, and none here). Refused by name: a model that is not a two-step model, a rate name the model does not carry, a rate that is not a finite number >= 0, a basis that misses a rate or has no positive 20 C reference, a source that is not text"
NITRIFIER_BASIS_NAMES = ('mu_AOB', 'mu_NOB', 'b_AOB', 'b_NOB', 'mu_AOB_20C')

class NitrifierRatesRefused(ValueError):
    """A nitrifier rate set a two-step model cannot take; the message names it (NITRIFIER_RATES_RULE)."""

def _checked_rates(rates, names, what):
    """``rates`` as {name: finite float >= 0} over ``names``, or a refusal naming the entry."""
    if rates is None:
        return {}
    if not isinstance(rates, _Mapping):
        raise NitrifierRatesRefused(f'{what} must map a rate name to its value in 1/d, got {rates!r}')
    unknown = sorted((str(key) for key in rates if key not in names))
    if unknown:
        raise NitrifierRatesRefused(f'{what} names {unknown}; the rates this model carries are {list(names)} ({NITRIFIER_RATES_RULE})')
    checked = {}
    for name in names:
        if name not in rates:
            continue
        value = rates[name]
        number = None
        if value is not None and (not isinstance(value, (bool, str, bytes))):
            try:
                number = float(value)
            except (TypeError, ValueError):
                number = None
        if number is None or not _isfinite(number) or number < 0:
            raise NitrifierRatesRefused(f'{what}: {name}={value!r} is not a finite number >= 0 in 1/d')
        checked[name] = number
    return checked

def _nitrifier_rates_record(model, *, from_basis=(), stated=(), source, at=None):
    params = model.rate_function._params
    held = model.__dict__.get('nitrification_extensions') or {}
    return {'rates_per_d': {name: float(params[name]) for name in type(model)._nitrifier_rate_params}, 'from_basis': sorted(from_basis), 'stated': sorted(stated), 'source': source, 'basis_at': dict(at) if at is not None else None, 'nitrification_extensions': {'setting': held.get('setting', 'house'), 'off': list(held.get('off') or ())}}
NITRIFICATION_EXTENSIONS_RULE = "nitrification_extensions on a two-step model constructor is 'house' (the default: every extension as its arguments state it, nothing written), 'upstream' or {extension name: bool}, read from the one registry engineering_utils.heuristics.nitrification.extensions (its NITRIFICATION_EXTENSIONS_RULE states what each value does and what is refused by name). What the setting writes replaces the constructor's values before the model is used; the setting, the extensions it switched off, the values it took from upstream and each extension's state are left on the model as nitrification_extensions and echoed in its nitrifier_rates record. A model built with the equilibrium constants switched off keeps them through set_temperature; one built with the temperature basis switched off refuses a basis in set_nitrifier_rates; one built with the live pH solve switched off refuses it in set_pH_ctrl (a held pH is still taken). Where the registry is not installed only 'house' builds"
_EQUILIBRIUM_AT_TEMPERATURE = 'equilibrium_constants_at_temperature'
_RATES_AT_TEMPERATURE = 'nitrifier_rates_at_temperature'
_ABOVE_OPTIMUM = 'above_optimum_growth'
_LIVE_PH_SOLVE = 'live_ph_solve'
_OXIDISED_N_GROWTH_SOURCE = 'oxidised_n_growth_source'

class NitrificationExtensionsRefused(ValueError):
    """A nitrification_extensions setting a model cannot take; the message names it (NITRIFICATION_EXTENSIONS_RULE)."""

def nitrification_extensions_registry():
    """The house registry module, or None where it is not installed (the published engine package)."""
    try:
        return _import_module('puran_mcp_support.engineering.heuristics.nitrification.extensions')
    except ModuleNotFoundError as error:
        name = error.name or ''
        if name != 'engineering_utils' and (not name.startswith('puran_mcp_support.engineering.')):
            raise
        return None

def nitrification_extensions_plan(setting, model_type, cls, given):
    """NITRIFICATION_EXTENSIONS_RULE: what ``setting`` writes on a ``model_type`` model of class ``cls`` built with
    the constructor values ``given``, as (the constructor parameters to replace, the record the model keeps)."""
    registry = nitrification_extensions_registry()
    if registry is None:
        if setting is None or (isinstance(setting, (str, _Mapping)) and (setting == 'house' or setting == {})):
            return ({}, {'setting': 'house', 'stated': 'house', 'model_type': model_type, 'off': [], 'constants': {}, 'extensions': None, 'registry': None})
        raise NitrificationExtensionsRefused(f'{model_type}: nitrification_extensions={setting!r} needs the house registry engineering_utils.heuristics.nitrification.extensions, which is not installed here ({NITRIFICATION_EXTENSIONS_RULE})')
    defaults = {name: parameter.default for name, parameter in _signature(cls.__new__).parameters.items() if parameter.default is not parameter.empty}
    try:
        planned = registry.plan(setting, model_type, given, defaults)
    except registry.NitrificationExtensionsRefused as error:
        raise NitrificationExtensionsRefused(f'{model_type}: {error}') from None
    record = {key: planned[key] for key in ('setting', 'stated', 'model_type', 'off', 'constants', 'extensions')}
    record['registry'] = registry.__name__
    return (planned['overrides'], record)

def _constructed_rates_source(model, text):
    """The source of a constructor's nitrifier_rates record: ``text``, then each rate the model's
    nitrification_extensions setting set and from what (nothing added on 'house')."""
    constants = (model.__dict__.get('nitrification_extensions') or {}).get('constants') or {}
    written = [f'{name} {constants[name]['from']}' for name in type(model)._nitrifier_rate_params if str((constants.get(name) or {}).get('from', '')).startswith('upstream')]
    if not written:
        return text
    return f'{text}; set by nitrification_extensions: {', '.join(written)}'

def nitrification_extension_off(model, name):
    """Whether the model was built with the extension ``name`` switched off by its nitrification_extensions setting."""
    return name in ((model.__dict__.get('nitrification_extensions') or {}).get('off') or ())

def set_nitrifier_rates(model, basis=None, *, stated=None, source, at=None):
    """NITRIFIER_RATES_RULE: write a two-step model's nitrifier growth and decay rates in place and record them.

    ``basis`` is the temperature basis's rate set (``NITRIFIER_BASIS_NAMES``, 1/d) or None; ``stated`` the rates the
    caller states, by the model's own parameter names, each written as given in place of the basis's; ``source`` says
    where the set comes from; ``at`` is what the basis was evaluated at (temperature, extrapolation flag, the
    above-optimum switch), kept on the record as ``basis_at``. Returns the record it leaves on the model as
    ``nitrifier_rates``.
    """
    names = getattr(type(model), '_nitrifier_rate_params', None)
    if not names:
        raise NitrifierRatesRefused(f'{type(model).__name__} is not a two-step nitrification model ({NITRIFIER_RATES_RULE})')
    if not isinstance(source, str) or not source.strip():
        raise NitrifierRatesRefused(f'a nitrifier rate set names its source as text, got {source!r}')
    if at is not None and (not isinstance(at, _Mapping)):
        raise NitrifierRatesRefused(f'what the basis was evaluated at must be a mapping, got {at!r}')
    stated = _checked_rates(stated, names, 'stated nitrifier rates')
    values = {}
    if basis is not None and nitrification_extension_off(model, _RATES_AT_TEMPERATURE):
        raise NitrifierRatesRefused(f'{type(model).__name__} was built with {_RATES_AT_TEMPERATURE} switched off (nitrification_extensions {model.__dict__['nitrification_extensions']['stated']!r}), so it takes no temperature basis; its growth and decay stay as constructed ({NITRIFICATION_EXTENSIONS_RULE})')
    if basis is not None:
        basis = _checked_rates(basis, NITRIFIER_BASIS_NAMES, 'the nitrifier temperature basis')
        missing = [name for name in NITRIFIER_BASIS_NAMES if name not in basis]
        if missing:
            raise NitrifierRatesRefused(f'the nitrifier temperature basis misses {missing} ({NITRIFIER_RATES_RULE})')
        if basis['mu_AOB_20C'] <= 0:
            raise NitrifierRatesRefused("the nitrifier temperature basis's mu_AOB_20C, the reference of the temperature factor, must be > 0")
        values.update(model._nitrifier_params_at(basis))
    from_basis = set(values) - set(stated)
    values.update(stated)
    model.rate_function._params.update(values)
    record = _nitrifier_rates_record(model, from_basis=from_basis, stated=stated, source=source.strip(), at=at if basis is not None else None)
    model.__dict__['nitrifier_rates'] = record
    return record

class ModifiedASM2d(_CompiledProcesses):
    """Two-step nitrification/denitrification mASM2d (``mASM2d2N``) with FA/FNA inhibition.

    Custom QSDsan process mirroring :class:`ModifiedADM1`. Extends the stock single-step mASM2d by
    splitting nitrification into AOB (NH4->NO2) and NOB (NO2->NO3) over a distinct ``S_NO2`` state,
    routing heterotroph/PAO denitrification through NO3->NO2->N2, and coupling Anthonisen free-ammonia
    (FA) and free-nitrous-acid (FNA) non-competitive inhibition to the algebraic pH solve. Bio-P (PAO)
    and mineral precipitation are retained from mASM2d. Reuses stock CSTR/CompletelyMixedMBR reactors
    (2-argument rate signature). Default ``pH_ctrl=None`` solves pH each step so FA/FNA respond to
    alkalinity drawdown (the thread's self-regulation); pass a float to fix pH.
    """
    _stoichio_params = ('f_SI', 'Y_H', 'Y_PAO', 'Y_PO4', 'Y_PHA', 'Y_AOB', 'Y_NOB', 'f_XI_H', 'f_XI_PAO', 'f_XI_AUT', 'COD_deN1', 'COD_deN2', 'K_XPP', 'Mg_XPP')
    _kinetic_params = ('k_h', 'mu_H', 'mu_PAO', 'mu_AOB', 'mu_NOB', 'q_fe', 'q_PHA', 'q_PP', 'b_H', 'b_PAO', 'b_PP', 'b_PHA', 'b_AOB', 'b_NOB', 'eta_NO3', 'eta_fe', 'eta_NO3_H', 'eta_NO2_H', 'eta_NO3_PAO', 'eta_NO2_PAO', 'eta_NO3_Hl', 'eta_NO3_PAOl', 'eta_NO3_PPl', 'eta_NO3_PHAl', 'eta_NO3_AUTl', 'K_O2', 'K_O2_H', 'K_O2_PAO', 'K_O2_AOB', 'K_O2_NOB', 'K_NO3', 'K_NO3_H', 'K_NO2_H', 'K_NO3_PAO', 'K_NO2_PAO', 'K_NO3_AUT', 'K_X', 'K_F', 'K_fe', 'K_A_H', 'K_A_PAO', 'K_NH4_H', 'K_NH4_PAO', 'K_NH4_AOB', 'K_NO2_NOB', 'K_P_H', 'K_P_PAO', 'K_P_AUT', 'K_P_S', 'K_PP', 'K_MAX', 'K_IPP', 'K_PHA', 'KI_FA_AOB', 'KI_FA_NOB', 'KI_FNA_AOB', 'KI_FNA_NOB', 'k_mmp', 'Ksp', 'K_dis', 'K_AlOH', 'K_FeOH', 'Ka', 'Ka_hno2', 'cmps')
    _acid_base_pairs = (('H+', 'OH-'), ('NH4+', 'NH3'), ('CO2', 'HCO3-'), ('HCO3-', 'CO3-2'), ('H3PO4', 'H2PO4-'), ('H2PO4-', 'HPO4-2'), ('HPO4-2', 'PO4-3'), ('HAc', 'Ac-'))
    _precipitates = ('X_CaCO3', 'X_struv', 'X_newb', 'X_ACP', 'X_MgCO3', 'X_AlPO4', 'X_FePO4')
    _nitrifier_rate_params = ('mu_AOB', 'mu_NOB', 'b_AOB', 'b_NOB')

    def _nitrifier_params_at(self, basis):
        """NITRIFIER_RATES_RULE: the temperature basis's rates as this model's parameters (taken as given)."""
        return {name: basis[name] for name in self._nitrifier_rate_params}

    def __new__(cls, components=None, path=None, electron_acceptor_dependent_decay=True, pH_ctrl=None, f_SI=0.0, Y_H=0.625, Y_PAO=0.625, Y_PO4=0.4, Y_PHA=0.2, Y_AOB=0.18, Y_NOB=0.06, f_XI_H=0.1, f_XI_PAO=0.1, f_XI_AUT=0.1, k_h=3.0, mu_H=6.0, mu_PAO=1.0, mu_AOB=0.9, mu_NOB=0.65, q_fe=3.0, q_PHA=3.0, q_PP=1.5, b_H=0.4, b_PAO=0.2, b_PP=0.2, b_PHA=0.2, b_AOB=0.15, b_NOB=0.22, eta_NO3=0.6, eta_fe=0.4, eta_NO3_H=0.8, eta_NO2_H=0.8, eta_NO3_PAO=0.6, eta_NO2_PAO=0.6, eta_NO3_Hl=0.5, eta_NO3_PAOl=0.33, eta_NO3_PPl=0.33, eta_NO3_PHAl=0.33, eta_NO3_AUTl=0.33, K_O2=0.2, K_O2_H=0.2, K_O2_PAO=0.2, K_O2_AOB=0.8, K_O2_NOB=0.8, K_NO3=0.5, K_NO3_H=0.5, K_NO2_H=0.5, K_NO3_PAO=0.5, K_NO2_PAO=0.5, K_NO3_AUT=0.5, K_X=0.1, K_F=4.0, K_fe=4.0, K_A_H=4.0, K_A_PAO=4.0, K_NH4_H=0.05, K_NH4_PAO=0.05, K_NH4_AOB=0.14, K_NO2_NOB=0.28, K_P_H=0.01, K_P_PAO=0.01, K_P_AUT=0.01, K_P_S=0.2, K_PP=0.01, K_MAX=0.34, K_IPP=0.02, K_PHA=0.01, KI_FA_AOB=100.0, KI_FA_NOB=0.5, KI_FNA_AOB=0.5, KI_FNA_NOB=0.026, K_HCO3_AOB=0.0, n_HCO3_AOB=1.0, ic_basis=None, ic_sigmoid_a=0.0, ic_sigmoid_k=1.0, pH_min_AOB=None, K_pH_AOB=2.3, k_mmp=(8.4, 240, 1.0, 72, 1.0, 1e-05, 1e-05), pKsp=(8.45, 13.5, 5.7, 29.1, 7.4, 18.2, 26.4), K_dis=(1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0), K_AlOH=0.001, K_FeOH=0.001, pKa=(14, 9.25, 6.37, 10.32, 2.12, 7.21, 12.32, 4.76), pKa_hno2=3.25, T_op_K=None, growth_n_source=_NOX.NH4_THEN_NOX, k_nox_n_source_mg_n_l=None, nitrification_extensions='house', **kwargs):
        _ext_overrides, _ext_record = nitrification_extensions_plan(nitrification_extensions, 'mASM2d2N', cls, dict(locals()))
        T_op_K = _ext_overrides.get('T_op_K', T_op_K)
        pH_ctrl = _ext_overrides.get('pH_ctrl', pH_ctrl)
        growth_n_source = _ext_overrides.get('growth_n_source', growth_n_source)
        k_nox_n_source_mg_n_l = _ext_overrides.get('k_nox_n_source_mg_n_l', k_nox_n_source_mg_n_l)
        if T_op_K is not None:
            from math import log
            _T = float(T_op_K)
            pKa = list(pKa)
            pKa[1] = 0.09018 + 2729.92 / _T
            pKa_hno2 = 2300.0 / _T / log(10)
            pKa = tuple(pKa)
        if growth_n_source not in _NOX.GROWTH_N_SOURCES:
            raise _NOX.NOxNSourceRefused(f'growth_n_source must be one of {_NOX.GROWTH_N_SOURCES}, not {growth_n_source!r} ({_NOX.NOX_N_SOURCE_RULE})')
        _NOX.check_k_nox(k_nox_n_source_mg_n_l)
        if k_nox_n_source_mg_n_l is not None and growth_n_source != _NOX.NH4_THEN_NOX:
            raise _NOX.NOxNSourceRefused('k_nox_n_source_mg_n_l is stated on growth_n_source nh4_only, which has no oxidised-N branch')
        if not path:
            path = _MASM2D_2N_TSV
        if components is None:
            components = create_masm2d_2n_components(set_thermo=True)
        cmps = components
        self = _Processes.load_from_file(path, components=cmps, conserved_for=('COD', 'C', 'N', 'P'), parameters=cls._stoichio_params, compile=False)
        mmp = _Processes.load_from_file(_MMP_TSV, components=cmps, conserved_for=(), compile=False)
        mmp_stoichio = {}
        df = _load_data(_MMP_TSV)
        for _i, _j in df.iterrows():
            _j.dropna(inplace=True)
            key = _j.index[_j == 1][0]
            _j = _j.to_dict()
            _j.pop(key)
            mmp_stoichio[key] = _j
        mol_to_mass = cmps.chem_MW / cmps.i_mass
        Ksp_mass = _np.array([10 ** (-p) for p in pKsp])
        _k = 0
        for _pd, xid in zip(mmp, cls._precipitates):
            for k, v in mmp_stoichio[xid].items():
                m2m = mol_to_mass[cmps.index(k)] * 1000.0
                Ksp_mass[_k] *= m2m ** abs(v)
            _k += 1
            _pd._stoichiometry *= mol_to_mass
            _pd.ref_component = xid
        self.extend(mmp)
        COD_deN1 = float(cmps.S_NO2.i_COD - cmps.S_NO3.i_COD)
        COD_deN2 = float(cmps.S_N2.i_COD - cmps.S_NO2.i_COD)
        stoichio_vals = (f_SI, Y_H, Y_PAO, Y_PO4, Y_PHA, Y_AOB, Y_NOB, f_XI_H, f_XI_PAO, f_XI_AUT, COD_deN1, COD_deN2, cmps.X_PP.i_K, cmps.X_PP.i_Mg)
        plan = None
        if growth_n_source == _NOX.NH4_THEN_NOX:
            plan = _NOX.branch_processes(tuple(self), cmps, dict(zip(cls._stoichio_params, stoichio_vals)), cls._stoichio_params)
            self.extend(plan['processes'])
        self.compile(to_class=cls)
        dct = self.__dict__
        dct.update(kwargs)
        dct['_parameters'] = dict(zip(cls._stoichio_params, stoichio_vals))
        dct['_edecay'] = bool(electron_acceptor_dependent_decay)
        dct['pH_ctrl'] = pH_ctrl
        dct['_nox_spec'] = None
        dct['_nox_minerals'] = tuple((p.ID for p in mmp))
        if plan is not None:
            _NOX.attach_branches(self, plan, k_nox_n_source_mg_n_l)
        h = 10 ** (-pH_ctrl) if pH_ctrl else None
        edecay = bool(electron_acceptor_dependent_decay)
        self._bind_rate(edecay, h)
        Ka = _np.array([10 ** (-p) for p in pKa])
        self.rate_function._params = dict(k_h=k_h, mu_H=mu_H, mu_PAO=mu_PAO, mu_AOB=mu_AOB, mu_NOB=mu_NOB, q_fe=q_fe, q_PHA=q_PHA, q_PP=q_PP, b_H=b_H, b_PAO=b_PAO, b_PP=b_PP, b_PHA=b_PHA, b_AOB=b_AOB, b_NOB=b_NOB, eta_NO3=eta_NO3, eta_fe=eta_fe, eta_NO3_H=eta_NO3_H, eta_NO2_H=eta_NO2_H, eta_NO3_PAO=eta_NO3_PAO, eta_NO2_PAO=eta_NO2_PAO, eta_NO3_Hl=eta_NO3_Hl, eta_NO3_PAOl=eta_NO3_PAOl, eta_NO3_PPl=eta_NO3_PPl, eta_NO3_PHAl=eta_NO3_PHAl, eta_NO3_AUTl=eta_NO3_AUTl, K_O2=K_O2, K_O2_H=K_O2_H, K_O2_PAO=K_O2_PAO, K_O2_AOB=K_O2_AOB, K_O2_NOB=K_O2_NOB, K_NO3=K_NO3, K_NO3_H=K_NO3_H, K_NO2_H=K_NO2_H, K_NO3_PAO=K_NO3_PAO, K_NO2_PAO=K_NO2_PAO, K_NO3_AUT=K_NO3_AUT, K_X=K_X, K_F=K_F, K_fe=K_fe, K_A_H=K_A_H, K_A_PAO=K_A_PAO, K_NH4_H=K_NH4_H, K_NH4_PAO=K_NH4_PAO, K_NH4_AOB=K_NH4_AOB, K_NO2_NOB=K_NO2_NOB, K_P_H=K_P_H, K_P_PAO=K_P_PAO, K_P_AUT=K_P_AUT, K_P_S=K_P_S, K_PP=K_PP, K_MAX=K_MAX, K_IPP=K_IPP, K_PHA=K_PHA, KI_FA_AOB=KI_FA_AOB, KI_FA_NOB=KI_FA_NOB, KI_FNA_AOB=KI_FNA_AOB, KI_FNA_NOB=KI_FNA_NOB, K_HCO3_AOB=K_HCO3_AOB, n_HCO3_AOB=n_HCO3_AOB, ic_basis=ic_basis, ic_sigmoid_a=ic_sigmoid_a, ic_sigmoid_k=ic_sigmoid_k, pH_min_AOB=pH_min_AOB, K_pH_AOB=K_pH_AOB, k_mmp=_np.array(k_mmp), Ksp=Ksp_mass, K_dis=_np.array(K_dis), K_AlOH=K_AlOH, K_FeOH=K_FeOH, Ka=Ka, Ka_hno2=10 ** (-pKa_hno2), cmps=cmps)
        _held = self.rate_function._params
        _held.update({name: value for name, value in _ext_overrides.items() if name in _held})
        dct['nitrification_extensions'] = _ext_record
        dct['growth_n_source'] = _NOX.growth_n_source_record(plan, k_nox_n_source_mg_n_l, self.rate_function._params)
        if 'growth_n_source' in _ext_overrides:
            dct['growth_n_source']['source'] = f'nitrification_extensions {_ext_record['stated']!r}: {_OXIDISED_N_GROWTH_SOURCE} switched off'
        dct['solve_pH'] = solve_pH_2n
        dct['nitrifier_rates'] = _nitrifier_rates_record(self, source=_constructed_rates_source(self, "constructor arguments (the model's 20 C defaults unless the caller stated them)"))
        dct['K_Henry'] = [K * mol_to_mass[cmps.index(i)] * 1000 for K, i in zip(cls.K_Henry, cls.gas_IDs)]
        dct['H_cc'] = [1.0 / (K * _R_L_ATM * 298.15) for K in cls.K_Henry_molar_298]
        return self
    gas_IDs = ['S_N2', 'S_IC', 'S_NH4']
    kLa_min = [3.0, 3.0, 3.0]
    K_Henry = [0.00065, 0.035, 59.0]
    K_Henry_molar_298 = (0.00065, 0.035, 59.0)
    _K_HENRY_VANT_HOFF = (1300.0, 2400.0, 4200.0)
    D_gas = [1.88e-09, 1.92e-09, 2e-09]
    p_gas_atm = [0.78, 0.0003947, 1e-09]
    _SPECIATING_GASES = ('S_IC', 'S_NH4')

    def volatile_fractions(self, state_arr, h=None):
        """Fraction of each ``gas_IDs`` state that is actually in the volatile form.

        QSDsan's generic stripping term is ``kLa * (QC[gas_idx] - S_gas_air)``, i.e. it
        applies the driving force to the **named state**. For ``S_N2`` that is right --
        the state is dissolved N2. For ``S_IC`` and ``S_NH4`` it is wrong: those are
        totals over CO2/HCO3-/CO3-- and NH3/NH4+, and only the neutral member volatilises.

        Using the total over-strips carbon by 2-6x at pH 5.9-6.9 and by ~15x at pH 7.5 --
        which would drain the inorganic carbon the AOB depend on within minutes at high
        airflow, while the biology carried on nitrifying against carbon that was gone.

        Returns an array aligned with ``gas_IDs``.
        """
        p = self.rate_function._params
        s = _np.maximum(_np.asarray(state_arr, dtype=float), 0.0)
        Ka = p['Ka']
        Kw, Knh, Kc1, Kc2 = (Ka[0], Ka[1], Ka[2], Ka[3])
        if h is None:
            h = self._fixed_h()
        if h is None:
            h = solve_pH_2n(s, Ka, p['mass2mol'] if 'mass2mol' in p else p['cmps'].i_mass / p['cmps'].chem_MW)
        out = _np.ones(len(self.gas_IDs))
        for i, gid in enumerate(self.gas_IDs):
            if gid == 'S_IC':
                out[i] = float(_ion_speciation(h, Kc1, Kc2)[0])
            elif gid == 'S_NH4':
                out[i] = float(Knh / (Knh + h))
        return out

    def set_pH_ctrl(self, pH=None):
        """Re-bind the rate function to a new fixed pH, or to the live pH solve.

        ``pH_ctrl`` is closed over in the ``__new__`` lambda, so assigning to it has no
        effect on the compiled rate function. A daily replay that forces measured pH must
        go through here, or every segment silently keeps the pH the model was built with.

        Pass ``None`` to restore the charge-balance solve.

        .. warning::
           ``Processes.set_rate_function`` constructs a **fresh** ``MultiKinetics``
           object and does **not** carry ``_params`` across. Rebinding without
           re-attaching them leaves an empty parameter dict, and the next rate
           evaluation dies with ``KeyError: 'cmps'``. Capture and restore them.
        """
        if not pH and nitrification_extension_off(self, _LIVE_PH_SOLVE):
            raise NitrificationExtensionsRefused(f'{type(self).__name__} was built with {_LIVE_PH_SOLVE} switched off (nitrification_extensions {self.__dict__['nitrification_extensions']['stated']!r}), so it holds pH at a stated value and takes no live pH solve ({NITRIFICATION_EXTENSIONS_RULE})')
        params = getattr(self.rate_function, '_params', None)
        self.__dict__['pH_ctrl'] = pH
        h = 10 ** (-pH) if pH else None
        edecay = bool(self.__dict__.get('_edecay', True))
        self._bind_rate(edecay, h)
        if params:
            self.rate_function._params = params
        return self

    def _bind_rate(self, edecay, h):
        """Bind the rate function: the two-step rates, then the oxidised-N growth branches the model carries
        (HOUSE-ASM-NOX-AS-N-SOURCE-DEFAULT-20261206), so a re-bind (``set_pH_ctrl``) keeps them."""
        rate = lambda state_arr, params: rhos_masm2d_2n(state_arr, params, edecay, h)
        if self.__dict__.get('_nox_spec'):
            held = self.__dict__.get('_rate_function')
            self.set_rate_function(rate)
            _NOX.bind_nox_rate(self, rate, held._params if held is not None else {})
            return
        self.set_rate_function(rate)

    def refresh_stoichiometry(self):
        """QSDsan's refresh of every own row but the mineral rows (a component's ``i_`` content changed; QSDsan's base
        refresh re-derived the minerals and dropped their mol-to-mass scaling, stock mASM2d skips them too), the
        oxidised-N growth branches then rebuilt on the refreshed parents (HOUSE-ASM-NOX-AS-N-SOURCE-DEFAULT-20261206,
        models.nox_n_source.refresh_branches) and the lambdified stoichiometry dropped."""
        _NOX.refresh_own_rows(self, skip=self.__dict__.get('_nox_minerals') or ())

    def _fixed_h(self):
        """Hydrogen-ion activity implied by ``pH_ctrl``, or ``None`` for the live solve.

        Anything that speciates -- FA/FNA in the rate function, CO2/NH3 fractions for
        gas transfer -- must resolve pH the *same* way, or the biology runs on measured
        pH while stripping runs on predicted pH and the two silently disagree.
        """
        pH = self.__dict__.get('pH_ctrl')
        return 10 ** (-pH) if pH else None

    def set_temperature(self, T_op_K):
        """Re-derive every temperature-dependent equilibrium constant in place."""
        from math import exp, log
        if nitrification_extension_off(self, _EQUILIBRIUM_AT_TEMPERATURE):
            return self
        _T = float(T_op_K)
        _T25 = 298.15
        params = self.rate_function._params
        Ka = params['Ka'].copy()
        Ka[0] = 10 ** (-(4470.99 / _T - 6.0875 + 0.01706 * _T))
        Ka[1] = 10 ** (-(0.09018 + 2729.92 / _T))
        Ka[2] = 10 ** (-(3404.71 / _T + 0.032786 * _T - 14.8435))
        Ka[3] = 10 ** (-(2902.39 / _T + 0.02379 * _T - 6.498))
        _R = 8.314
        for idx, pKa25, dH in ((4, 2.12, -8000.0), (5, 7.21, 4200.0), (6, 12.32, 16000.0), (7, 4.76, -410.0)):
            K25 = 10 ** (-pKa25)
            Ka[idx] = K25 * exp(-dH / _R * (1.0 / _T - 1.0 / _T25))
        params['Ka'] = Ka
        params['Ka_hno2'] = 10 ** (-(2300.0 / _T / log(10)))
        base = getattr(self, '_K_Henry_298', None)
        if base is None:
            base = list(self.K_Henry)
            self.__dict__['_K_Henry_298'] = base
        vant_hoff_C = self.__dict__.get('_K_Henry_vant_hoff', (1300.0, 2400.0, 4200.0))
        self.__dict__['K_Henry'] = [h * exp(c * (1.0 / _T - 1.0 / _T25)) for h, c in zip(base, vant_hoff_C)]
        self.__dict__['H_cc'] = [1.0 / (K * exp(c * (1.0 / _T - 1.0 / _T25)) * _R_L_ATM * _T) for K, c in zip(self.K_Henry_molar_298, self._K_HENRY_VANT_HOFF)]
        self.__dict__['T_op_K'] = _T
        return self
