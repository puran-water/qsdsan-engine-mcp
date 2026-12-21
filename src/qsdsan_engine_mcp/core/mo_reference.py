"""Conditional molybdenum screens. No nitrogen observation enters these constants.

These are independent reference experiments. Combining the quota with a cell
activity is a hypothesis, not a validated mixed-community biological rate law.
"""
from __future__ import annotations
import math
from pydantic import BaseModel, ConfigDict, Field
_MO = 95.95
_N = 14.007
_NA = 6.02214076e+23
_MO_G_PER_CELL = 2000 * _MO / _NA
_ACTIVITY = {'vulgaris': 13.1, 'hamburgensis': 2.9, 'winogradskyi': 2.5}
_LOG_K = ((5.19, 0.03), (4.8, 0.12), (5.0, 0.13), (4.88, 0.28))
_SOURCES = {'sulfidation': '10.1016/S0016-7037(99)00423-8', 'quota': '10.1128/jb.89.1.123-128.1965', 'activity': '10.1128/AEM.02734-14'}

class MoReference(BaseModel):
    """Explicit reference duty and optional free H2S(aq), never total dissolved sulfide."""
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    source: str = Field(pattern='\\S')
    duty_kg_no2_n_d: float = Field(gt=0)
    free_h2s_aq_umol_l: float | None = Field(default=None, ge=0)

def _molybdate_fraction(h2s, sign):
    h = h2s * 1e-06
    denominator = 1.0
    for log_k, error in reversed(_LOG_K):
        denominator = 1 + h * 10 ** (log_k + sign * error) * denominator
    if not math.isfinite(denominator):
        raise ValueError('free_h2s_aq_umol_l outside calculable range')
    return 1 / denominator

def _chemistry(h2s, dissolved):
    if h2s is None:
        return {'status': 'unavailable', 'reason': 'free H2S(aq) not supplied'}
    low = _molybdate_fraction(h2s, 1)
    high = _molybdate_fraction(h2s, -1)
    return {'status': 'equilibrium_sensitivity_only', 'temperature_c': 25, 'molybdate_fraction': {'low': low, 'nominal': _molybdate_fraction(h2s, 0), 'high': high}, 'molybdate_as_mo_ug_l': {'low': low * dissolved['low'], 'high': high * dissolved['high']}, 'assumption': 'All transported dissolved Mo(VI) in five oxo/thio species at equilibrium. Neither uptake nor intracellular supply is inferred.'}

def _case(duty, activity, ceiling_g):
    kg_n_per_cell_day = activity * 1e-15 * 24 * _N / 1000
    requirement = duty * _MO_G_PER_CELL / kg_n_per_cell_day
    if not math.isfinite(requirement) or requirement <= 0:
        raise ValueError('duty_kg_no2_n_d outside calculable range')
    result = {'activity_fmol_cell_h': activity, 'minimum_cellular_mo_g': requirement}
    if ceiling_g is not None:
        capacity = ceiling_g * kg_n_per_cell_day / _MO_G_PER_CELL
        if not math.isfinite(capacity):
            raise ValueError('nonfinite Mo reference capacity')
        shortage = 0.0 if math.isclose(capacity, duty, rel_tol=1e-12) else max(0.0, duty - capacity)
        result.update(optimistic_capacity_kg_no2_n_d=capacity, conditional_shortfall_kg_no2_n_d=shortage)
    return result

def capacity_reference(duty_kg_no2_n_d, ceiling_g=None):
    """Inverse calculation also works when the analytical upper limit is unknown."""
    duty = duty_kg_no2_n_d
    for name, x in (('duty_kg_no2_n_d', duty), ('ceiling_g', ceiling_g)):
        if name == 'ceiling_g' and x is None:
            continue
        if type(x) not in (float, int) or not math.isfinite(x) or x < 0:
            raise ValueError(f'{name} must be finite and nonnegative')
    if duty == 0:
        raise ValueError('duty_kg_no2_n_d must be positive')
    cases = {species: _case(duty, k, ceiling_g) for species, k in _ACTIVITY.items()}
    if ceiling_g is None:
        verdict = 'unresolved_inventory'
    elif all((c['conditional_shortfall_kg_no2_n_d'] > 0 for c in cases.values())):
        verdict = 'shortfall_in_all_reference_cases'
    elif any((c['conditional_shortfall_kg_no2_n_d'] > 0 for c in cases.values())):
        verdict = 'case_dependent'
    else:
        verdict = 'shortfall_not_demonstrated'
    return {'duty_kg_no2_n_d': duty, 'ceiling_g': ceiling_g, 'verdict': verdict, 'nitrobacter_at_28_c': cases}

def mo_screen(reference, row, ceiling, volume_m3, observed_dissolved_low):
    measured = row.get('paired_assays', {}).get('observed_particulate_g')
    duty = reference.duty_kg_no2_n_d
    result = {'basis': 'Mo_reference_v1', 'doi': dict(_SOURCES), 'inference': 'Endpoint screening only. All stock assigned to Nitrobacter for an optimistic comparison. No site impairment or sufficiency inferred.', 'chemistry': _chemistry(reference.free_h2s_aq_umol_l, row['dissolved']['end_ug_l']), 'max_retention': capacity_reference(duty, ceiling), 'assayed_solids': capacity_reference(duty, measured['high'] if measured else None)}
    observed_min = (measured['low'] if measured else 0) + observed_dissolved_low * volume_m3 / 1000
    if observed_min > ceiling and (not math.isclose(observed_min, ceiling, rel_tol=1e-12)):
        result['inventory_conflict'] = 'observed minimum exceeds the mass envelope'
        result['max_retention'] = {'verdict': 'inconsistent_boundary', 'ceiling_g': ceiling}
    elif observed_dissolved_low:
        result['less_observed_dissolved'] = capacity_reference(duty, max(0.0, ceiling - observed_dissolved_low * volume_m3 / 1000))
    return result
